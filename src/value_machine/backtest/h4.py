"""Backtest H4 (Phase A) : exactement le pre-enregistrement REGISTER H4.0-H4.7 et ses amendements.

Ce module porte les constantes gelees et le chargeur verifie du tirage archive (H4-T).
Fonctions pures ; le CLI fait les appels reseau. Le LLM n'intervient nulle part (regle 8).
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import date

from value_machine.backtest import h3
from value_machine.quant import buffett_metrics as bm
from value_machine.quant import graham_metrics as gm

# Definition gelee H4.3, deplacee dans quant/ (lot 0bis) et reexportee ici.
from value_machine.quant.owner_earnings import (  # noqa: F401
    DA_CHAIN,
    DA_SPLIT,
    depreciation,
    owner_earnings_b,
)

LABEL = ("Phase A H4 - biais de survivance present (liste actuelle des societes cotees), "
         "univers hors S&P 500")
YEARS = tuple(range(2016, 2026))
CAP_FLOOR = 50_000_000          # plancher de capitalisation (50 M$)
MIN_COHORT = 100                # H3.5
V_MIN = 30
MIN_VALID_1Y = 8                # H3.5
ALPHA = 0.05                    # H3.6
OE_YEARS = 3                    # OE de Buffett lisses sur 3 exercices consecutifs
PE_MAX = 15                     # V1 Graham
PB_MAX = 1.5
PE_X_PB_MAX = 22.5
CURRENT_RATIO_MIN = 2
EARNINGS_YEARS = 10             # REGISTER H4.5 : resultat net > 0 chaque exercice de la fenetre de 10 ans, aucun manquant
NET_NET_FRACTION = 2 / 3       # V2 Net-Net
VARIANTS = ("P", "V1", "V2")
REFERENCE = ("EY", "BM")

# H4-T : tirage archive ; empreinte calculee sur les octets normalises en LF
DRAW_PATH = "reports/preh4/draw.json"
DRAW_SHA256_LF = "ba667cf1900f412aa7245fe9d784bd6c2ed0050488d91de8cd1bcbb732cf4176"
DRAW_SEED = 20261209
DRAW_SIZE = 1000


class DrawError(Exception):
    """Tirage archive illisible, modifie ou hors du pre-enregistrement."""


def load_draw(data: bytes) -> list[dict]:
    """Verifie l'empreinte LF, la graine et l'effectif puis rend les titres tires, dans l'ordre."""
    if hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest() != DRAW_SHA256_LF:
        raise DrawError("empreinte sha256 (LF) du tirage differente de la valeur gelee")
    try:
        obj = json.loads(data.decode("utf-8"))
        seed, drawn = obj["seed"], obj["drawn"]
    except (UnicodeDecodeError, ValueError, KeyError, TypeError) as exc:
        raise DrawError(f"tirage illisible : {exc}") from exc
    if seed != DRAW_SEED:
        raise DrawError(f"graine {seed!r} != {DRAW_SEED}")
    if not isinstance(drawn, list) or len(drawn) != DRAW_SIZE:
        raise DrawError(f"effectif tire != {DRAW_SIZE}")
    try:
        return [{k: d[k] for k in ("cik", "ticker", "name", "sic", "exchange")} for d in drawn]
    except (KeyError, TypeError) as exc:
        raise DrawError(f"entree du tirage incomplete : {exc}") from exc


# ------------------------------------------------------------------ OE de Buffett (H4.3) et numerateur de P

def p_numerator(rows, oe_b) -> tuple[float | None, str | None]:
    """Moyenne des OE_B des OE_YEARS derniers exercices de `rows` (une moyenne <= 0 est gardee).
    Raison : fewer_than_3_years | non_consecutive | missing_oe_b."""
    ends = sorted(r.fiscal_year_end for r in rows)
    if len(ends) < OE_YEARS:
        return None, "fewer_than_3_years"
    last = ends[-OE_YEARS:]
    if bm.fiscal_years_between(last[0], last[-1]) != OE_YEARS - 1:
        return None, "non_consecutive"
    vals = [oe_b.get(e) for e in last]
    if any(v is None for v in vals):
        return None, "missing_oe_b"
    return sum(vals) / OE_YEARS, None


