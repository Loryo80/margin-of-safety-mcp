"""Scores Piotroski F (2000), Altman Z'' (1995), Altman Z (1968) et M-score de Beneish (1999)
(module pur, sans I/O).

Chiffres descriptifs seulement : aucun classement, aucune zone, aucun drapeau. Les seuils publies
sont des reperes nommes ; l'utilisateur juge (REGISTER "Serveur MCP 0.1.8", points 2 a 9).
Ecarts assumes aux articles (point 7) : resultat = `net_income` du depot (plus d'elements
extraordinaires en US GAAP depuis ASU 2015-01) ; dette = dette TOTALE gelee (`default_debt`),
pas la dette a long terme ; actions = diluees en base la plus recente ; EBIT = champ `ebit`.

Beneish (REGISTER "Serveur MCP 0.1.9", points 2 a 7) : modele non pondere de 1999 (8 indices),
coefficients de Beneish, Lee et Nichols 2013, annexe A. Repere `BENEISH_REFERENCE` = -1.78, le
seuil de l'article : dans l'article, un score plus eleve rapproche la societe des manipulateurs de
l'echantillon de 1982-1992 ; ce n'est ni un classement ni un drapeau. Ecarts assumes (point 7) :
dette TOTALE gelee au lieu de la dette a long terme (LVGI) ; D&A quand la depreciation seule n'est
pas balisee (DEPI) ; SG&A = frais commerciaux + administratifs du meme depot quand le total n'est
pas balise (SGAI) ; `net_income` au lieu du resultat avant elements extraordinaires ; TATA par le
tableau des flux (version 2013), pas la methode bilancielle de 1999.
"""
from __future__ import annotations

import operator
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date

from value_machine.quant import buffett_metrics as bm
from value_machine.quant import financials_10y as f10
from value_machine.quant import revenue as rv
from value_machine.quant.capital import (
    BASIS,
    MISSING_INPUT,
    NON_POSITIVE_DENOMINATOR,
    NON_POSITIVE_MARKET_CAP,
)

MISSING_PRIOR_YEAR = "missing_prior_year"
MIXED_METHODS = "mixed_methods"
INCOMPLETE = "incomplete_components"

CRITERIA = ("roa_positive", "cfo_positive", "roa_up", "accrual", "leverage_down",
            "current_ratio_up", "no_dilution", "gross_margin_up", "asset_turnover_up")

# Reperes publies (nombres nommes, jamais un classement)
PIOTROSKI_REFERENCE_LOW_MAX = 1     # groupe "bas" 0-1 de l'article
PIOTROSKI_REFERENCE_HIGH_MIN = 8    # groupe "haut" 8-9 de l'article
Z2_REFERENCE = (1.1, 2.6)
Z_REFERENCE = (1.81, 2.99)
Z2_COEFFICIENTS = (6.56, 3.26, 6.72, 1.05)
Z_COEFFICIENTS = (1.2, 1.4, 3.3, 0.6, 1.0)

BENEISH_INDICES = ("dsri", "gmi", "aqi", "sgi", "depi", "sgai", "lvgi", "tata")
BENEISH_INTERCEPT = -4.84
BENEISH_COEFFICIENTS = {"dsri": 0.920, "gmi": 0.528, "aqi": 0.404, "sgi": 0.892, "depi": 0.115,
                        "sgai": -0.172, "lvgi": -0.327, "tata": 4.679}
BENEISH_REFERENCE = -1.78   # seuil de l'article, repere nomme (jamais un classement)

# Ordre de priorite quand plusieurs raisons se cumulent
_PRIORITY = (MISSING_PRIOR_YEAR, MISSING_INPUT, MIXED_METHODS, NON_POSITIVE_DENOMINATOR)

Val = tuple[float | None, str | None]   # (valeur, raison si inconnue)
FY = f10.FinancialYear


@dataclass(frozen=True)
class Criterion:
    point: int | None
    reason: str | None
    value: float | None
    prior_value: float | None


@dataclass(frozen=True)
class Piotroski:
    score: int | None
    reason: str | None
    components_known: int
    criteria: dict[str, Criterion]


@dataclass(frozen=True)
class AltmanZ2:
    score: float | None
    reason: str | None
    x1: float | None
    x2: float | None
    x3: float | None
    x4: float | None


