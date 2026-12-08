"""Backtest H3 (Phase 5, Phase A) : exactement le pre-enregistrement REGISTER
"H3 - pre-enregistrement complet" (H3.0-H3.7) et ses precisions H3-A2.

Deux temps separes :
1. ``signal_row`` : signaux a chaque date de formation T, Point-in-Time (aucune donnee > T).
2. ``analyze`` : rendements futurs et statistiques, UN passage (le CLI fige le resultat).
Fonctions pures ; le CLI fait les appels reseau. Le LLM n'intervient nulle part (regle 8).
"""
from __future__ import annotations

import bisect
import math
import re
from collections.abc import Mapping, Sequence
from datetime import date, timedelta

LABEL = "Phase A - biais de survivance et de composition presents"
YEARS = tuple(range(2016, 2026))
COHORTS = {1: YEARS, 3: (2016, 2019, 2022), 5: (2016, 2021)}
EXCLUDED_SECTORS = ("Financials", "Real Estate")
GICS = ("Communication Services", "Consumer Discretionary", "Consumer Staples", "Energy", "Financials",
        "Health Care", "Industrials", "Information Technology", "Materials", "Real Estate", "Utilities")
PRICE_WINDOW_DAYS = 10          # H3.1 (ii)
STALE_DAYS = 7                  # fin de serie : plus de 7 jours avant T+h -> truncated (= pit.bar_at)
MIN_COHORT = 100                # H3.5
MIN_VALID_1Y = 8                # H3.5
ALPHA = 0.05                    # H3.6
ROIC_MIN, ROIC_MIN_N = 0.15, 5  # H3.3 S3
QUALITY_FLAGS = ("ebit_discontinuity", "net_dilution", "debt_payback")
S3_MIN = 30                     # H3-A2 : IC de S3 d'une cohorte calcule si >= 30 titres
VARIANTS = ("S1", "S2", "S3")
REFERENCE = ("EY", "BM")


def formation_date(year: int) -> date:
    """H3.2 : T = 30 avril ; la seance retenue est la derniere <= T (pit.bar_at)."""
    return date(year, 4, 30)


def horizon_end(year: int, h: int) -> date:
    return date(year + h, 4, 30)


# ------------------------------------------------------------------ univers (H3.1)

_SYM = re.compile(r"^\|\|?\s*\{\{(?:NyseSymbol|NasdaqSymbol|BZX link|nyse|nasdaq|NYSE|NASDAQ)\|([A-Za-z.\-]+)\}\}")


def parse_universe(wikitext: str) -> list[tuple[str, str]]:
    """(symbole, secteur GICS) du tableau ``constituents`` : le secteur est la 2e cellule
    apres le symbole (1re = nom). Secteur hors des 11 GICS -> ValueError (jamais devine)."""
    start = wikitext.index('id="constituents"')
    lines = wikitext[start:wikitext.index("\n|}", start)].splitlines()
    out: list[tuple[str, str]] = []
    for i, line in enumerate(lines):
        m = _SYM.match(line)
        if not m:
            continue
        cells = []
        for nxt in lines[i + 1:]:
            if nxt.startswith("|-") or _SYM.match(nxt):
                break
            if nxt.startswith("|"):
                cells += [c.strip() for c in nxt.lstrip("|").split("||")]   # cellules en ligne (EME)
        sector = cells[1] if len(cells) > 1 else ""
        if sector not in GICS:
            raise ValueError(f"secteur illisible pour {m.group(1)} : {sector!r}")
        sym = m.group(1).upper()
        if sym not in [s for s, _ in out]:
            out.append((sym, sector))
    return out


def universe(pairs: Sequence[tuple[str, str]]) -> list[tuple[str, str]]:
    return [(s, sec) for s, sec in pairs if sec not in EXCLUDED_SECTORS]


# ------------------------------------------------------------------ signaux a T (H3.3, H3.4)

def _ratio(num, cap):
    return None if num is None or not cap else num / cap