# ------------------------------------------------------------------ ligne de signaux a T (H4.4, H4.5)

def _tri(criteria: dict) -> bool | None:
    """Faux si un critere est faux ; sinon None si un critere est inconnu ; sinon vrai."""
    vals = list(criteria.values())
    if any(v is False for v in vals):
        return False
    return None if any(v is None for v in vals) else True


def _defensive(rows, last, pe: float | None, pb: float | None, cr: float | None,
               pe_reason: str | None = None, pb_reason: str | None = None) -> dict:
    """Criteres de Graham (H4.5), chacun True / False / None (non calculable).
    BPA moyen <= 0 ou fonds propres <= 0 : echec (False) ; entree manquante : None."""
    if pb is None:
        pb_ok = False if pb_reason == "non_positive_book" else None
    elif pb <= PB_MAX:
        pb_ok = True
    elif pe is None:
        pb_ok = False if pe_reason == "non_positive_earnings" else None
    else:
        pb_ok = pe * pb <= PE_X_PB_MAX
    ca, cl, debt = last["current_assets"], last["current_liabilities"], last["debt_noncurrent"]
    debt_ok = None if ca is None or cl is None or debt is None else debt <= ca - cl
    nis = [r["net_income"] for r in rows]
    ends = sorted(r.fiscal_year_end for r in rows)
    if any(v is not None and v <= 0 for v in nis):
        earnings = False
    elif (any(v is None for v in nis) or len(rows) < EARNINGS_YEARS
          or bm.fiscal_years_between(ends[0], ends[-1]) != len(rows) - 1):
        earnings = None
    else:
        earnings = True
    pe_ok = False if pe is None and pe_reason == "non_positive_earnings" else None if pe is None else pe <= PE_MAX
    return {"pe": pe_ok, "pb_or_pe_x_pb": pb_ok,
            "current_ratio": None if cr is None else cr >= CURRENT_RATIO_MIN,
            "debt": debt_ok, "earnings_positive": earnings}


def signal_row(vr, first_10k: date | None, cf) -> dict:
    """Ligne de signaux d'un titre a T : P (OE de Buffett / cap), V1 (1 / (P/E x P/B)),
    V2 (NCAV / cap), EY et BM (reference, repris de H3) et filtres Graham. Aucune imputation :
    une valeur absente reste None avec sa raison."""
    base = h3.signal_row(vr, first_10k)
    rows, last, cap = vr.company.rows, vr.company.rows[-1], vr.market_cap
    reasons = {k: v for k, v in base["reasons"].items() if k in ("EY", "BM")}
    out = {k: base[k] for k in ("t", "price_day", "symbol", "fiscal_year", "filed", "first_10k",
                                "cap", "EY", "BM", "guard")}
    out["cap_floor_ok"] = None if cap is None else cap >= CAP_FLOOR
    cap_ok = cap is not None and cap > 0
    oe_b = owner_earnings_b(cf, rows)
    out["oe_b"] = {d.isoformat(): v for d, v in oe_b.items()}
    out["da_methods"] = {r.fiscal_year_end.isoformat(): depreciation(cf, r)[1] for r in rows}
    mean, why = p_numerator(rows, oe_b)
    out["P"] = mean / cap if mean is not None and cap_ok else None
    if not cap_ok:
        reasons["P"] = "missing_cap"
    elif why:
        reasons["P"] = why
    price = None if vr.raw_close is None or vr.split_factor is None else vr.raw_close * vr.split_factor
    pe_r, pb_r = gm.pe_graham(rows, price), gm.pb(last, cap)
    pe, pbv = pe_r.value, pb_r.value
    out["pe"], out["pb"] = pe, pbv
    out["V1"] = 1 / (pe * pbv) if pe is not None and pbv is not None else None
    if out["V1"] is None:
        reasons["V1"] = pe_r.reason or pb_r.reason
    nc = gm.ncav(last)
    out["V2"] = nc.value / cap if nc.value is not None and cap_ok else None
    if out["V2"] is None:
        reasons["V2"] = "missing_cap" if not cap_ok else nc.reason
    out["net_net"] = (None if nc.value is None else False if nc.value <= 0
                      else None if not cap_ok else cap <= NET_NET_FRACTION * nc.value)
    detail = _defensive(rows, last, pe, pbv, gm.current_ratio(last).value, pe_r.reason, pb_r.reason)
    out["defensive_detail"], out["defensive"] = detail, _tri(detail)
    out["reasons"] = reasons
    return out