@dataclass(frozen=True)
class AltmanZ:
    fiscal_year_end: date
    basis: str
    score: float | None
    reason: str | None
    x1: float | None
    x2: float | None
    x3: float | None
    x4: float | None
    x5: float | None


@dataclass(frozen=True)
class Index:
    value: float | None     # l'indice (rapport des deux ratios, ou TATA)
    reason: str | None
    current: float | None   # ratio de t (None pour tata)
    prior: float | None     # ratio de t-1 (None pour tata)


@dataclass(frozen=True)
class Beneish:
    score: float | None
    reason: str | None
    components_known: int
    indices: dict[str, Index]


@dataclass(frozen=True)
class YearScores:
    fiscal_year_end: date
    piotroski: Piotroski
    altman_z2: AltmanZ2
    beneish: Beneish


def _first_reason(*reasons: str | None) -> str | None:
    known = [x for x in reasons if x is not None]
    for p in _PRIORITY:
        if p in known:
            return p
    return known[0] if known else None


def _div(num: float | None, den: float | None) -> Val:
    if num is None or den is None:
        return None, MISSING_INPUT
    if den <= 0:
        return None, NON_POSITIVE_DENOMINATOR
    return num / den, None


def _need(r: FY | None, fn: Callable[[FY], Val]) -> Val:
    """Valeur qui exige un exercice precedent : absent -> missing_prior_year."""
    return (None, MISSING_PRIOR_YEAR) if r is None else fn(r)


def _roa(r: FY, opening: FY | None) -> Val:
    # actif d'OUVERTURE : A(t-1)
    return _need(opening, lambda o: _div(r["net_income"], o["total_assets"]))


def _cfo(r: FY, opening: FY | None) -> Val:
    return _need(opening, lambda o: _div(r["ocf"], o["total_assets"]))


def _turnover(r: FY, opening: FY | None) -> Val:
    return _need(opening, lambda o: _div(r["revenue"], o["total_assets"]))


def _leverage(r: FY, opening: FY | None) -> Val:
    """dette(t) / moyenne(A(t), A(t-1)) ; dette TOTALE gelee (default_debt)."""
    if opening is None:
        return None, MISSING_PRIOR_YEAR
    d, a, a0 = bm.default_debt(r), r["total_assets"], opening["total_assets"]
    if d is None or a is None or a0 is None:
        return None, MISSING_INPUT
    if a <= 0 or a0 <= 0:
        return None, NON_POSITIVE_DENOMINATOR
    return d / ((a + a0) / 2), None


def _current_ratio(r: FY) -> Val:
    return _div(r["current_assets"], r["current_liabilities"])


def _gross_margin(r: FY) -> Val:
    return _div(r["gross_profit"], r["revenue"])


def _shares(r: FY) -> Val:
    v = r["diluted_shares_latest_basis"]
    return (v, None) if v is not None else (None, MISSING_INPUT)


def _single(cur: Val, test: Callable[[float], bool]) -> Criterion:
    v, why = cur
    if why is not None:
        return Criterion(None, why, None, None)
    return Criterion(int(test(v)), None, v, None)


def _compare(cur: Val, prior: Val, op: Callable[[float, float], bool],
             extra_reason: str | None = None) -> Criterion:
    (v, rv), (p, rp) = cur, prior
    why = _first_reason(rv, rp, extra_reason)
    if why is not None:
        return Criterion(None, why, v, p)
    return Criterion(int(op(v, p)), None, v, p)


def _leverage_down(t: FY, prev: FY | None, prev2: FY | None) -> Criterion:
    cur = _leverage(t, prev)
    prior = _need(prev, lambda p: _leverage(p, prev2))
    crit = _compare(cur, prior, operator.lt)
    # clause dette nulle (OU independant) : dette(t) == dette(t-1) == 0, deux valeurs connues ;
    # n'exige ni A(t-2) ni un actif valide (REGISTER 0.1.8 point 3.5)
    if prev is not None and bm.default_debt(t) == 0 and bm.default_debt(prev) == 0:
        return Criterion(1, None, crit.value, crit.prior_value)
    return crit


def _mixed_revenue(t: FY, prev: FY | None) -> str | None:
    """``mixed_methods`` si un des deux CA compares est corrige et l'autre douteux (REGISTER 0.1.13)."""
    return MIXED_METHODS if prev is not None and rv.is_mixed((t, prev)) else None