def signal_row(vr, first_10k: date | None) -> dict:
    """Signaux d'un titre a T depuis un ValuationReport Point-in-Time. Aucune imputation :
    une valeur absente reste None avec sa raison."""
    co, last = vr.company, vr.company.rows[-1]
    cap, t = vr.market_cap, vr.t
    reasons: dict[str, str] = {}
    guard = None
    if vr.price_day is None or (t - vr.price_day).days > PRICE_WINDOW_DAYS:
        guard = "no_price_within_10d"
    elif first_10k is None or not first_10k < vr.price_day:
        guard = "symbol_reuse_guard"
    if cap is None:
        reasons["cap"] = vr.market_cap_reason or "missing_market_cap"
    oe = vr.oe0.value
    s1 = _ratio(oe, cap)
    if s1 is None:
        reasons["S1"] = reasons.get("cap") or vr.oe0.reason or "missing_oe0"
    s2 = _ratio(vr.epv.equity, cap)
    if s2 is None:
        reasons["S2"] = reasons.get("cap") or vr.epv.reason or "missing_epv"
    ey = _ratio(last["net_income"], cap)
    if ey is None:
        reasons["EY"] = reasons.get("cap") or "missing_net_income"
    bm = _ratio(last["equity"], cap)
    if bm is None:
        reasons["BM"] = reasons.get("cap") or "missing_equity"
    roic = co.buffett.roic_total
    raised = {f.name for f in co.flags.flags if f.status == "raised"}
    quality = (roic.median is not None and roic.n >= ROIC_MIN_N and roic.median >= ROIC_MIN
               and not raised.intersection(QUALITY_FLAGS))
    return {"t": t.isoformat(), "price_day": vr.price_day.isoformat() if vr.price_day else None,
            "symbol": co.ticker, "fiscal_year": last.fiscal_year_end.isoformat(),
            "filed": last.original_filing_date.isoformat(), "first_10k": first_10k.isoformat() if first_10k else None,
            "cap": cap, "S1": s1, "S2": s2, "EY": ey, "BM": bm, "quality": quality,
            "roic_median": roic.median, "roic_n": roic.n, "quality_flags_raised": sorted(raised & set(QUALITY_FLAGS)),
            "guard": guard, "reasons": reasons}


def first_10k_date(cf) -> date | None:
    """Premier depot 10-K du CIK dans companyfacts (garde de reutilisation, H3.1 iii)."""
    days = [f.filed for units in cf.facts.values() for fs_ in units.values() for f in fs_ if f.form == "10-K"]
    return min(days) if days else None


# ------------------------------------------------------------------ rendements (H3.2)

def _idx_on(bars, day: date) -> int | None:
    i = bisect.bisect_left(bars, day, key=lambda b: b.day)
    return i if i < len(bars) and bars[i].day == day else None


def value_at(bars, i0: int, d: date) -> tuple[float, date]:
    """Valeur au jour d d'une action detenue depuis bars[i0] (base 1 = cours brut a T) :
    cours brut x splits de (T, jour] + dividendes en especes encaisses (ajustes des splits,
    NON reinvestis). Apres la derniere seance, la valeur reste figee (radiation : aucun
    rendement impute)."""
    p0, s, cash, last = bars[i0].raw_close, 1.0, 0.0, bars[i0]
    for b in bars[i0 + 1:]:
        if b.day > d:
            break
        s *= b.split_ratio
        cash += b.dividend * s
        last = b
    return (last.raw_close * s + cash) / p0, last.day


def forward_return(bars, price_day: date, end: date) -> dict | None:
    i0 = _idx_on(bars, price_day)
    if i0 is None:
        return None
    v, last = value_at(bars, i0, end)
    return {"r": v - 1.0, "end_day": last.isoformat(), "truncated": (end - last).days > STALE_DAYS}


def month_ends(t: date, end: date) -> list[date]:
    """Dernier jour calendaire de chaque mois strictement apres T jusqu'a ``end`` inclus."""
    out, y, m = [], t.year, t.month
    while True:
        m, y = (1, y + 1) if m == 12 else (m + 1, y)
        last = (date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1))
        if last > end:
            break
        out.append(last)
    if not out or out[-1] != end:
        out.append(end)
    return out


# ------------------------------------------------------------------ statistiques (H3.6)

def spearman(x: Sequence[float], y: Sequence[float]) -> float | None:
    """IC de rang (rangs moyens pour les ex aequo). Moins de 3 points ou variance nulle -> None."""
    if len(x) < 3:
        return None
    from scipy import stats                      # import differe : ~4 s sous antivirus
    rho = stats.spearmanr(x, y).statistic
    return None if rho is None or math.isnan(rho) else float(rho)


