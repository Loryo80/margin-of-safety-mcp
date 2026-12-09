"""valuation : parametres geles (REGISTER 2026-12-07), formules verifiees a la main."""
from __future__ import annotations

import re
from datetime import date
from itertools import pairwise
from pathlib import Path

import pytest

from value_machine.quant import financials_10y as f10
from value_machine.quant import valuation as v

ROOT = Path(__file__).resolve().parents[1]
KEYS = ("revenue", "ebit", "tax_rate_normalized", "excess_cash", "debt", "ocf", "capex", "sbc")


def row(year, **kw):
    base = dict.fromkeys(KEYS)
    base.update(kw)
    return f10.FinancialYear(date(year, 12, 31), base)


def test_parameters_match_the_register():
    assert (v.RF_FLOOR, v.EPV_PREMIUM, v.HURDLE, v.HORIZON_YEARS) == (0.04, 0.05, 0.10, 10)
    assert (v.TERMINAL_GROWTH, v.BRACKET, v.TOLERANCE, v.MAX_ITERATIONS, v.MIN_MARGIN_YEARS) == (
        0.02, (-0.50, 1.00), 1e-6, 200, 5)
    path = ROOT / "docs" / "REGISTER.md"
    if not path.is_file():
        pytest.skip("register not published (public MCP repository): constants checked above")
    reg = path.read_text(encoding="utf-8")
    for needle in ("max(DGS10, 0.04)", "rf + 0.05", "0.10 / an", "g_T = 0.02", "[-0.50 ; +1.00]",
                   "tolerance 1e-6", "200 iterations", ">= 5 exercices"):
        assert needle in reg, needle
    assert re.search(r"Divulgation \(gel Phase 2", reg)


@pytest.mark.parametrize("dgs10,expected", [(4.25, 0.0425), (3.0, 0.04), (4.0, 0.04), (0.5, 0.04)])
def test_risk_free_is_floored_and_converted_from_percent(dgs10, expected):
    assert v.risk_free(dgs10).value == pytest.approx(expected)


def test_risk_free_missing():
    assert v.risk_free(None) == v.Value(None, "missing_dgs10")


# ------------------------------------------------------------------ EPV

def window(margins, revenue_last=1000, taxes=None, **last):
    taxes = taxes or [0.2] * len(margins)
    rows = [row(2015 + i, revenue=100, ebit=m * 100, tax_rate_normalized=t) for i, (m, t) in enumerate(zip(margins, taxes))]
    rows[-1].values.update(revenue=revenue_last, ebit=margins[-1] * revenue_last, **last)
    return rows


def test_nopat_normalized_uses_median_margin_latest_revenue_median_tax():
    rows = window([0.10, 0.20, 0.30, 0.40, 0.90], taxes=[0.1, 0.2, 0.3, 0.35, 0.35])
    assert v.nopat_normalized(rows).value == pytest.approx(0.30 * 1000 * (1 - 0.30))


def test_nopat_normalized_needs_five_margin_years():
    assert v.nopat_normalized(window([0.1] * 4)).reason == "too_few_margin_years"
    rows = window([0.1] * 5)
    rows[0].values["ebit"] = None
    assert v.nopat_normalized(rows).reason == "too_few_margin_years"
    assert v.nopat_normalized([]).reason == "no_rows"


def test_nopat_normalized_ignores_non_positive_revenue_years_and_needs_a_tax_rate():
    rows = window([0.1] * 6)
    rows[0].values["revenue"] = 0
    assert v.nopat_normalized(rows).value == pytest.approx(0.1 * 1000 * 0.8)
    rows[0].values.update(revenue=-100, ebit=-90)               # marge +0.9 fictive : exclue
    rows[1].values.update(revenue=-100, ebit=-90)
    rows[2].values.update(revenue=-100, ebit=-90)
    assert v.nopat_normalized(rows).reason == "too_few_margin_years"
    rows = window([0.1] * 5, taxes=[None] * 5)
    assert v.nopat_normalized(rows).reason == "missing_input"


def test_epv_operations_and_equity():
    rows = window([0.2] * 5, excess_cash=300, debt=100)
    e = v.epv(rows, rf=0.04)
    assert e.operations == pytest.approx(0.2 * 1000 * 0.8 / 0.09)
    assert e.equity == pytest.approx(e.operations + 300 - 100)