def _gross_margin_up(t: FY, prev: FY | None) -> Criterion:
    prior = _need(prev, _gross_margin)
    mixed = _mixed_revenue(t, prev)
    if prev is not None and t.gross_profit_method != prev.gross_profit_method:
        mixed = MIXED_METHODS    # jamais une comparaison entre deux definitions
    return _compare(_gross_margin(t), prior, operator.gt, mixed)


def piotroski(t: FY, prev: FY | None, prev2: FY | None) -> Piotroski:
    """Piotroski F de l'exercice t ; prev / prev2 deja verifies consecutifs par l'appelant."""
    roa_t, cfo_t = _roa(t, prev), _cfo(t, prev)
    roa_p = _need(prev, lambda p: _roa(p, prev2))
    criteria = {
        "roa_positive": _single(roa_t, lambda v: v > 0),
        "cfo_positive": _single(cfo_t, lambda v: v > 0),
        "roa_up": _compare(roa_t, roa_p, operator.gt),
        "accrual": _compare(cfo_t, roa_t, operator.gt),
        "leverage_down": _leverage_down(t, prev, prev2),
        "current_ratio_up": _compare(_current_ratio(t), _need(prev, _current_ratio), operator.gt),
        "no_dilution": _compare(_shares(t), _need(prev, _shares), operator.le),  # LARGE
        "gross_margin_up": _gross_margin_up(t, prev),
        "asset_turnover_up": _compare(_turnover(t, prev),
                                      _need(prev, lambda p: _turnover(p, prev2)), operator.gt,
                                      _mixed_revenue(t, prev)),
    }
    points = [cr.point for cr in criteria.values() if cr.point is not None]
    if len(points) == len(CRITERIA):
        return Piotroski(sum(points), None, len(points), criteria)
    return Piotroski(None, INCOMPLETE, len(points), criteria)


def _z_ratios(r: FY) -> list[Val]:
    ca, cl = r["current_assets"], r["current_liabilities"]
    wc = None if ca is None or cl is None else ca - cl
    a = r["total_assets"]
    return [_div(wc, a), _div(r["retained_earnings"], a), _div(r["ebit"], a),
            _div(r["equity"], r["total_liabilities"])]


def _score(xs: list[Val], coefs: tuple[float, ...], first: str | None = None) -> tuple[float | None, str | None]:
    why = first or _first_reason(*(rx for _, rx in xs))
    if why is not None:
        return None, why
    return sum(k * v for k, (v, _) in zip(coefs, xs, strict=True)), None


def altman_z2(r: FY) -> AltmanZ2:
    """Altman Z'' (1995) a la fin de l'exercice ; les 4 ratios sont rendus meme si le score est null."""
    xs = _z_ratios(r)
    score, why = _score(xs, Z2_COEFFICIENTS)
    return AltmanZ2(score, why, *(v for v, _ in xs))


def altman_z(r: FY, market_cap: float | None, market_cap_reason: str | None) -> AltmanZ:
    """Altman Z (1968) : capitalisation au prix rapportee au bilan du dernier exercice
    (meme decalage de dates que Graham). Modele calibre sur des industriels."""
    xs = _z_ratios(r)[:3]
    blocked = None
    if market_cap is None:
        blocked = market_cap_reason or MISSING_INPUT
        x4: Val = (None, blocked)
    elif market_cap <= 0:
        blocked = NON_POSITIVE_MARKET_CAP
        x4 = (None, blocked)
    else:
        x4 = _div(market_cap, r["total_liabilities"])
    xs += [x4, _div(r["revenue"], r["total_assets"])]
    score, why = _score(xs, Z_COEFFICIENTS, blocked)
    return AltmanZ(r.fiscal_year_end, BASIS, score, why, *(v for v, _ in xs))


# ---------- Beneish ----------

def _receivables_ratio(r: FY) -> Val:
    return _div(r["receivables"], r["revenue"])


def _soft_assets(r: FY) -> Val:
    """1 - (actif courant + immobilisations nettes) / actif."""
    ca, ppe, a = r["current_assets"], r["ppe_net"], r["total_assets"]
    if ca is None or ppe is None:
        return None, MISSING_INPUT
    v, why = _div(ca + ppe, a)
    return (None, why) if why is not None else (1 - v, None)


def _sales(r: FY) -> Val:
    v = r["revenue"]
    return (v, None) if v is not None else (None, MISSING_INPUT)


