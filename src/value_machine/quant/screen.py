"""Conditions F1 montrees une par une (REGISTER, Finder `vm screen`, F1.3, F1.8, S51.1) : aucun verdict global.

Fonctions pures. ``result`` None veut dire inconnu, avec sa raison, jamais faux.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from value_machine.quant import red_flags as rf

FILTERS = "F1"
FINANCIAL_SIC = range(6000, 6800)
MIN_MARKET_CAP_USD = 300_000_000.0
FISCAL_YEARS = 10
MIN_POSITIVE_YEARS = 9
MIN_MEDIAN_ROIC = 0.10
MIN_ROIC_YEARS = 5
OUT_OF_MODEL = "financial_sector_out_of_model"


@dataclass(frozen=True)
class Condition:
    id: str
    name: str
    result: bool | None
    value: float | int | str | None
    threshold: str
    reason: str | None = None


def _sector(sic: str | None) -> Condition:
    text = f"SIC outside {FINANCIAL_SIC.start}-{FINANCIAL_SIC.stop - 1}"
    try:
        code = int(sic)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return Condition("F1.1", "not_financial", None, sic, text, "sector_unknown")
    return Condition("F1.1", "not_financial", code not in FINANCIAL_SIC, sic, text)


def _market_cap(cap: float | None, reason: str | None) -> Condition:
    text = f"market_cap >= {MIN_MARKET_CAP_USD:.0f} USD"
    if cap is None:
        return Condition("F1.2", "market_cap", None, None, text, reason or "missing_market_cap")
    return Condition("F1.2", "market_cap", cap >= MIN_MARKET_CAP_USD, cap, text)


def _earnings(net_incomes: Sequence[float | None]) -> Condition:
    known = [x for x in net_incomes[-FISCAL_YEARS:] if x is not None]
    positive = sum(1 for x in known if x > 0)
    text = f"net_income > 0 in at least {MIN_POSITIVE_YEARS} of {FISCAL_YEARS} known fiscal years"
    # F1.3 : fausse des que le seuil est hors d'atteinte, meme avec des exercices inconnus
    if len(known) - positive > FISCAL_YEARS - MIN_POSITIVE_YEARS:
        return Condition("F1.3", "positive_net_income_years", False, positive, text)
    if len(known) < FISCAL_YEARS:
        return Condition("F1.3", "positive_net_income_years", None, positive, text,
                         f"fewer_than_{FISCAL_YEARS}_known_years")
    return Condition("F1.3", "positive_net_income_years", True, positive, text)


def _roic(median: float | None, years: int) -> Condition:
    text = f"median roic_total >= {MIN_MEDIAN_ROIC:.2f}, at least {MIN_ROIC_YEARS} known years"
    if median is None or years < MIN_ROIC_YEARS:
        return Condition("F1.4", "roic_total_median", None, median, text,
                         f"fewer_than_{MIN_ROIC_YEARS}_known_years")
    return Condition("F1.4", "roic_total_median", median >= MIN_MEDIAN_ROIC, median, text)


def _owner_earnings(oe0: float | None, reason: str | None) -> Condition:
    if oe0 is None:
        return Condition("F1.5", "owner_earnings", None, None, "oe0 > 0", reason or "missing_input")
    return Condition("F1.5", "owner_earnings", oe0 > 0, oe0, "oe0 > 0")


_FLAG_TEXT = {
    "debt_payback": f"flag clear: debt <= {rf.DEBT_PAYBACK_MAX_YEARS:g} years of mean FCF",
    "net_dilution": f"flag clear: diluted shares CAGR <= {rf.DILUTION_CAGR_MAX:g}",
    "ebit_discontinuity": "flag clear: no fiscal year with a missing or broken EBIT",
}


def _flag(ident: str, name: str, flags: Mapping[str, rf.Flag]) -> Condition:
    f = flags.get(name)
    if f is None or f.status == "unknown":
        return Condition(ident, name, None, None, _FLAG_TEXT[name], (f.detail if f else "") or "flag_unknown")
    return Condition(ident, name, f.status == "clear", f.value, _FLAG_TEXT[name], f.detail if f.value is None else None)


def conditions(*, sic: str | None, financial: bool, market_cap: float | None, market_cap_reason: str | None,
               net_incomes: Sequence[float | None], roic_median: float | None, roic_years: int,
               oe0: float | None, oe0_reason: str | None,
               flags: Mapping[str, rf.Flag]) -> tuple[Condition, ...]:
    """F1.1 a F1.8, dans l'ordre."""
    out = (_sector(sic), _market_cap(market_cap, market_cap_reason), _earnings(net_incomes),
           _roic(roic_median, roic_years), _owner_earnings(oe0, oe0_reason),
           _flag("F1.6", "debt_payback", flags), _flag("F1.7", "net_dilution", flags),
           _flag("F1.8", "ebit_discontinuity", flags))
    if not financial:
        return out
    return tuple(Condition(c.id, c.name, None, None, c.threshold, OUT_OF_MODEL)
                 if c.id in ("F1.4", "F1.5", "F1.6", "F1.8") else c for c in out)
