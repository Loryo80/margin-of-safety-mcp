"""0.1.38 R1 (C1-C3): the printed revenue total of the income statement applied to annual rows.

Synthetic facts only (contract revenue 100, printed total 120, cost of revenue 70); the two filing readers are replaced."""
from __future__ import annotations

import asyncio
import dataclasses
import inspect
from datetime import date

import pytest
from test_revenue_proof import EBIT, END25, OPEX, RFC, _facts

from value_machine import pipeline
from value_machine.providers.sec_edgar import calculation, instance
from value_machine.providers.sec_edgar.calculation import Arc, Role
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode
from value_machine.providers.sec_edgar.instance import InstanceFact
from value_machine.quant import financials_10y as f10
from value_machine.quant import revenue as rv

START25 = date(2025, 1, 1)
CIK = 1


def _role(total="us-gaap:Revenues"):
    arcs = (Arc("us-gaap:OperatingIncomeLoss", total, 1.0, False),
            Arc(total, f"us-gaap:{RFC}", 1.0, False))
    return [Role("http://x/role/ConsolidatedStatementsOfIncome", arcs)]


def _instance(total=120.0, name="Revenues", taxonomy="us-gaap"):
    return [InstanceFact(name, taxonomy, total, "USD", START25, END25),
            InstanceFact(RFC, "us-gaap", 100.0, "USD", START25, END25)]


def _serve(monkeypatch, roles, facts):
    """Replace both readers; a value that is an exception is raised. Returns the accessions read."""
    calls: list[tuple[str, str]] = []

    def reader(kind, value):
        async def read(cik, accession):
            calls.append((kind, accession))
            if isinstance(value, Exception):
                raise value
            return value
        return read

    monkeypatch.setattr(calculation, "fetch_calculation", reader("calculation", roles))
    monkeypatch.setattr(instance, "fetch_instance", reader("instance", facts))
    return calls


def _forbid(monkeypatch):
    return _serve(monkeypatch, AssertionError("calculation read"), AssertionError("instance read"))


def _row(**tags):
    cf = _facts(**{RFC: 100, **tags})
    row = f10.build_financials(cf, years=1)[-1]
    return cf, row


def _run(cf, row):
    asyncio.run(pipeline.revenue_from_statement(cf, CIK, row))


def test_contract_chain_year_gets_statement_total(monkeypatch):
    cf, row = _row()
    assert (row.revenue_method, row.sources["revenue"].tag) == (rv.CHAIN, RFC)
    row.revenue_doubtful = True
    old = row.sources["revenue"]
    calls = _serve(monkeypatch, _role(), _instance())
    _run(cf, row)
    assert row["revenue"] == 120.0
    assert row.revenue_method == rv.STATEMENT_TOTAL == "statement_total"
    assert row.revenue_doubtful is False
    assert row.sources["revenue"] == dataclasses.replace(old, tag="Revenues", value=120.0)
    assert sorted(calls) == [("calculation", old.accession), ("instance", old.accession)]


def test_extension_total_keeps_its_qualified_name(monkeypatch):
    """C3: a us-gaap total shows its local name; an extension total shows "prefix:Name", even when its local name
    equals a us-gaap element (no collision with the us-gaap lookup of the quarterly figures)."""
    for local in ("TotalRevenues", "Revenues"):
        cf, row = _row()
        _serve(monkeypatch, _role(f"abc:{local}"), _instance(name=local, taxonomy="http://abc.com/2025"))
        _run(cf, row)
        assert (row["revenue"], row.sources["revenue"].tag) == (120.0, f"abc:{local}")


def test_no_calculation_file_skips_the_instance_read(monkeypatch):
    cf, row = _row()
    calls = _serve(monkeypatch, None, _instance())
    _run(cf, row)
    assert [kind for kind, _ in calls] == ["calculation"] and row.revenue_method == rv.CHAIN


def test_gross_profit_rebuilt_when_revenue_minus_cost(monkeypatch):
    cf, row = _row(CostOfRevenue=70)
    assert (row.gross_profit_method, row["gross_profit"]) == ("revenue_minus_cost", 30)
    _serve(monkeypatch, _role(), _instance())
    _run(cf, row)
    assert row["gross_profit"] == 50.0
    assert row.gross_profit_method == "revenue_minus_cost" and row.sources["gross_profit"].tag == "CostOfRevenue"


def test_tagged_gross_profit_untouched(monkeypatch):
    cf, row = _row(GrossProfit=33, CostOfRevenue=70)
    assert row.gross_profit_method == "tagged"
    _serve(monkeypatch, _role(), _instance())
    _run(cf, row)
    assert row["gross_profit"] == 33


def test_plain_revenues_year_untouched(monkeypatch):
    cf = _facts(Revenues=120)
    row = f10.build_financials(cf, years=1)[-1]
    assert (row.revenue_method, row.sources["revenue"].tag) == (rv.CHAIN, "Revenues")
    calls = _forbid(monkeypatch)
    _run(cf, row)
    assert calls == [] and row["revenue"] == 120 and row.revenue_method == rv.CHAIN