def t_greater(xs: Sequence[float]) -> dict:
    """Test t unilateral H1 : moyenne > 0. Moins de 2 valeurs ou variance nulle -> p = 1."""
    xs = [x for x in xs if x is not None]
    mean = sum(xs) / len(xs) if xs else None
    if len(xs) < 2 or max(xs) == min(xs):        # degenere : aucun test (p = 1, conservateur)
        return {"n": len(xs), "mean": mean, "t": None, "p": 1.0}
    from scipy import stats
    r = stats.ttest_1samp(xs, 0.0, alternative="greater")
    p = float(r.pvalue)
    return {"n": len(xs), "mean": mean, "t": None if math.isnan(r.statistic) else float(r.statistic),
            "p": 1.0 if math.isnan(p) else p}


def holm(ps: Mapping[str, float]) -> dict[str, float]:
    """p ajustes de Holm (monotones, plafonnes a 1)."""
    order = sorted(ps, key=lambda k: (ps[k], k))
    m, out, run = len(order), {}, 0.0
    for i, k in enumerate(order):
        run = max(run, min(1.0, (m - i) * ps[k]))
        out[k] = run
    return out


def max_drawdown(values: Sequence[float]) -> float:
    peak, mdd = -math.inf, 0.0
    for v in values:
        peak = max(peak, v)
        mdd = max(mdd, (peak - v) / peak if peak > 0 else 0.0)
    return mdd


# ------------------------------------------------------------------ analyse (un passage)

def _exclusion(row: dict | None) -> str | None:
    """Raison d'exclusion de l'intersection H3.5 (avant rendement), None si inclus."""
    if row is None:
        return "no_row"
    if "error" in row:
        return "error:" + row["error"].split(":")[0]
    if row["guard"]:
        return row["guard"]
    for k in ("S1", "EY", "BM"):
        if row[k] is None:
            return f"{k}:{row['reasons'].get(k, 'missing')}"
    return None


