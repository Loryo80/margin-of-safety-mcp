"""D1 (0.1.38): the instance proves a zero only when the balance sheet of that date is printed in the filing.
SYNTHETIC facts only (never data/)."""
from __future__ import annotations

import asyncio
import dataclasses
from datetime import date

import pytest
from test_financials_10y import _cf

from value_machine import pipeline
from value_machine.providers.sec_edgar import instance
from value_machine.quant import financials_10y as f10
from value_machine.quant import normalizer as nz

END = date(2025, 12, 31)
FILED, ACC = "2026-02-10", "k25"
SEG = (("us-gaap:StatementBusinessSegmentsAxis", "gm:FinancialServicesMember"),)


def _inst(name, value=5e9, *, end=END, start=None, unit="USD", taxonomy="us-gaap", dims=()):
    return instance.InstanceFact(name, taxonomy, value, unit, start, end, dims)


def _row(*, proven_tags=True, cash=False):
    tags = {"Revenues": [(100, "2025-12-31", FILED, "2024-12-31", ACC, "10-K")]}
    if cash:
        tags["CashAndCashEquivalentsAtCarryingValue"] = [(1_000, "2025-12-31", FILED, None, ACC, "10-K")]
    cf = _cf(tags)
    return cf, f10.build_financials(cf, years=1, proven_tags=proven_tags)[0]


def _run(monkeypatch, cf, row, facts):
    async def fetch(cik, accession):
        return facts

    async def no_structure(*a, **k):
        raise AssertionError("balance structure must not be read")

    monkeypatch.setattr(instance, "fetch_instance", fetch)
    monkeypatch.setattr(pipeline, "securities_from_balance_structure", no_structure)
    asyncio.run(pipeline.zero_when_absent_in_instance(cf, 1, row))


def test_no_assets_at_date_keeps_debt_unknown(monkeypatch):
    cf, row = _row()
    assert row.revenue_method is not None and row.debt_method == "unavailable"
    _run(monkeypatch, cf, row, [_inst("InventoryNet", 7.0)])
    assert row["debt"] is None and row.debt_method == "unavailable"
    assert row.no_balance_sheet_in_filing is True and not row.borrowings_unclassified
    assert f10.debt_reason(row) == "balance_sheet_not_in_filing" == nz.NO_BALANCE_SHEET
    assert row.zero_from_instance == ()


def test_assets_and_no_borrowing_gives_zero(monkeypatch):
    cf, row = _row()
    _run(monkeypatch, cf, row, [_inst("Assets", 9e9)])
    assert row["debt"] == 0 and row.debt_method == "none_reported_instance"
    assert row.no_balance_sheet_in_filing is False and "borrowings" in row.zero_from_instance


def test_liabilities_and_equity_total_also_proves(monkeypatch):
    cf, row = _row()
    _run(monkeypatch, cf, row, [_inst("LiabilitiesAndStockholdersEquity", 9e9)])
    assert row["debt"] == 0 and row.debt_method == "none_reported_instance"


@pytest.mark.parametrize("fact", [
    _inst("Assets", dims=SEG),                                   # dimensional
    _inst("Assets", end=date(2024, 12, 31)),                     # other date
    _inst("Assets", start=date(2025, 1, 1)),                     # period, not a balance
    _inst("Assets", unit="EUR"),
    _inst("Assets", taxonomy="http://example.com/ext"),          # extension, same name
    _inst("AssetsCurrent"),                                      # not the total
])
def test_other_assets_facts_do_not_prove(monkeypatch, fact):
    assert not nz.balance_sheet_printed([fact], END)
    cf, row = _row()
    _run(monkeypatch, cf, row, [fact])
    assert row["debt"] is None and row.no_balance_sheet_in_filing is True


def test_securities_unknown_with_reason(monkeypatch):
    cf, row = _row(cash=True)
    assert row["excess_cash"] is None and row["cash"] is not None
    _run(monkeypatch, cf, row, [_inst("InventoryNet", 7.0)])      # structure fetcher raises if called
    assert row["excess_cash"] is None
    assert row.excess_cash_reason == "balance_sheet_not_in_filing"
    assert row.securities_method is None and row.zero_from_instance == ()


def test_securities_zero_when_balance_sheet_printed(monkeypatch):
    cf, row = _row(cash=True)
    _run(monkeypatch, cf, row, [_inst("Assets", 9e9)])
    assert row["excess_cash"] == 1_000 and row.securities_method == "none_reported_instance"


def test_rules_off_keeps_0_1_12_zero(monkeypatch):
    cf, row = _row(proven_tags=False)
    assert row.revenue_method is None
    _run(monkeypatch, cf, row, [_inst("InventoryNet", 7.0)])
    assert row["debt"] == 0 and row.debt_method == "none_reported_instance"
    assert row.no_balance_sheet_in_filing is False


def test_borrowing_facts_without_assets_not_marked_unclassified(monkeypatch):
    cf, row = _row()
    _run(monkeypatch, cf, row, [_inst("LongTermDebt", 5e9)])
    assert row["debt"] is None and row.borrowings_unclassified is False
    assert row.no_balance_sheet_in_filing is True
    assert f10.debt_reason(row) == "balance_sheet_not_in_filing"


def test_a_conflict_reason_still_wins(monkeypatch):
    cf, row = _row()
    _run(monkeypatch, cf, row, [])
    row.note_conflicts(["debt"])
    assert f10.debt_reason(row) == "tag_conflict"


def test_securities_only_read_keeps_a_specific_debt_reason(monkeypatch):
    cf, row = _row(cash=True)
    row.debt = dataclasses.replace(row.debt, method="ambiguous_components")
    _run(monkeypatch, cf, row, [_inst("InventoryNet", 7.0)])
    assert row["debt"] is None and row.no_balance_sheet_in_filing is False
    assert f10.debt_reason(row) == "ambiguous_components"
    assert row.excess_cash_reason == "balance_sheet_not_in_filing"


def test_debt_reason_needs_the_unavailable_method():
    _, row = _row()
    row.debt = dataclasses.replace(row.debt, method="ambiguous_components")
    row.no_balance_sheet_in_filing = True
    assert f10.debt_reason(row) == "ambiguous_components"


def test_securities_reason_untouched_when_the_debt_accession_is_not_the_original(monkeypatch):
    cf, row = _row(cash=True)
    row.debt = dataclasses.replace(row.debt, accession="other")
    assert row.original.accession != "other" and row.debt_method == "unavailable"
    before = row.excess_cash_reason
    _run(monkeypatch, cf, row, [_inst("InventoryNet", 7.0)])
    assert f10.debt_reason(row) == "balance_sheet_not_in_filing"
    assert row.excess_cash_reason == before and row["excess_cash"] is None