def test_proven_total_year_untouched(monkeypatch):
    cf = _facts(**{RFC: 100, "Revenues": 120, OPEX: 105, EBIT: 15})
    row = f10.build_financials(cf, years=1)[-1]
    assert row.revenue_method == rv.PROVEN_TOTAL
    before = (row["revenue"], row.sources["revenue"])
    calls = _forbid(monkeypatch)
    _run(cf, row)
    assert calls == [] and (row["revenue"], row.sources["revenue"]) == before and row.revenue_method == rv.PROVEN_TOTAL


def test_rules_off_untouched(monkeypatch):
    cf = _facts(**{RFC: 100})
    row = f10.build_financials(cf, years=1, proven_tags=False)[-1]
    assert row.revenue_method is None
    calls = _forbid(monkeypatch)
    _run(cf, row)
    assert calls == [] and row["revenue"] == 100 and row.revenue_method is None


def test_no_original_untouched(monkeypatch):
    cf, row = _row()
    row.original = None
    calls = _forbid(monkeypatch)
    _run(cf, row)
    assert calls == [] and row["revenue"] == 100


def _snapshot(row):
    return (row["revenue"], row.revenue_method, row.revenue_doubtful, row.sources["revenue"])


def _unchanged(row, before):
    assert _snapshot(row) == before


def test_missing_files_keep_chain(monkeypatch):
    for roles, facts in ((None, _instance()), (_role(), None), (None, None)):
        cf, row = _row()
        row.revenue_doubtful = True
        before = _snapshot(row)
        _serve(monkeypatch, roles, facts)
        _run(cf, row)
        _unchanged(row, before)


def test_no_statement_total_keeps_chain(monkeypatch):
    cf, row = _row(CostOfRevenue=70)
    row.revenue_doubtful = True
    before = _snapshot(row)
    _serve(monkeypatch, _role(), [])                     # no fact for the total
    _run(cf, row)
    _unchanged(row, before)
    assert row["gross_profit"] == 30


def test_parse_failed_keeps_chain(monkeypatch):
    for broken in ("calculation", "instance"):
        cf, row = _row()
        before = _snapshot(row)
        error = EdgarError(ErrorCode.PARSE_FAILED, "unreadable")
        _serve(monkeypatch, error if broken == "calculation" else _role(),
               error if broken == "instance" else _instance())
        _run(cf, row)
        _unchanged(row, before)


def test_other_edgar_error_propagates(monkeypatch):
    for broken in ("calculation", "instance"):
        cf, row = _row()
        error = EdgarError(ErrorCode.UPSTREAM_ERROR, "down")
        _serve(monkeypatch, error if broken == "calculation" else _role(),
               error if broken == "instance" else _instance())
        with pytest.raises(EdgarError) as info:
            _run(cf, row)
        assert info.value.code == ErrorCode.UPSTREAM_ERROR


def test_same_value_only_changes_method(monkeypatch):
    """C1: a total within 0.5 % of the kept fact leaves value and source as they are; only the method changes."""
    for total in (100.0, 100.4):
        cf, row = _row(CostOfRevenue=70)
        row.revenue_doubtful = True
        source = row.sources["revenue"]
        _serve(monkeypatch, _role(), _instance(total))
        _run(cf, row)
        assert (row["revenue"], row.sources["revenue"], row["gross_profit"]) == (100, source, 30)
        assert row.revenue_method == rv.STATEMENT_TOTAL and row.revenue_doubtful is False


def test_correct_runs_statement_step_first(monkeypatch):
    """The step is wired into the report's corrections (proven tags on)."""
    src = inspect.getsource(pipeline._company_report)
    body = src[src.index("async def correct"):]
    first = body.index("if proven_tags:")
    assert body.index("revenue_from_statement", first) < body.index("securities_on_balance_sheet", first)


# ------------------------------------------------------------------ S53.5 P3 (part served as total) and P4 (settlement)

LEASE = "us-gaap:LeaseIncome"


def _p3_role():
    arcs = (Arc("us-gaap:OperatingIncomeLoss", "us-gaap:Revenues", 1.0, False),
            Arc("us-gaap:Revenues", f"us-gaap:{RFC}", 1.0, False), Arc("us-gaap:Revenues", LEASE, 1.0, False))
    return [Role("http://x/role/ConsolidatedStatementsOfIncome", arcs)]


def _p3_instance():
    """Revenues filed twice (R1 sees conflicting facts); the lines add up to the first (120)."""
    return [InstanceFact("Revenues", "us-gaap", 120.0, "USD", START25, END25),
            InstanceFact("Revenues", "us-gaap", 125.0, "USD", START25, END25),
            InstanceFact(RFC, "us-gaap", 100.0, "USD", START25, END25),
            InstanceFact("LeaseIncome", "us-gaap", 20.0, "USD", START25, END25)]


