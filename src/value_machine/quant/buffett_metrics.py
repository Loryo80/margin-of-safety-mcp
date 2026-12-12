"""Metriques Buffett (PROJECT_PLAN 4.2). 100 % deterministe, aucune donnee de prix.

- ROIC total = NOPAT / capital moyen (capitaux propres + dette) ; ROIC ex-cash = NOPAT /
  capital moyen (capitaux propres + dette - cash excedentaire). Capital = MOYENNE
  ouverture/cloture (REGISTER, gele 2026-12-07) : l'ouverture est la cloture de l'exercice
  precedent (350-380 jours avant) ; sans elle -> None ("no_opening_balance"). Pour 10
  ROIC, construire 11 exercices. Garde : capital moyen <= 0 ou < 5 % du CA -> None
  ("distorted_invested_capital"), jamais un ratio aberrant.
- FCF_ex_SBC_Conservative = OCF - CapEx total - SBC (penalise aussi le CapEx de croissance).
- Owner_Earnings_Maint_Est = OCF - CapEx maint - SBC, CapEx maint =
  min(CapEx total, mediane(CapEx/CA) x CA). Mediane sur les exercices <= Y dans une
  fenetre de 10 ans : jamais d'annee future (Point-in-Time).
- Dilution nette : variation des actions diluees (base de split la plus recente).

Le "$1 Test" (valeur de marche creee par dollar retenu) demande des prix : Phase 2.
"""
from __future__ import annotations

import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date

from value_machine.quant import financials_10y as f10
from value_machine.quant import revenue as rv

MIN_CAPITAL_TO_REVENUE = 0.05      # PROJECT_PLAN 4.2
MAINT_CAPEX_WINDOW_YEARS = 10      # PROJECT_PLAN 4.2 (mediane 10 ans)

DebtOf = Callable[[f10.FinancialYear], float | None]


def default_debt(r: f10.FinancialYear) -> float | None:
    return r["debt"]


@dataclass(frozen=True)
class Ratio:
    value: float | None
    reason: str | None = None           # None si value calculee
    provisional: bool = False           # depend d'une definition non gelee (dette)


OPENING_MIN_DAYS, OPENING_MAX_DAYS = 350, 380   # bilan d'ouverture = cloture de N-1


def is_opening_of(prev: f10.FinancialYear | None, r: f10.FinancialYear) -> bool:
    return prev is not None and OPENING_MIN_DAYS <= (r.fiscal_year_end - prev.fiscal_year_end).days <= OPENING_MAX_DAYS


def _capital(r: f10.FinancialYear, debt_of: DebtOf, minus_cash: bool) -> float | None:
    parts = [r["equity"], debt_of(r)] + ([r["excess_cash"]] if minus_cash else [])
    if any(p is None for p in parts):
        return None
    return parts[0] + parts[1] - (parts[2] if minus_cash else 0.0)


def _roic(r: f10.FinancialYear, prev: f10.FinancialYear | None, debt_of: DebtOf, minus_cash: bool) -> Ratio:
    provisional = not f10.DEBT_DEFINITION_FROZEN
    if not is_opening_of(prev, r):
        return Ratio(None, "no_opening_balance", provisional)
    nopat, revenue = r["nopat"], r["revenue"]
    closing, opening = _capital(r, debt_of, minus_cash), _capital(prev, debt_of, minus_cash)
    if nopat is None or revenue is None or closing is None or opening is None:
        return Ratio(None, "missing_input", provisional)
    capital = (opening + closing) / 2
    if capital <= 0 or revenue <= 0 or capital < MIN_CAPITAL_TO_REVENUE * revenue:
        return Ratio(None, "distorted_invested_capital", provisional)
    return Ratio(nopat / capital, None, provisional)


def roic_total(r: f10.FinancialYear, prev: f10.FinancialYear | None, *, debt_of: DebtOf = default_debt) -> Ratio:
    """``prev`` = exercice precedent (bilan d'ouverture)."""
    return _roic(r, prev, debt_of, minus_cash=False)


def roic_ex_cash(r: f10.FinancialYear, prev: f10.FinancialYear | None, *, debt_of: DebtOf = default_debt) -> Ratio:
    return _roic(r, prev, debt_of, minus_cash=True)


@dataclass(frozen=True)
class Summary:
    mean: float | None
    median: float | None
    stdev: float | None
    n: int
    n_missing: int


def summarize(values: Sequence[float | None]) -> Summary:
    xs = [v for v in values if v is not None]
    missing = len(values) - len(xs)
    if not xs:
        return Summary(None, None, None, 0, missing)
    sd = statistics.stdev(xs) if len(xs) >= 2 else None
    return Summary(statistics.fmean(xs), statistics.median(xs), sd, len(xs), missing)


def fcf_ex_sbc_conservative(r: f10.FinancialYear) -> float | None:
    if r["ocf"] is None or r["capex"] is None or r["sbc"] is None:
        return None
    return r["ocf"] - r["capex"] - r["sbc"]


def fiscal_years_between(earlier: date, later: date) -> int:
    """Nombre d'exercices entre deux fins d'exercice (arrondi des jours / 365,2425).
    Pas l'ecart d'annees civiles : un exercice de 52/53 semaines peut se clore deux fois
    la meme annee civile (2016-01-02 puis 2016-12-31 = 1 exercice, pas 0)."""
    return round((later - earlier).days / 365.2425)


@dataclass(frozen=True)
class MaintParts:
    """CapEx de maintenance et ce qui le compose (REGISTER 0.1.25, S33.2)."""
    value: float | None
    reason: str | None = None
    median_ratio: float | None = None
    window_years: int = 0