# ------------------------------------------------------------------ cohortes, analyse, decision (H4.4-H4.6)

formation_date, horizon_end = h3.formation_date, h3.horizon_end
COHORTS = h3.COHORTS


def exclusion(row: dict | None) -> str | None:
    """Raison d'exclusion de l'intersection H4.4 (avant rendement), None si inclus.
    Ordre : ligne absente, erreur, garde de prix/reutilisation, plancher 50 M$, signal manquant."""
    if row is None:
        return "no_row"
    if "error" in row:
        return "error:" + row["error"].split(":")[0]
    if row["guard"]:
        return row["guard"]
    if row["cap"] is None:
        return "missing_cap"
    if row.get("cap_floor_ok") is not True:        # echec ferme : plancher non etabli -> exclu
        return "cap_below_50m"
    for k in ("P", "EY", "BM"):
        if row[k] is None:
            return f"{k}:{row['reasons'].get(k, 'missing')}"
    return None


def _mean(xs: list[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def _graham(year: int, candidates: dict[str, dict], inc: dict[str, dict], valid: bool) -> dict:
    """Portefeuilles Graham d'une cohorte 1 an : candidats sans erreur ni garde, au-dessus du
    plancher, avec rendement 1 an. Aucun critere, rapportes tels quels."""
    out: dict = {"year": year, "valid": valid, "n_candidates": len(candidates),
                 "mean_r_intersection": _mean([v["r"] for v in inc.values()])}
    for key in ("defensive", "net_net"):
        true = sorted(s for s, v in candidates.items() if v[key] is True)
        out[key] = {"n": len(true), "n_unevaluable": sum(v[key] is None for v in candidates.values()),
                    "mean_r": _mean([candidates[s]["r"] for s in true]), "members": true}
    return out


def cohort(rows: Mapping[str, dict], bars: Mapping[str, list], year: int, h: int) -> dict:
    """Une cohorte (annee, horizon). ``rows`` : symbole de l'univers -> ligne de signaux a T."""
    end = horizon_end(year, h)
    excluded: dict[str, int] = {}
    excl_returns: list[float] = []
    inc: dict[str, dict] = {}
    cands: dict[str, dict] = {}
    n_trunc = 0
    for sym, row in sorted(rows.items()):
        why = exclusion(row)
        fr = None
        if row is not None and "error" not in row and row.get("price_day") and row["symbol"] in bars:
            fr = h3.forward_return(bars[row["symbol"]], date.fromisoformat(row["price_day"]), end)
        if fr is not None and not row["guard"] and row.get("cap_floor_ok") is True:
            cands[sym] = dict(row, r=fr["r"])
        if why is None and fr is None:
            why = "no_forward_return"
        if why is not None:
            excluded[why] = excluded.get(why, 0) + 1
            if fr is not None:
                excl_returns.append(fr["r"])
            continue
        inc[sym] = dict(row, r=fr["r"], truncated=fr["truncated"])
        n_trunc += fr["truncated"]
    syms = sorted(inc)
    r = [inc[s]["r"] for s in syms]
    valid = len(syms) >= MIN_COHORT
    out = {"year": year, "h": h, "t": formation_date(year).isoformat(), "end": end.isoformat(),
           "universe": len(rows), "n": len(syms), "valid": valid, "excluded": excluded,
           "truncated": n_trunc, "mean_r_included": _mean(r), "mean_r_excluded": _mean(excl_returns),
           "n_excluded_with_return": len(excl_returns)}
    ic = {k: h3.spearman([inc[s][k] for s in syms], r) for k in ("P", "EY", "BM")}
    for k in ("V1", "V2"):
        have = [s for s in syms if inc[s][k] is not None]
        out[f"n_{k}"] = len(have)
        ic[k] = (h3.spearman([inc[s][k] for s in have], [inc[s]["r"] for s in have])
                 if len(have) >= V_MIN else None)
    out["ic"] = ic
    caps = sorted(syms, key=lambda s: (inc[s]["cap"], s))
    half = len(caps) // 2
    small, large = caps[:half], caps[half:]
    out["ic_P_small"] = h3.spearman([inc[s]["P"] for s in small], [inc[s]["r"] for s in small])
    out["ic_P_large"] = h3.spearman([inc[s]["P"] for s in large], [inc[s]["r"] for s in large])
    if h == 1:
        out["top_P"] = h3.top_quintile([(s, inc[s]["P"]) for s in syms])
        out["top_BM"] = h3.top_quintile([(s, inc[s]["BM"]) for s in syms])
        out["members"] = syms
        out["price_days"] = {s: inc[s]["price_day"] for s in syms}
        out["bar_symbol"] = {s: inc[s]["symbol"] for s in syms}
        out["graham"] = _graham(year, cands, inc, valid)
    return out


def _portfolios(bars, cohorts_1y: Sequence[dict]) -> dict:
    out = {}
    for name, key in (("top_P", "top_P"), ("top_BM", "top_BM"), ("universe", "members")):
        level, series, annual = 1.0, [1.0], []
        for c in cohorts_1y:
            path = h3.portfolio_path(bars, c, c[key])
            series += [level * v for v in path]
            annual.append({"year": c["year"], "r": path[-1] - 1.0, "n": len(c[key])})
            level *= path[-1]
        out[name] = {"annual": annual, "cumulative": level - 1.0,
                     "max_drawdown_monthly": h3.max_drawdown(series)}
    return out


def analyze(rows_by_year: Mapping[int, Mapping[str, dict]], bars: Mapping[str, list]) -> dict:
    """Resultat H4 complet (H4.4-H4.6). ``rows_by_year[y][sym]`` : ligne de signaux a T(y)."""
    res: dict = {"label": LABEL, "cohorts": {}}
    for h, years in COHORTS.items():
        res["cohorts"][h] = [cohort(rows_by_year.get(y, {}), bars, y, h) for y in years]
    res["graham"] = [c["graham"] for c in res["cohorts"][1]]      # toujours rapporte, meme NON EVALUABLE
    one = [c for c in res["cohorts"][1] if c["valid"]]
    res["valid_1y"] = len(one)
    tests = {k: h3.t_greater([c["ic"][k] for c in one if c["ic"][k] is not None]) for k in VARIANTS}
    adj = h3.holm({k: tests[k]["p"] for k in VARIANTS})
    for k in VARIANTS:
        tests[k]["p_holm"] = adj[k]
    paired = {}
    for ref in REFERENCE:
        d = [c["ic"]["P"] - c["ic"][ref] for c in one if c["ic"]["P"] is not None and c["ic"][ref] is not None]
        paired[f"P-{ref}"] = h3.t_greater(d)
    res["tests"], res["paired"] = tests, paired
    res["reference_ic"] = {k: h3.t_greater([c["ic"][k] for c in one if c["ic"][k] is not None])
                           for k in REFERENCE}
    res["size"] = {k: h3.t_greater([c[f"ic_P_{k}"] for c in one if c[f"ic_P_{k}"] is not None])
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
    """H4.5 / H4.6 : (verdict, code de sortie, criteres) sur la variante P."""
    if n_valid < MIN_VALID_1Y:
        return "NON EVALUABLE", 3, None
    p = tests["P"]
    a = p["mean"] is not None and p["mean"] > 0 and p["p_holm"] < ALPHA
    b = all(q["mean"] is not None and q["mean"] > 0 and q["p"] < ALPHA for q in paired.values())
    return ("ATTEINT", 0, {"a": a, "b": b}) if a and b else ("NON ATTEINT", 1, {"a": a, "b": b})
