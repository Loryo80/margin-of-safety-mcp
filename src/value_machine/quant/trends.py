"""Tendances par moities (premiere moitie contre derniere) et TCAM du CA (module pur).

Descriptif seulement : aucun seuil, aucun drapeau (REGISTER "Serveur MCP 0.1.7", points 4 et 5).
"""
from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from value_machine.quant import buffett_metrics as bm
from value_machine.quant import financials_10y as f10

INSUFFICIENT_YEARS = "insufficient_years"
NON_POSITIVE_BASE = "non_positive_base"
MIN_KNOWN = 4   # 2 valeurs par moitie au minimum


@dataclass(frozen=True)
class Trend:
    n_years: int
    n_known: int
    first_half_median: float | None
    last_half_median: float | None
    change: float | None
    declines: int | None
    pairs_compared: int | None
    reason: str | None


def trend(values: Sequence[float | None]) -> Trend:
    n_years = len(values)
    known = [v for v in values if v is not None]
    n = len(known)
    if n < MIN_KNOWN:
        return Trend(n_years, n, None, None, None, None, None, INSUFFICIENT_YEARS)
    half = n // 2   # plancher : la valeur du milieu (n impair) n'entre dans aucune moitie
    first = statistics.median(known[:half])
    last = statistics.median(known[-half:])
    # paires d'exercices consecutifs dont les deux valeurs sont connues (un trou coupe)
    pairs = [(a, b) for a, b in zip(values, values[1:]) if a is not None and b is not None]
    declines = sum(1 for a, b in pairs if b < a)
    return Trend(n_years, n, first, last, last - first, declines, len(pairs), None)


@dataclass(frozen=True)
class Cagr:
    value: float | None
    reason: str | None
    period_from: date | None
    period_to: date | None


def revenue_cagr(rows: Sequence[f10.FinancialYear]) -> Cagr:
    known = sorted((r for r in rows if r["revenue"] is not None), key=lambda r: r.fiscal_year_end)
    if len(known) < 2:
        return Cagr(None, INSUFFICIENT_YEARS, None, None)
    first, last = known[0], known[-1]
    start, end = first.fiscal_year_end, last.fiscal_year_end
    years = bm.fiscal_years_between(start, end)
    if years <= 0:
        return Cagr(None, INSUFFICIENT_YEARS, start, end)
    if first["revenue"] <= 0 or last["revenue"] < 0:
        return Cagr(None, NON_POSITIVE_BASE, start, end)
    return Cagr((last["revenue"] / first["revenue"]) ** (1 / years) - 1, None, start, end)


def operating_margin(r: f10.FinancialYear) -> float | None:
    ebit, revenue = r["ebit"], r["revenue"]
    if ebit is None or revenue is None or revenue <= 0:
        return None
    return ebit / revenue


@dataclass(frozen=True)
class Trends:
    revenue: Trend
    operating_margin: Trend
    roic_total: Trend
    roic_ex_cash: Trend
    revenue_cagr: Cagr


def trends(rows: Sequence[f10.FinancialYear], buffett: bm.BuffettReport) -> Trends:
    ordered = sorted(rows, key=lambda r: r.fiscal_year_end)

    def roic(attr: str) -> list[float | None]:
        out: list[float | None] = []
        for r in ordered:
            m = buffett.by_year.get(r.fiscal_year_end)
            out.append(None if m is None else getattr(m, attr).value)
        return out

    return Trends(
        revenue=trend([r["revenue"] for r in ordered]),
        operating_margin=trend([operating_margin(r) for r in ordered]),
        roic_total=trend(roic("roic_total")),
        roic_ex_cash=trend(roic("roic_ex_cash")),
        revenue_cagr=revenue_cagr(ordered),
    )