def maint_capex_parts(rows: Sequence[f10.FinancialYear], r: f10.FinancialYear) -> MaintParts:
    """CapEx de maintenance de l'exercice ``r`` : min(capex, mediane(capex/CA, fenetre) x CA).
    Fenetre et exercice melanges (CA corrige et CA douteux, REGISTER 0.1.13) : rien n'est calcule."""
    window = [
        x for x in rows
        if 0 <= fiscal_years_between(x.fiscal_year_end, r.fiscal_year_end) < MAINT_CAPEX_WINDOW_YEARS
        and x["capex"] is not None and x["revenue"] not in (None, 0)
    ]
    if r["capex"] is None or r["revenue"] is None or not window:
        return MaintParts(None, "missing_input")
    if rv.is_mixed([*window, r]):
        return MaintParts(None, rv.MIXED_DEFINITIONS)
    median = statistics.median(x["capex"] / x["revenue"] for x in window)
    return MaintParts(min(r["capex"], median * r["revenue"]), None, median, len(window))


def _maint_capex(rows: Sequence[f10.FinancialYear], r: f10.FinancialYear) -> Ratio:
    p = maint_capex_parts(rows, r)
    return Ratio(p.value, p.reason)


def maint_capex_year(rows: Sequence[f10.FinancialYear], r: f10.FinancialYear) -> Ratio:
    """CapEx de maintenance de l'exercice ``r`` avec sa raison ; meme regle que `maint_capex`."""
    return _maint_capex(rows, r)


def owner_earnings_year(rows: Sequence[f10.FinancialYear], r: f10.FinancialYear) -> Ratio:
    """Owner_Earnings_Maint_Est de l'exercice ``r`` avec sa raison ; ``rows`` : exercices de la mediane."""
    if r["ocf"] is None or r["sbc"] is None:
        return Ratio(None, "missing_input")
    maint = _maint_capex(rows, r)
    return maint if maint.value is None else Ratio(r["ocf"] - maint.value - r["sbc"])


def owner_earnings_maint_est(rows: Sequence[f10.FinancialYear]) -> dict[date, float | None]:
    """Par exercice ; None si une entree manque ou si les CA de la fenetre sont melanges."""
    ordered = sorted(rows, key=lambda r: r.fiscal_year_end)
    return {r.fiscal_year_end: owner_earnings_year(ordered, r).value for r in ordered}


def maint_capex(rows: Sequence[f10.FinancialYear]) -> dict[date, float | None]:
    """CapEx de maintenance par exercice : min(capex, mediane(capex/CA, fenetre) x CA).
    Meme fenetre et meme regle que `owner_earnings_maint_est`, mais ne demande que capex et CA
    (ni OCF ni SBC). None si capex ou CA manque, fenetre vide ou CA melanges."""
    ordered = sorted(rows, key=lambda r: r.fiscal_year_end)
    return {r.fiscal_year_end: _maint_capex(ordered, r).value for r in ordered}


@dataclass(frozen=True)
class Dilution:
    change: float | None
    cagr: float | None
    first_year: int | None
    last_year: int | None


def net_dilution(rows: Sequence[f10.FinancialYear]) -> Dilution:
    pts = sorted(
        (r.fiscal_year_end, r["diluted_shares_latest_basis"]) for r in rows
        if r["diluted_shares_latest_basis"] is not None
    )
    if len(pts) < 2:
        return Dilution(None, None, None, None)
    (e0, s0), (e1, s1) = pts[0], pts[-1]
    n = fiscal_years_between(e0, e1)
    if s0 <= 0 or s1 <= 0 or n < 1:          # actions non positives ou un seul exercice : inconnu
        return Dilution(None, None, e0.year, e1.year)
    return Dilution(s1 / s0 - 1, (s1 / s0) ** (1 / n) - 1, e0.year, e1.year)


@dataclass(frozen=True)
class YearMetrics:
    roic_total: Ratio
    roic_ex_cash: Ratio
    fcf_ex_sbc_conservative: float | None
    owner_earnings_maint_est: float | None


@dataclass(frozen=True)
class BuffettReport:
    by_year: dict[date, YearMetrics]
    roic_total: Summary
    roic_ex_cash: Summary
    dilution: Dilution
    provisional: bool


def buffett_report(
    rows: Sequence[f10.FinancialYear],
    *,
    opening: f10.FinancialYear | None = None,
    history: Sequence[f10.FinancialYear] = (),
    debt_of: DebtOf = default_debt,
) -> BuffettReport:
    """Metriques sur la fenetre ``rows``. ``opening`` = exercice precedant la fenetre,
    utilise comme bilan d'ouverture du premier ROIC ; il n'entre dans aucun resume.
    ``history`` = exercices anterieurs a ``rows`` (opening compris), qui ne servent qu'a la
    mediane CapEx des Owner Earnings (REGISTER : mediane 10 ans). Sans ``history``, ``opening``
    seul complete la mediane."""
    ordered = sorted(rows, key=lambda r: r.fiscal_year_end)
    earlier = list(history)
    if opening is not None and all(h.fiscal_year_end != opening.fiscal_year_end for h in earlier):
        earlier.append(opening)
    oe = owner_earnings_maint_est([*earlier, *ordered])
    by_year = {
        r.fiscal_year_end: YearMetrics(
            roic_total(r, prev, debt_of=debt_of), roic_ex_cash(r, prev, debt_of=debt_of),
            fcf_ex_sbc_conservative(r), oe[r.fiscal_year_end],
        )
        for prev, r in zip([opening, *ordered[:-1]], ordered, strict=True)
    }
    return BuffettReport(
        by_year,
        summarize([m.roic_total.value for m in by_year.values()]),
        summarize([m.roic_ex_cash.value for m in by_year.values()]),
        net_dilution(ordered),
        provisional=not f10.DEBT_DEFINITION_FROZEN,
    )
