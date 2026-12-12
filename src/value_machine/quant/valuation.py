"""Valorisation (PROJECT_PLAN 4.3). Parametres geles dans docs/REGISTER.md le 2026-12-07,
avant tout calcul de prix, de DGS10, d'EPV ou de Reverse DCF.

Fonctions pures : le prix et DGS10 sont des ENTREES (providers/prices, providers/fred).
Aucune valeur n'est inventee : entree manquante ou hors domaine -> ``value=None`` + raison.

- r_f = max(DGS10, 4 %) ; DGS10 est publie par FRED en POURCENT (4.25 = 4.25 %).
- EPV (Greenwald, croissance nulle) : NOPAT normalise / (r_f + 5 %), + cash excedentaire
  - dette pour les fonds propres.
- Owner Earnings Yield : OE_0 / capitalisation, rapporte face a r_f.
- Reverse DCF : croissance annuelle g des OE (annees 1-10) qui egalise la valeur actuelle
  au hurdle de 10 % (+ valeur terminale Gordon, g_T = 2 %) et la capitalisation.
"""
from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from value_machine.quant import buffett_metrics as bm
from value_machine.quant import financials_10y as f10
from value_machine.quant import revenue as rv

# --- geles (docs/REGISTER.md) ---------------------------------------------------------
RF_FLOOR = 0.04
EPV_PREMIUM = 0.05
HURDLE = 0.10
HORIZON_YEARS = 10
TERMINAL_GROWTH = 0.02
BRACKET = (-0.50, 1.00)
TOLERANCE = 1e-6
MAX_ITERATIONS = 200
MIN_MARGIN_YEARS = 5


@dataclass(frozen=True)
class Value:
    value: float | None
    reason: str | None = None


def risk_free(dgs10_percent: float | None) -> Value:
    """DGS10 en pourcent (FRED) -> taux decimal plancher a 4 %."""
    if dgs10_percent is None:
        return Value(None, "missing_dgs10")
    return Value(max(dgs10_percent / 100.0, RF_FLOOR))


def wacc_epv(rf: float) -> float:
    return rf + EPV_PREMIUM


# ------------------------------------------------------------------ EPV

@dataclass(frozen=True)
class NopatParts:
    """NOPAT normalise et ce qui le compose (REGISTER 0.1.25, S33.1)."""
    value: float | None
    reason: str | None = None
    margin_median: float | None = None
    margin_years: int = 0
    tax_rate_median: float | None = None
    revenue: float | None = None
    revenue_fiscal_year_end: date | None = None


def nopat_parts(rows: Sequence[f10.FinancialYear]) -> NopatParts:
    ordered = sorted(rows, key=lambda r: r.fiscal_year_end)
    if not ordered:
        return NopatParts(None, "no_rows")
    used = [r for r in ordered if r["ebit"] is not None and r["revenue"] is not None and r["revenue"] > 0]
    margins = [r["ebit"] / r["revenue"] for r in used]
    if len(margins) < MIN_MARGIN_YEARS:
        return NopatParts(None, "too_few_margin_years")
    taxes = [r["tax_rate_normalized"] for r in ordered if r["tax_rate_normalized"] is not None]
    revenue = ordered[-1]["revenue"]
    if revenue is None or revenue <= 0 or not taxes:
        return NopatParts(None, "missing_input")
    if rv.is_mixed([*used, ordered[-1]]):      # marge mediane d'une definition x CA d'une autre : jamais
        return NopatParts(None, rv.MIXED_DEFINITIONS)
    margin, tax = statistics.median(margins), statistics.median(taxes)
    return NopatParts(margin * revenue * (1 - tax), None, margin, len(margins), tax, revenue, ordered[-1].fiscal_year_end)


def nopat_normalized(rows: Sequence[f10.FinancialYear]) -> Value:
    p = nopat_parts(rows)
    return Value(p.value, p.reason)


@dataclass(frozen=True)
class EPV:
    operations: float | None
    equity: float | None
    reason: str | None = None
    missing_inputs: tuple[str, ...] = ()     # 0.1.12 : entrees absentes si missing_balance_sheet