def test_p3_part_served_as_total(monkeypatch):
    cf, row = _row(CostOfRevenue=70)
    assert rs_statement_fails(_p3_role(), _p3_instance())
    row.revenue_doubtful = True
    old = row.sources["revenue"]
    _serve(monkeypatch, _p3_role(), _p3_instance())
    _run(cf, row)
    assert row["revenue"] == 120.0
    assert row.revenue_method == rv.STATEMENT_TOTAL
    assert row.revenue_doubtful is False
    assert row.sources["revenue"] == dataclasses.replace(old, tag="Revenues", value=120.0)
    assert row["gross_profit"] == 50.0 and row.gross_profit_method == "revenue_minus_cost"


def rs_statement_fails(roles, facts):
    from value_machine.quant import revenue_statement as rs
    return rs.statement_total(roles, facts, END25).value is None


def test_p3_no_proof_keeps_chain(monkeypatch):
    cf, row = _row(CostOfRevenue=70)
    row.revenue_doubtful = True
    before = _snapshot(row)
    facts = _p3_instance()[:2] + _p3_instance()[2:3]            # no lease fact: the sum cannot be told
    _serve(monkeypatch, _p3_role(), facts)
    _run(cf, row)
    _unchanged(row, before)
    assert row["gross_profit"] == 30


def test_p3_parse_failed_keeps_chain(monkeypatch):
    for broken in ("calculation", "instance"):
        cf, row = _row(CostOfRevenue=70)
        before = _snapshot(row)
        error = EdgarError(ErrorCode.PARSE_FAILED, "unreadable")
        _serve(monkeypatch, error if broken == "calculation" else _p3_role(),
               error if broken == "instance" else _p3_instance())
        _run(cf, row)
        _unchanged(row, before)
        assert row["gross_profit"] == 30


def test_p4_settlement_keeps_the_kept_fact(monkeypatch):
    cf, row = _row(CostOfRevenue=70)
    row.revenue_doubtful = True
    before = _snapshot(row)
    arcs = (Arc("us-gaap:OperatingIncomeLoss", "us-gaap:Revenues", 1.0, False),
            Arc("us-gaap:Revenues", f"us-gaap:{RFC}", 1.0, False),
            Arc("us-gaap:Revenues", "abc:PatentLitigationSettlement", 1.0, False))
    facts = [*_instance(), InstanceFact("PatentLitigationSettlement", "http://abc.com/2025", 20.0, "USD", START25, END25)]
    _serve(monkeypatch, [Role("http://x/role/ConsolidatedStatementsOfIncome", arcs)], facts)
    _run(cf, row)
    assert row["revenue"] == 100 and row.revenue_method == rv.CHAIN and row.revenue_doubtful is False
    assert row.sources["revenue"] == before[3]
    assert row["gross_profit"] == 30


def test_p4_needs_the_exact_difference(monkeypatch):
    cf, row = _row()
    arcs = (Arc("us-gaap:OperatingIncomeLoss", "us-gaap:Revenues", 1.0, False),
            Arc("us-gaap:Revenues", f"us-gaap:{RFC}", 1.0, False),
            Arc("us-gaap:Revenues", "abc:PatentLitigationSettlement", 1.0, False))
    facts = [*_instance(), InstanceFact("PatentLitigationSettlement", "http://abc.com/2025", 15.0, "USD", START25, END25)]
    _serve(monkeypatch, [Role("http://x/role/ConsolidatedStatementsOfIncome", arcs)], facts)
    _run(cf, row)
    assert row["revenue"] == 120.0 and row.revenue_method == rv.STATEMENT_TOTAL      # R1 as before


# ------------------------------------------------------------------ S53.5bis

def _bis_role(*children):
    arcs = (Arc("us-gaap:OperatingIncomeLoss", "us-gaap:Revenues", 1.0, False),
            Arc("us-gaap:Revenues", f"us-gaap:{RFC}", 1.0, False), *(Arc("us-gaap:Revenues", c, 1.0, False) for c in children))
    return [Role("http://x/role/ConsolidatedStatementsOfIncome", arcs)]


def _ext(name, value):
    return InstanceFact(name, "http://x.com/2025", value, "USD", START25, END25)


def test_payment_settlement_business_is_not_removed(monkeypatch):
    cf, row = _row()
    _serve(monkeypatch, _bis_role("x:SettlementServicesIncome"), [*_instance(), _ext("SettlementServicesIncome", 20.0)])
    _run(cf, row)
    assert row["revenue"] == 120.0 and row.revenue_method == rv.STATEMENT_TOTAL


def test_p4_also_applies_to_a_p3_total(monkeypatch):
    cf, row = _row(CostOfRevenue=70)
    row.revenue_doubtful = True
    before = _snapshot(row)
    facts = [InstanceFact("Revenues", "us-gaap", 120.0, "USD", START25, END25),
             InstanceFact("Revenues", "us-gaap", 125.0, "USD", START25, END25),
             InstanceFact(RFC, "us-gaap", 100.0, "USD", START25, END25), _ext("PatentLitigationSettlement", 20.0)]
    _serve(monkeypatch, _bis_role("x:PatentLitigationSettlement"), facts)
    _run(cf, row)
    assert row["revenue"] == 100 and row.revenue_method == rv.CHAIN and row.revenue_doubtful is False
    assert row.sources["revenue"] == before[3] and row["gross_profit"] == 30