def _dep_rate(r: FY) -> Val:
    """depreciation / (depreciation + immobilisations nettes)."""
    d, ppe = r["depreciation"], r["ppe_net"]
    if d is None or ppe is None:
        return None, MISSING_INPUT
    return _div(d, d + ppe)


def _sga_ratio(r: FY) -> Val:
    return _div(r["sga"], r["revenue"])


def _beneish_leverage(r: FY) -> Val:
    """(passif courant + dette TOTALE gelee) / actif."""
    cl, d = r["current_liabilities"], bm.default_debt(r)
    if cl is None or d is None:
        return None, MISSING_INPUT
    return _div(cl + d, r["total_assets"])


def _change(t: FY, prev: FY | None, ratio: Callable[[FY], Val], prior_on_top: bool = False,
            method: str | tuple[str, ...] | None = None, reads_revenue: bool = False) -> Index:
    """Indice de variation : ratio(t) / ratio(t-1), ou l'inverse (GMI, DEPI). `current` reste
    le ratio de t ; denominateur <= 0 a chaque etage -> non_positive_denominator."""
    (c, rc), (p, rp) = ratio(t), _need(prev, ratio)
    mixed = _mixed_revenue(t, prev) if reads_revenue else None
    names = (method,) if isinstance(method, str) else (method or ())
    if prev is not None and any(getattr(t, m) != getattr(prev, m) for m in names):
        mixed = MIXED_METHODS    # jamais une comparaison entre deux definitions
    why = _first_reason(rc, rp, mixed)
    if why is None:
        v, why = _div(p, c) if prior_on_top else _div(c, p)
        if why is None:
            return Index(v, None, c, p)
    return Index(None, why, c, p)


def _tata(r: FY) -> Index:
    """(resultat net - flux d'exploitation) / actif, exercice t seul."""
    ni, ocf = r["net_income"], r["ocf"]
    v, why = _div(None if ni is None or ocf is None else ni - ocf, r["total_assets"])
    return Index(v, why, None, None)


def beneish(t: FY, prev: FY | None) -> Beneish:
    """M-score de Beneish de l'exercice t ; prev deja verifie consecutif par l'appelant.
    Score null (incomplete_components) des qu'un des 8 indices est inconnu."""
    indices = {
        "dsri": _change(t, prev, _receivables_ratio, method="receivables_method", reads_revenue=True),
        "gmi": _change(t, prev, _gross_margin, prior_on_top=True, method="gross_profit_method",
                       reads_revenue=True),
        "aqi": _change(t, prev, _soft_assets, method="ppe_method"),
        "sgi": _change(t, prev, _sales, reads_revenue=True),
        "depi": _change(t, prev, _dep_rate, prior_on_top=True, method=("depreciation_method", "ppe_method")),
        "sgai": _change(t, prev, _sga_ratio, method="sga_method", reads_revenue=True),
        "lvgi": _change(t, prev, _beneish_leverage),
        "tata": _tata(t),
    }
    known = [k for k in BENEISH_INDICES if indices[k].value is not None]
    if len(known) < len(BENEISH_INDICES):
        return Beneish(None, INCOMPLETE, len(known), indices)
    score = BENEISH_INTERCEPT + sum(BENEISH_COEFFICIENTS[k] * indices[k].value for k in known)
    return Beneish(score, None, len(known), indices)


def yearly_scores(rows: Sequence[FY], history: Sequence[FY]) -> list[YearScores]:
    """Un element par ligne de `rows` (ordre chronologique) ; t-1 et t-2 cherches dans
    l'historique et les lignes, exiges consecutifs (fiscal_years_between == 1)."""
    by_end = {r.fiscal_year_end: r for r in history}
    by_end.update({r.fiscal_year_end: r for r in rows})
    known = sorted(by_end.values(), key=lambda r: r.fiscal_year_end)
    index = {r.fiscal_year_end: i for i, r in enumerate(known)}

    def before(i: int) -> FY | None:
        if i < 1:
            return None
        a, b = known[i - 1], known[i]
        return a if bm.fiscal_years_between(a.fiscal_year_end, b.fiscal_year_end) == 1 else None

    out = []
    for r in sorted(rows, key=lambda x: x.fiscal_year_end):
        i = index[r.fiscal_year_end]
        prev = before(i)
        prev2 = before(i - 1) if prev is not None else None
        out.append(YearScores(r.fiscal_year_end, piotroski(r, prev, prev2), altman_z2(r),
                              beneish(r, prev)))
    return out