def top_quintile(items: Sequence[tuple[str, float]]) -> list[str]:
    """Les floor(n/5) valeurs les plus hautes (au moins 1), ex aequo departages par symbole."""
    k = max(1, len(items) // 5)
    return [s for s, _ in sorted(items, key=lambda p: (-p[1], p[0]))[:k]]


def cohort(rows: Mapping[str, dict], bars: Mapping[str, list], year: int, h: int) -> dict:
    """Une cohorte (annee, horizon). ``rows`` : symbole de l'univers -> ligne de signaux a T."""
    end = horizon_end(year, h)
    excluded: dict[str, int] = {}
    excl_returns: list[float] = []
    inc: dict[str, dict] = {}
    n_trunc = 0
    for sym, row in sorted(rows.items()):
        why = _exclusion(row)
        fr = None
        if row is not None and "error" not in row and row.get("price_day") and row["symbol"] in bars:
            fr = forward_return(bars[row["symbol"]], date.fromisoformat(row["price_day"]), end)
        if why is None and fr is None:
            why = "no_forward_return"
        if why is not None:
            key = why
            excluded[key] = excluded.get(key, 0) + 1
            if fr is not None:
                excl_returns.append(fr["r"])
            continue
        inc[sym] = dict(row, r=fr["r"], truncated=fr["truncated"])
        n_trunc += fr["truncated"]
    syms = sorted(inc)
    r = [inc[s]["r"] for s in syms]
    out = {"year": year, "h": h, "t": formation_date(year).isoformat(), "end": end.isoformat(),
           "universe": len(rows), "n": len(syms), "valid": len(syms) >= MIN_COHORT, "excluded": excluded,
           "truncated": n_trunc, "mean_r_included": sum(r) / len(r) if r else None,
           "mean_r_excluded": sum(excl_returns) / len(excl_returns) if excl_returns else None,
           "n_excluded_with_return": len(excl_returns)}
    ic = {k: spearman([inc[s][k] for s in syms], r) for k in ("S1", "EY", "BM")}
    s2 = [s for s in syms if inc[s]["S2"] is not None]
    ic["S2"] = spearman([inc[s]["S2"] for s in s2], [inc[s]["r"] for s in s2])
    s3 = [s for s in syms if inc[s]["quality"]]
    ic["S3"] = spearman([inc[s]["S1"] for s in s3], [inc[s]["r"] for s in s3]) if len(s3) >= S3_MIN else None
    out.update(ic=ic, n_S2=len(s2), n_S3=len(s3))
    caps = sorted(syms, key=lambda s: (inc[s]["cap"], s))
    half = len(caps) // 2
    small, large = caps[:half], caps[half:]
    out["ic_S1_small"] = spearman([inc[s]["S1"] for s in small], [inc[s]["r"] for s in small])
    out["ic_S1_large"] = spearman([inc[s]["S1"] for s in large], [inc[s]["r"] for s in large])
    if h == 1:
        out["top_S1"] = top_quintile([(s, inc[s]["S1"]) for s in syms])
        out["top_BM"] = top_quintile([(s, inc[s]["BM"]) for s in syms])
        out["members"] = syms
        out["price_days"] = {s: inc[s]["price_day"] for s in syms}
        out["bar_symbol"] = {s: inc[s]["symbol"] for s in syms}
    return out


def portfolio_path(bars: Mapping[str, list], c: dict, members: Sequence[str]) -> list[float]:
    """Valeurs mensuelles (base 1 a T) d'un portefeuille equipondere achete a T, conserve un an."""
    t, end = date.fromisoformat(c["t"]), date.fromisoformat(c["end"])
    pts = month_ends(t, end)
    path = []
    for d in pts:
        vals = []
        for s in members:
            b = bars[c["bar_symbol"][s]]
            vals.append(value_at(b, _idx_on(b, date.fromisoformat(c["price_days"][s])), d)[0])
        path.append(sum(vals) / len(vals))
    return path


def _portfolios(bars, cohorts_1y: Sequence[dict]) -> dict:
    out = {}
    for name, key in (("top_S1", "top_S1"), ("top_BM", "top_BM"), ("universe", "members")):
        level, series, annual = 1.0, [1.0], []
        for c in cohorts_1y:
            path = portfolio_path(bars, c, c[key])
            series += [level * v for v in path]
            annual.append({"year": c["year"], "r": path[-1] - 1.0, "n": len(c[key])})
            level *= path[-1]
        out[name] = {"annual": annual, "cumulative": level - 1.0, "max_drawdown_monthly": max_drawdown(series)}
    return out


def analyze(rows_by_year: Mapping[int, Mapping[str, dict]], bars: Mapping[str, list]) -> dict:
    """Resultat H3 complet (H3.5-H3.6). ``rows_by_year[y][sym]`` : ligne de signaux a T(y)."""
    res: dict = {"label": LABEL, "cohorts": {}}
    for h, years in COHORTS.items():
        res["cohorts"][h] = [cohort(rows_by_year.get(y, {}), bars, y, h) for y in years]
    one = [c for c in res["cohorts"][1] if c["valid"]]
    res["valid_1y"] = len(one)
    tests = {k: t_greater([c["ic"][k] for c in one if c["ic"][k] is not None]) for k in VARIANTS}
    adj = holm({k: tests[k]["p"] for k in VARIANTS})
    for k in VARIANTS:
        tests[k]["p_holm"] = adj[k]
    paired = {}
    for ref in REFERENCE:
        d = [c["ic"]["S1"] - c["ic"][ref] for c in one if c["ic"]["S1"] is not None and c["ic"][ref] is not None]
        paired[f"S1-{ref}"] = t_greater(d)
    res["tests"], res["paired"] = tests, paired
    res["reference_ic"] = {k: t_greater([c["ic"][k] for c in one if c["ic"][k] is not None]) for k in REFERENCE}
    res["size"] = {k: t_greater([c[f"ic_S1_{k}"] for c in one if c[f"ic_S1_{k}"] is not None])
                   for k in ("small", "large")}
    for h in (3, 5):
        res[f"ic_{h}y"] = {k: [c["ic"][k] for c in res["cohorts"][h]] for k in VARIANTS + REFERENCE}
    res["verdict"], res["exit"], crit = decide(tests, paired, len(one))
    if crit is None:
        return res
    res["criteria"] = crit
    res["portfolios"] = _portfolios(bars, one)
    return res


def decide(tests: Mapping[str, dict], paired: Mapping[str, dict], n_valid: int) -> tuple[str, int, dict | None]:
    """H3.5 / H3.6 : (verdict, code de sortie, criteres)."""
    if n_valid < MIN_VALID_1Y:
        return "NON EVALUABLE", 3, None
    s1 = tests["S1"]
    a = s1["mean"] is not None and s1["mean"] > 0 and s1["p_holm"] < ALPHA
    b = all(p["mean"] is not None and p["mean"] > 0 and p["p"] < ALPHA for p in paired.values())
    return ("ATTEINT", 0, {"a": a, "b": b}) if a and b else ("NON ATTEINT", 1, {"a": a, "b": b})
