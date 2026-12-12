"""REGISTER S35 (0.1.26) : ecart 10-Q / 10-K, marge des 12 mois, SBC des 12 mois dans vm_financials."""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from value_machine.mcp import tools_numbers as tn
from value_machine.quant import quarterly as q

Q_END = date(2026, 9, 30)


def latest():
    return SimpleNamespace(accession="q-acc", period_end=Q_END, filed=date(2026, 10, 30))


def block_10q(equity_10k, operations=100.0, cash=10.0, debt=30.0):
    d = {"value": debt, "change_reason": None, "assumed_zero": []}
    return tn.epv_10q_payload(operations, (cash, "tagged", None), d, 50.0, latest(), None, debt_10k=20.0,
                              equity_10k=equity_10k)


# ------------------------------------------------------------------ S35.1 et S35.2

def test_equity_change_vs_10k():
    out = block_10q(equity_10k=100.0)                  # equity 10-Q = 100 + 10 - 30 = 80
    assert out["equity"] == 80.0
    assert out["equity_change_vs_10k"] == -20.0 and out["equity_change_vs_10k_pct"] == pytest.approx(-0.2)


def test_equity_change_uses_the_absolute_base():
    out = block_10q(equity_10k=-40.0)
    assert out["equity_change_vs_10k"] == 120.0 and out["equity_change_vs_10k_pct"] == pytest.approx(3.0)


@pytest.mark.parametrize("equity_10k, pct", [(None, None), (0.0, None)])
def test_equity_change_null_without_a_base(equity_10k, pct):
    out = block_10q(equity_10k=equity_10k)
    assert out["equity_change_vs_10k_pct"] is pct
    assert out["equity_change_vs_10k"] == (None if equity_10k is None else 80.0)


def test_equity_change_null_when_the_10q_equity_is_null():
    out = block_10q(equity_10k=100.0, cash=None)
    assert out["equity"] is None and out["equity_change_vs_10k"] is None and out["equity_change_vs_10k_pct"] is None
    assert out["reason"] == "cash_unavailable"


def test_financial_block_carries_the_new_fields():
    out = tn.epv_10q_payload(None, (None, None, None), None, None, latest(), "financial_sector_out_of_model",
                             equity_10k=None)
    assert out["equity_change_vs_10k"] is None and out["equity_change_vs_10k_pct"] is None


@pytest.mark.parametrize("pct, expected", [
    (0.10, ["epv_10q_gap"]), (-0.10, ["epv_10q_gap"]), (-0.343, ["epv_10q_gap"]),
    (0.0999, []), (-0.0999, []), (None, []),
])
def test_gap_warning_threshold(pct, expected):
    assert tn.epv_10q_gap_warnings({"equity_change_vs_10k_pct": pct}) == expected


def test_gap_warning_without_block():
    assert tn.epv_10q_gap_warnings(None) == []


# ------------------------------------------------------------------ S35.3

def qv(value, reason=None, method="sum_of_4_quarters"):
    return q.QValue(value, reason, method if value is not None else None, ())


def qblock(revenue, operating_income, end=Q_END, sbc=None, quarters=()):
    values = {f: qv(None, q.NOT_REPORTED) for f in q.FLOW_FIELDS}
    values.update(revenue=revenue, operating_income=operating_income, sbc=sbc or qv(None, q.NOT_REPORTED))
    values.setdefault(q.FCF_FIELD, qv(None, q.MISSING_INPUT))
    values.setdefault(q.SHARES_FIELD, qv(None, q.NOT_REPORTED))
    return q.QuarterlyBlock(tuple(quarters), q.Ttm(date(2025, 10, 1), end, values), None, ())


def test_operating_margin_ttm():
    out = tn.margin_ttm_payload(qblock(qv(200.0), qv(30.0)), None)
    assert out == {"operating_margin_ttm": pytest.approx(0.15), "operating_margin_ttm_period_end": "2026-09-30",
                   "operating_margin_ttm_reason": None}


