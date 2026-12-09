"""Allocation du capital : ratios annuels et rendements au prix (module pur).

Descriptif seulement : aucun seuil, aucun drapeau. Une valeur inconnue reste None avec une
raison ; un 0 tague est une vraie valeur (REGISTER "Serveur MCP 0.1.7", points 3 et 6).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from value_machine.quant import buffett_metrics as bm
from value_machine.quant import financials_10y as f10

MISSING_INPUT = "missing_input"
NON_POSITIVE_DENOMINATOR = "non_positive_denominator"
NON_POSITIVE_MARKET_CAP = "non_positive_market_cap"  # meme nom que oe_yield (valuation.py)
BASIS = "last_fiscal_year"


def payout_ratio(r: f10.FinancialYear) -> bm.Ratio:
    """dividends_paid / net_income ; inconnu si une entree manque, rien si net_income <= 0."""
    div, ni = r["dividends_paid"], r["net_income"]
    if div is None or ni is None:
        return bm.Ratio(None, MISSING_INPUT)
    if ni <= 0:
        return bm.Ratio(None, NON_POSITIVE_DENOMINATOR)
    return bm.Ratio(div / ni)


def shareholder_return_to_fcf(r: f10.FinancialYear) -> bm.Ratio:
    """(dividendes + rachats) / (ocf - capex) ; un dividende inconnu n'est pas compte comme 0."""
    div, buy, ocf, capex = r["dividends_paid"], r["buybacks"], r["ocf"], r["capex"]
    if None in (div, buy, ocf, capex):
        return bm.Ratio(None, MISSING_INPUT)
    fcf = ocf - capex
    if fcf <= 0:
        return bm.Ratio(None, NON_POSITIVE_DENOMINATOR)
    return bm.Ratio((div + buy) / fcf)


def buybacks_to_fcf(r: f10.FinancialYear) -> bm.Ratio:
    """rachats / (ocf - capex) ; ne depend pas du dividende, donc connu sans balise de dividende."""
    buy, ocf, capex = r["buybacks"], r["ocf"], r["capex"]
    if None in (buy, ocf, capex):
        return bm.Ratio(None, MISSING_INPUT)
    fcf = ocf - capex
    if fcf <= 0:
        return bm.Ratio(None, NON_POSITIVE_DENOMINATOR)
    return bm.Ratio(buy / fcf)


@dataclass(frozen=True)
class CapitalReturn:
    fiscal_year_end: date
    basis: str
    dividend_yield: bm.Ratio
    buyback_yield: bm.Ratio
    shareholder_yield: bm.Ratio


def _yield(amount: float | None, cap_ratio: bm.Ratio | None, market_cap: float | None) -> bm.Ratio:
    if cap_ratio is not None:
        return cap_ratio
    if amount is None:
        return bm.Ratio(None, MISSING_INPUT)
    return bm.Ratio(amount / market_cap)


def capital_return(r: f10.FinancialYear, market_cap: float | None,
                   market_cap_reason: str | None) -> CapitalReturn:
    """Rendements = montant du dernier exercice annuel / capitalisation (pas des TTM)."""
    blocked: bm.Ratio | None = None
    if market_cap is None:
        blocked = bm.Ratio(None, market_cap_reason or MISSING_INPUT)
    elif market_cap <= 0:
        blocked = bm.Ratio(None, NON_POSITIVE_MARKET_CAP)
    div, buy = r["dividends_paid"], r["buybacks"]
    dy = _yield(div, blocked, market_cap)
    by = _yield(buy, blocked, market_cap)
    if blocked is not None:
        sy = blocked
    elif dy.value is None or by.value is None:
        sy = bm.Ratio(None, MISSING_INPUT)
    else:
        sy = bm.Ratio(dy.value + by.value)
    return CapitalReturn(r.fiscal_year_end, BASIS, dy, by, sy)