def test_epv_equity_needs_the_last_balance_sheet():
    e = v.epv(window([0.2] * 5, excess_cash=300), rf=0.05)
    assert e.operations == pytest.approx(160 / 0.10) and (e.equity, e.reason) == (None, "missing_balance_sheet")
    assert v.epv(window([0.2] * 3), rf=0.05).reason == "too_few_margin_years"


# ------------------------------------------------------------------ Owner Earnings

def test_owner_earnings_base_is_the_last_year():
    rows = [row(2020 + i, revenue=100, ocf=50 + i, capex=10, sbc=5) for i in range(3)]
    assert v.owner_earnings_base(rows).value == pytest.approx(52 - 10 - 5)
    assert v.owner_earnings_base([]).reason == "no_rows"
    assert v.owner_earnings_base([row(2020)]).reason == "missing_input"


def test_owner_earnings_yield():
    y = v.owner_earnings_yield(50, 1000, 0.04)
    assert (y.value, y.spread_vs_rf) == (pytest.approx(0.05), pytest.approx(0.01))
    assert v.owner_earnings_yield(50, 1000, None).spread_vs_rf is None
    assert v.owner_earnings_yield(None, 1000, 0.04).reason == "missing_input"
    assert v.owner_earnings_yield(50, 0, 0.04).reason == "non_positive_market_cap"


# ------------------------------------------------------------------ Reverse DCF

def test_present_value_matches_a_hand_computation():
    # g = 0 : 10 annuites de 100 a 10 % + VT = 100 x 1.02 / 0.08 actualisee
    annuity = sum(100 / 1.1 ** t for t in range(1, 11))
    terminal = 100 * 1.02 / 0.08 / 1.1 ** 10
    assert v.present_value(100, 0.0) == pytest.approx(annuity + terminal)
    # g = h : chaque annee vaut exactement OE_0
    assert v.present_value(100, 0.10) == pytest.approx(1000 + 100 * 1.1 ** 10 * 1.02 / 0.08 / 1.1 ** 10)


@pytest.mark.parametrize("g", [-0.3, -0.05, 0.0, 0.07, 0.25, 0.8])
def test_reverse_dcf_recovers_the_growth_that_built_the_price(g):
    cap = v.present_value(100, g)
    r = v.reverse_dcf(100, cap)
    assert r.reason is None and r.value == pytest.approx(g, abs=1e-5)
    assert r.iterations <= v.MAX_ITERATIONS


def test_reverse_dcf_bracket_and_guards():
    assert v.reverse_dcf(100, v.present_value(100, -0.6)).reason == "below_bracket"
    assert v.reverse_dcf(100, v.present_value(100, 1.2)).reason == "above_bracket"
    assert v.reverse_dcf(100, v.present_value(100, -0.5)).value == pytest.approx(-0.5, abs=1e-5)
    assert v.reverse_dcf(100, v.present_value(100, 1.0)).value == pytest.approx(1.0, abs=1e-5)
    assert v.reverse_dcf(0, 1000).reason == "non_positive_base"
    assert v.reverse_dcf(-5, 1000).reason == "non_positive_base"
    assert v.reverse_dcf(100, 0).reason == "non_positive_market_cap"
    assert v.reverse_dcf(None, 1000).reason == "missing_input"


def test_present_value_is_increasing_in_growth():
    vals = [v.present_value(100, g / 100) for g in range(-50, 101, 5)]
    assert all(b > a for a, b in pairwise(vals))


# --- 0.1.12 : EPV.missing_inputs

def test_epv_missing_inputs_names_the_absent_balance_sheet_tags():
    one = v.epv(window([0.2] * 5, excess_cash=300), rf=0.05)
    assert one.reason == "missing_balance_sheet" and one.missing_inputs == ("debt",)
    other = v.epv(window([0.2] * 5, debt=100), rf=0.05)
    assert other.missing_inputs == ("excess_cash",)
    both = v.epv(window([0.2] * 5), rf=0.05)
    assert both.missing_inputs == ("excess_cash", "debt")


def test_epv_missing_inputs_empty_when_known_or_too_few_margin_years():
    assert v.epv(window([0.2] * 5, excess_cash=300, debt=100), rf=0.05).missing_inputs == ()
    short = v.epv(window([0.2] * 3), rf=0.05)
    assert short.reason == "too_few_margin_years" and short.missing_inputs == ()