@pytest.mark.parametrize("revenue, oi, reason", [
    (qv(None, q.INCOMPLETE), qv(30.0), q.INCOMPLETE),
    (qv(200.0), qv(None, q.MIXED_TAGS), q.MIXED_TAGS),
    (qv(0.0), qv(30.0), "non_positive_revenue"),
    (qv(-5.0), qv(30.0), "non_positive_revenue"),
])
def test_operating_margin_ttm_reasons(revenue, oi, reason):
    out = tn.margin_ttm_payload(qblock(revenue, oi), None)
    assert out["operating_margin_ttm"] is None and out["operating_margin_ttm_reason"] == reason
    assert out["operating_margin_ttm_period_end"] == "2026-09-30"


def test_operating_margin_ttm_without_block_and_for_financials():
    out = tn.margin_ttm_payload(None, None)
    assert out["operating_margin_ttm"] is None and out["operating_margin_ttm_reason"] == tn.QUARTERLY_NOT_COMPUTED
    assert out["operating_margin_ttm_period_end"] is None
    empty = q.QuarterlyBlock((), None, "foreign_annual_filer", ())
    assert tn.margin_ttm_payload(empty, None)["operating_margin_ttm_reason"] == "foreign_annual_filer"
    fin = tn.margin_ttm_payload(qblock(qv(200.0), qv(30.0)), "financial_sector_out_of_model")
    assert fin["operating_margin_ttm"] is None and fin["operating_margin_ttm_reason"] == "financial_sector_out_of_model"


# ------------------------------------------------------------------ S35.4

def quarter(i, sbc):
    values = {f: qv(None, q.NOT_REPORTED) for f in (*q.FLOW_FIELDS, q.FCF_FIELD, q.SHARES_FIELD)}
    values["sbc"] = q.QValue(sbc, None if sbc is not None else q.NOT_REPORTED, "reported_3m", (f"a{i}",),
                             tag=f"Tag{i % 2}")
    return q.Quarter(date(2026, 1, 1), i, date(2026, 1, 1), date(2026, 3, 31), values)


def test_financials_ttm_sbc_takes_the_labelled_sum_of_mixed_tags():
    qs = [quarter(i, v) for i, v in enumerate((5.0, 6.0, 7.0, 8.0), 1)]
    out = tn.quarterly_payload(qblock(qv(1.0), qv(1.0), sbc=qv(None, q.MIXED_TAGS), quarters=qs))
    assert out["ttm"]["sbc"] == 26.0 and out["ttm"]["sbc_method"] == tn.SBC_MIXED_SUM
    assert out["ttm"]["sbc_reason"] is None


def test_financials_ttm_sbc_stays_null_when_a_quarter_is_missing_or_for_other_reasons():
    qs = [quarter(i, v) for i, v in enumerate((5.0, None, 7.0, 8.0), 1)]
    out = tn.quarterly_payload(qblock(qv(1.0), qv(1.0), sbc=qv(None, q.MIXED_TAGS), quarters=qs))
    assert out["ttm"]["sbc"] is None and out["ttm"]["sbc_reason"] == q.MIXED_TAGS
    full = [quarter(i, v) for i, v in enumerate((5.0, 6.0, 7.0, 8.0), 1)]
    other = tn.quarterly_payload(qblock(qv(1.0), qv(1.0), sbc=qv(None, q.INCOMPLETE), quarters=full))
    assert other["ttm"]["sbc"] is None and other["ttm"]["sbc_reason"] == q.INCOMPLETE


def test_financials_ttm_sbc_unchanged_when_known():
    out = tn.quarterly_payload(qblock(qv(1.0), qv(1.0), sbc=qv(9.0)))
    assert out["ttm"]["sbc"] == 9.0 and out["ttm"]["sbc_method"] == "sum_of_4_quarters"