def epv(rows: Sequence[f10.FinancialYear], rf: float) -> EPV:
    n = nopat_normalized(rows)
    if n.value is None:
        return EPV(None, None, n.reason)
    ops = n.value / wacc_epv(rf)
    last = max(rows, key=lambda r: r.fiscal_year_end)
    absent = tuple(k for k in ("excess_cash", "debt") if last[k] is None)
    if absent:
        return EPV(ops, None, "missing_balance_sheet", absent)
    return EPV(ops, ops + last["excess_cash"] - last["debt"])


# ------------------------------------------------------------------ Owner Earnings

def owner_earnings_base(rows: Sequence[f10.FinancialYear],
                        history: Sequence[f10.FinancialYear] = ()) -> Value:
    """OE_0 = Owner_Earnings_Maint_Est du dernier exercice (REGISTER). ``history`` : exercices
    anterieurs, pour la mediane CapEx 10 ans seulement."""
    ordered = sorted(rows, key=lambda r: r.fiscal_year_end)
    if not ordered:
        return Value(None, "no_rows")
    oe = bm.owner_earnings_year([*history, *ordered], ordered[-1])
    return Value(oe.value, oe.reason)


@dataclass(frozen=True)
class OEDetail:
    """Composantes de OE_0 sur le MEME exercice (REGISTER 0.1.25, S33.2) ; tout None si OE_0 l'est."""
    fiscal_year_end: date | None = None
    ocf: float | None = None
    capex: float | None = None
    sbc: float | None = None
    maintenance_capex: float | None = None
    capex_to_revenue_median: float | None = None
    median_years: int | None = None
    growth_capex_excluded: float | None = None
    fcf_after_sbc: float | None = None
    reason: str | None = None


def owner_earnings_detail(rows: Sequence[f10.FinancialYear],
                          history: Sequence[f10.FinancialYear] = ()) -> OEDetail:
    base = owner_earnings_base(rows, history)
    if base.value is None:
        return OEDetail(reason=base.reason)
    ordered = sorted(rows, key=lambda r: r.fiscal_year_end)
    last = ordered[-1]
    parts = bm.maint_capex_parts([*history, *ordered], last)
    return OEDetail(last.fiscal_year_end, last["ocf"], last["capex"], last["sbc"], parts.value, parts.median_ratio,
                    parts.window_years, last["capex"] - parts.value, bm.fcf_ex_sbc_conservative(last))


@dataclass(frozen=True)
class Yield:
    value: float | None
    spread_vs_rf: float | None
    reason: str | None = None


def owner_earnings_yield(oe0: float | None, market_cap: float | None, rf: float | None) -> Yield:
    if oe0 is None or market_cap is None:
        return Yield(None, None, "missing_input")
    if market_cap <= 0:
        return Yield(None, None, "non_positive_market_cap")
    y = oe0 / market_cap
    return Yield(y, None if rf is None else y - rf)


# ------------------------------------------------------------------ Reverse DCF

def present_value(oe0: float, g: float) -> float:
    """VA au hurdle des OE croissant a g pendant 10 ans + valeur terminale Gordon."""
    pv, oe = 0.0, oe0
    for t in range(1, HORIZON_YEARS + 1):
        oe *= 1 + g
        pv += oe / (1 + HURDLE) ** t
    terminal = oe * (1 + TERMINAL_GROWTH) / (HURDLE - TERMINAL_GROWTH)
    return pv + terminal / (1 + HURDLE) ** HORIZON_YEARS


@dataclass(frozen=True)
class ImpliedGrowth:
    value: float | None
    reason: str | None = None
    iterations: int = 0


def reverse_dcf(oe0: float | None, market_cap: float | None) -> ImpliedGrowth:
    if oe0 is None or market_cap is None:
        return ImpliedGrowth(None, "missing_input")
    if oe0 <= 0:
        return ImpliedGrowth(None, "non_positive_base")
    if market_cap <= 0:
        return ImpliedGrowth(None, "non_positive_market_cap")
    lo, hi = BRACKET
    if present_value(oe0, lo) > market_cap:
        return ImpliedGrowth(None, "below_bracket")
    if present_value(oe0, hi) < market_cap:
        return ImpliedGrowth(None, "above_bracket")
    for i in range(1, MAX_ITERATIONS + 1):
        mid = (lo + hi) / 2
        if present_value(oe0, mid) < market_cap:
            lo = mid
        else:
            hi = mid
        if hi - lo <= TOLERANCE:
            return ImpliedGrowth((lo + hi) / 2, None, i)
    return ImpliedGrowth(None, "no_convergence", MAX_ITERATIONS)
