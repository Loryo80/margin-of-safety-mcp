"""0.1.38 S53.5 P1 and P2: cash that is only a note amount, securities already contained in the served cash.

Pure readers on real fixtures (DAIO, CASS, HTO, NTIC) and synthetic roles."""
import asyncio
import json
from datetime import date
from pathlib import Path

import pytest
from test_cash_and_notes import (
    ACC,
    FILED,
    TOTAL_CASH,
    _bal,
    _cash_row,
    _inst,
    _with_assets,
)
from test_financials_10y import _cf

from value_machine import pipeline
from value_machine.providers.sec_edgar import (
    balance_presentation,
    calculation,
    instance,
)
from value_machine.providers.sec_edgar.calculation import Arc, Role
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode
from value_machine.providers.sec_edgar.instance import InstanceFact
from value_machine.quant.printed_cash import inside_cash, is_note_amount

FIXTURES = Path(__file__).parent / "fixtures" / "printed_cash"


def load(key):
    doc = json.loads((FIXTURES / f"{key}.json").read_text(encoding="utf-8"))
    roles = [Role(r["uri"], tuple(Arc(*a) for a in r["arcs"])) for r in doc["roles"]]
    presentation = {uri: tuple(names) for uri, names in doc["presentation"].items()}
    facts = [InstanceFact(f["name"], f["taxonomy"], f["value"], f["unit"], None, date.fromisoformat(f["end"]),
                          tuple(tuple(d) for d in f["dims"])) for f in doc["facts"]]
    return roles, presentation, facts, date.fromisoformat(doc["end"])


def note(key, tag, value):
    _, presentation, facts, end = load(key)
    return is_note_amount(presentation, facts, end, tag, value)


def inside(key, securities_tag, cash):
    roles, _, facts, end = load(key)
    return inside_cash(roles, facts, end, securities_tag, cash)


def test_daio_2025_is_a_note_amount():
    assert note("daio_2025", "Cash", 5_200_000.0) is True


@pytest.mark.parametrize("key,tag,value", [
    ("daio_2025", "Cash", 7_901_000.0),                                            # the printed amount
    ("hto_2018", "CashAndCashEquivalentsAtCarryingValue", 420_722_000.0),          # sum of two printed lines
    ("ntic_2017", "CashAndCashEquivalentsAtCarryingValue", 6_360_199.0)])
def test_correct_cash_is_kept(key, tag, value):
    assert note(key, tag, value) is False


def test_cass_securities_are_inside_cash():
    assert inside("cass_2020", "ShortTermInvestments", 670_528_000.0) is True
    assert inside("cass_2025", "ShortTermInvestments", 392_268_000.0) is True


# ------------------------------------------------------------------ P1, synthetic

END = date(2025, 12, 31)
BS = "http://x/role/ConsolidatedBalanceSheets"
BS2 = "http://x/role/ConsolidatedBalanceSheetsRestated"
NOTE_ROLE = "http://x/role/CashDetails"


def inst(name, value, taxonomy="us-gaap", start=None, end=END, unit="USD", dims=()):
    return InstanceFact(name, taxonomy, value, unit, start, end, dims)


PRINTED = {BS: ("us-gaap:Assets", "us-gaap:CashAndCashEquivalentsAtCarryingValue")}
CASH_LINE = [inst("CashAndCashEquivalentsAtCarryingValue", 900.0)]


def p1(presentation, facts, tag="Cash", value=100.0):
    return is_note_amount(presentation, facts, END, tag, value)


def test_p1_baseline_synthetic_is_a_note():
    assert p1(PRINTED, CASH_LINE) is True


def test_p1_two_balance_sheet_roles_is_not_a_note():
    assert p1({**PRINTED, BS2: PRINTED[BS]}, CASH_LINE) is False


def test_p1_cash_itself_printed_is_not_a_note():
    assert p1({BS: (*PRINTED[BS], "us-gaap:Cash")}, CASH_LINE + [inst("Cash", 900.0)]) is False


def test_p1_no_printed_cash_line_with_a_fact_is_not_a_note():
    assert p1(PRINTED, []) is False
    assert p1(PRINTED, [inst("CashAndCashEquivalentsAtCarryingValue", 900.0, dims=(("a:Axis", "a:Member"),))]) is False
    assert p1(PRINTED, [inst("CashAndCashEquivalentsAtCarryingValue", 900.0, end=date(2024, 12, 31))]) is False
    assert p1(PRINTED, [inst("CashAndCashEquivalentsAtCarryingValue", 900.0, unit="EUR")]) is False
    assert p1(PRINTED, [inst("CashAndCashEquivalentsAtCarryingValue", 900.0, start=date(2025, 1, 1))]) is False
    assert p1({BS: ("us-gaap:Assets",)}, CASH_LINE) is False


def test_p1_a_printed_line_within_half_a_percent_is_not_a_note():
    assert p1(PRINTED, [inst("CashAndCashEquivalentsAtCarryingValue", 100.4)]) is False
    assert p1(PRINTED, [inst("CashAndCashEquivalentsAtCarryingValue", 100.6)]) is True


def test_p1_only_the_cash_tag_is_concerned():
    assert p1(PRINTED, CASH_LINE, tag="CashAndCashEquivalentsAtCarryingValue") is False


def test_p1_role_that_is_not_a_balance_sheet_is_not_a_note():
    assert p1({NOTE_ROLE: PRINTED[BS]}, CASH_LINE) is False


def test_p1_extension_line_counts():
    ext = {BS: ("us-gaap:Assets", "abc:CashAndFundsHeld")}
    assert p1(ext, [inst("CashAndFundsHeld", 900.0, taxonomy="http://abc.com/2025")]) is True
    assert p1(ext, [inst("CashAndFundsHeld", 100.0, taxonomy="http://abc.com/2025")]) is False


def test_p1_none_presentation_is_not_a_note():
    assert is_note_amount(None, CASH_LINE, END, "Cash", 100.0) is False


# ------------------------------------------------------------------ P2, synthetic

CALC = "http://x/role/ConsolidatedBalanceSheets"


def arc(parent, child, prohibited=False):
    return Arc(f"us-gaap:{parent}", f"us-gaap:{child}", 1.0, prohibited)


TREE = [arc("Assets", "AssetsCurrent"), arc("AssetsCurrent", "CashCashEquivalentsAndShortTermInvestments"),
        arc("CashCashEquivalentsAndShortTermInvestments", "ShortTermInvestments")]
TOTALS = [inst("CashCashEquivalentsAndShortTermInvestments", 500.0), inst("AssetsCurrent", 900.0),
          inst("Assets", 2000.0)]


def p2(arcs, facts, cash=500.0, uri=CALC):
    return inside_cash([Role(uri, tuple(arcs))], facts, END, "ShortTermInvestments", cash)


def test_p2_baseline_synthetic_is_inside():
    assert p2(TREE, TOTALS) is True


def test_p2_assets_current_equal_to_the_cash_does_not_count():
    arcs = [arc("Assets", "AssetsCurrent"), arc("AssetsCurrent", "ShortTermInvestments")]
    assert p2(arcs, [inst("AssetsCurrent", 500.0), inst("Assets", 500.0)]) is False


def test_p2_parent_value_tolerance_is_half_a_dollar():
    assert p2(TREE, [inst("CashCashEquivalentsAndShortTermInvestments", 500.4)]) is True
    assert p2(TREE, [inst("CashCashEquivalentsAndShortTermInvestments", 499.6)]) is True
    assert p2(TREE, [inst("CashCashEquivalentsAndShortTermInvestments", 500.6)]) is False
    assert p2(TREE, [inst("CashCashEquivalentsAndShortTermInvestments", 499.4)]) is False


def test_p2_parent_with_another_value_is_not_inside():
    assert p2(TREE, [inst("CashCashEquivalentsAndShortTermInvestments", 700.0)]) is False


def test_p2_grandchild_is_inside():
    arcs = [arc("CashTotal", "CashAndShort"), arc("CashAndShort", "ShortTermInvestments")]
    assert p2(arcs, [inst("CashTotal", 500.0), inst("CashAndShort", 300.0)]) is True


def test_p2_prohibited_arc_is_ignored():
    arcs = [arc("Assets", "AssetsCurrent"), arc("CashCashEquivalentsAndShortTermInvestments", "ShortTermInvestments", True)]
    assert p2(arcs, TOTALS) is False


def test_p2_role_that_is_not_a_balance_sheet_is_ignored():
    assert p2(TREE, TOTALS, uri="http://x/role/CashDetails") is False


def test_p2_dimensional_or_duration_parent_fact_does_not_count():
    assert p2(TREE, [inst("CashCashEquivalentsAndShortTermInvestments", 500.0, dims=(("a:Axis", "a:Member"),))]) is False
    assert p2(TREE, [inst("CashCashEquivalentsAndShortTermInvestments", 500.0, start=date(2025, 1, 1))]) is False
    assert p2(TREE, [inst("CashCashEquivalentsAndShortTermInvestments", 500.0, end=date(2024, 12, 31))]) is False


def test_p2_no_calculation_or_instance_is_not_inside():
    assert inside_cash(None, TOTALS, END, "ShortTermInvestments", 500.0) is False
    assert inside_cash([Role(CALC, tuple(TREE))], None, END, "ShortTermInvestments", 500.0) is False


# ------------------------------------------------------------------ wiring (readers replaced)

TOTAL_QN = f"us-gaap:{TOTAL_CASH}"
SUBTOTAL = "CashCashEquivalentsAndShortTermInvestments"
DAIO = {BS: ("us-gaap:Assets", TOTAL_QN)}                      # prints the restricted total only
DAIO_FACTS = [_inst(TOTAL_CASH, 7_901.0)]


def _serve(monkeypatch, presentation=DAIO, roles=(), facts=DAIO_FACTS, calls=None):
    """Replace the three readers; a value that is an exception is raised. ``calls`` collects (reader, accession)."""
    def reader(kind, value, wrap=lambda v: v):
        async def read(cik, accession):
            if calls is not None:
                calls.append((kind, accession))
            if isinstance(value, Exception):
                raise value
            return wrap(value)
        return read

    monkeypatch.setattr(balance_presentation, "fetch_presentation", reader("presentation", presentation))
    monkeypatch.setattr(calculation, "fetch_calculation", reader("calculation", roles))
    monkeypatch.setattr(instance, "fetch_instance", reader("instance", facts, _with_assets))


def _chain(cf, row):
    """The four steps of ``correct`` that concern cash and securities, in order."""
    asyncio.run(pipeline.refuse_note_cash(1, row))
    asyncio.run(pipeline.cash_from_total(cf, 1, row))
    asyncio.run(pipeline.zero_when_absent_in_instance(cf, 1, row))
    asyncio.run(pipeline.refuse_securities_inside_cash(1, row))


def _state(row):
    return (row["cash"], row["short_term_securities"], row["excess_cash"], row.cash_method, row.securities_method,
            row.excess_cash_reason)


def test_daio_shape_cash_becomes_the_restricted_total(monkeypatch):
    cf, row = _cash_row({"Cash": 5_200, TOTAL_CASH: 7_901})
    assert (row["cash"], row.cash_method) == (5_200, "tagged")
    _serve(monkeypatch)
    _chain(cf, row)
    assert _state(row) == (7_901, 0.0, 7_901, "total_minus_restricted", "none_reported_instance", None)
    assert row.sources["cash"].tag == TOTAL_CASH
    assert "short_term_securities" in row.zero_from_instance


def test_daio_shape_with_another_restricted_balance_leaves_cash_unknown(monkeypatch):
    cf, row = _cash_row({"Cash": 5_200, TOTAL_CASH: 7_901})
    _serve(monkeypatch, facts=[*DAIO_FACTS, _inst("RestrictedCashHeldInTrust", 12.0)])
    _chain(cf, row)
    assert _state(row) == (None, None, None, None, None, "not_reported")
    assert "cash" not in row.sources


def test_daio_shape_keeps_the_printed_subtotal_sum(monkeypatch):
    cf, row = _cash_row({"Cash": 5_200, TOTAL_CASH: 7_901, SUBTOTAL: 7_901})
    assert (row["excess_cash"], row.securities_method) == (7_901, "cash_and_short_term")
    _serve(monkeypatch)
    _chain(cf, row)
    assert (row["cash"], row.cash_method) == (7_901, "total_minus_restricted")
    assert (row["excess_cash"], row.securities_method, row.excess_cash_reason) == (7_901, "cash_and_short_term", None)


def test_daio_shape_subtotal_sum_survives_a_refused_cash_that_stays_unknown(monkeypatch):
    cf, row = _cash_row({"Cash": 5_200, TOTAL_CASH: 7_901, SUBTOTAL: 7_901})
    _serve(monkeypatch, facts=[*DAIO_FACTS, _inst("RestrictedCashHeldInTrust", 12.0)])
    _chain(cf, row)
    assert (row["cash"], row.cash_method) == (None, None)
    assert (row["excess_cash"], row.securities_method, row.excess_cash_reason) == (7_901, "cash_and_short_term", None)


def test_refused_cash_drops_the_excess_cash_built_from_it(monkeypatch):
    cf, row = _cash_row({"Cash": 5_200, TOTAL_CASH: 7_901, "ShortTermInvestments": 100})
    assert (row["excess_cash"], row.securities_method) == (5_300, "tagged")
    _serve(monkeypatch)
    asyncio.run(pipeline.refuse_note_cash(1, row))
    assert _state(row) == (None, 100, None, None, "tagged", "not_reported")
    asyncio.run(pipeline.cash_from_total(cf, 1, row))                # B5 then restores cash and the excess
    assert _state(row) == (7_901, 100, 8_001, "total_minus_restricted", "tagged", None)


CASS_TREE = [arc("Assets", "AssetsCurrent"), arc("AssetsCurrent", SUBTOTAL), arc(SUBTOTAL, "CashAndDueFromBanks"),
             arc(SUBTOTAL, "ShortTermInvestments")]


def test_cass_shape_securities_inside_cash_are_dropped_without_fallback(monkeypatch):
    cf, row = _cash_row({"CashAndCashEquivalentsAtCarryingValue": 670, "ShortTermInvestments": 639, SUBTOTAL: 670})
    assert _state(row) == (670, 639, 1_309, "tagged", "tagged", None)
    _serve(monkeypatch, presentation={BS: ()}, roles=[Role(CALC, tuple(CASS_TREE))], facts=[_inst(SUBTOTAL, 670.0)])
    _chain(cf, row)
    assert _state(row) == (670, None, None, "tagged", None, "unclassified_securities")
    assert row["cash_and_short_term"] == 670 and "short_term_securities" not in row.sources


def test_cass_shape_cash_from_the_restricted_total_is_read_before_p2(monkeypatch):
    cf, row = _cash_row({TOTAL_CASH: 670, "ShortTermInvestments": 639, SUBTOTAL: 670})
    assert row["cash"] is None
    _serve(monkeypatch, presentation={BS: ()}, roles=[Role(CALC, tuple(CASS_TREE))],
           facts=[_inst(SUBTOTAL, 670.0), _inst(TOTAL_CASH, 670.0)])
    _chain(cf, row)
    assert _state(row) == (670, None, None, "total_minus_restricted", None, "unclassified_securities")


def test_securities_not_inside_cash_are_kept(monkeypatch):
    cf, row = _cash_row({"CashAndCashEquivalentsAtCarryingValue": 100, "ShortTermInvestments": 639})
    tree = [arc("Assets", "AssetsCurrent"), arc("AssetsCurrent", "CashAndCashEquivalentsAtCarryingValue"),
            arc("AssetsCurrent", "ShortTermInvestments")]
    _serve(monkeypatch, presentation={BS: ()}, roles=[Role(CALC, tuple(tree))],
           facts=[_inst("CashAndCashEquivalentsAtCarryingValue", 100.0), _inst("AssetsCurrent", 739.0)])
    before = _state(row)
    _chain(cf, row)
    assert _state(row) == before == (100, 639, 739, "tagged", "tagged", None)


def test_p2_skips_zero_and_non_tagged_securities(monkeypatch):
    _, row = _cash_row({"CashAndCashEquivalentsAtCarryingValue": 670, "ShortTermInvestments": 0, SUBTOTAL: 670})
    calls = []
    _serve(monkeypatch, roles=[Role(CALC, tuple(CASS_TREE))], facts=[_inst(SUBTOTAL, 670.0)], calls=calls)
    asyncio.run(pipeline.refuse_securities_inside_cash(1, row))
    assert calls == [] and row["short_term_securities"] == 0
    _, row = _cash_row({"CashAndCashEquivalentsAtCarryingValue": 670, "ShortTermInvestments": 639, SUBTOTAL: 670})
    row.securities_method = "balance_structure"
    asyncio.run(pipeline.refuse_securities_inside_cash(1, row))
    assert calls == [] and row["short_term_securities"] == 639


UNREADABLE = [None, *(EdgarError(code, "x") for code in (
    ErrorCode.PARSE_FAILED, ErrorCode.NO_RESULTS, ErrorCode.UPSTREAM_ERROR, ErrorCode.TIMEOUT))]
IDS = ["none", "parse_failed", "no_results", "upstream_error", "timeout"]


def _p1_row():
    return _cash_row({"Cash": 5_200, TOTAL_CASH: 7_901})


def _p2_row():
    return _cash_row({"CashAndCashEquivalentsAtCarryingValue": 670, "ShortTermInvestments": 639, SUBTOTAL: 670})


def _p2_served(**changes):
    return {"roles": [Role(CALC, tuple(CASS_TREE))], "facts": [_inst(SUBTOTAL, 670.0)], **changes}


@pytest.mark.parametrize("missing", UNREADABLE, ids=IDS)
@pytest.mark.parametrize("which", ["presentation", "facts"])
def test_p1_file_not_read_leaves_the_row_unchanged(monkeypatch, missing, which):
    _, row = _p1_row()
    before = _state(row)
    calls = []
    _serve(monkeypatch, calls=calls, **{which: missing})
    asyncio.run(pipeline.refuse_note_cash(1, row, pipeline.S43Reads()))
    assert _state(row) == before and row.sources["cash"].tag == "Cash"
    assert [kind for kind, _ in calls] == (["presentation"] if which == "presentation" else ["presentation", "instance"])


@pytest.mark.parametrize("missing", UNREADABLE, ids=IDS)
@pytest.mark.parametrize("which", ["roles", "facts"])
def test_p2_file_not_read_leaves_the_row_unchanged(monkeypatch, missing, which):
    _, row = _p2_row()
    before = _state(row)
    calls = []
    _serve(monkeypatch, calls=calls, **_p2_served(**{which: missing}))
    asyncio.run(pipeline.refuse_securities_inside_cash(1, row, pipeline.S43Reads()))
    assert _state(row) == before and "short_term_securities" in row.sources
    assert [kind for kind, _ in calls] == (["calculation"] if which == "roles" else ["calculation", "instance"])


def test_without_a_reads_object_an_outage_leaves_the_row_unchanged(monkeypatch):
    _, row = _p1_row()
    before = _state(row)
    _serve(monkeypatch, presentation=EdgarError(ErrorCode.UPSTREAM_ERROR, "down"))
    asyncio.run(pipeline.refuse_note_cash(1, row))
    assert _state(row) == before


def test_after_a_first_outage_no_further_file_is_read(monkeypatch):
    reads = pipeline.S43Reads()
    _, p1 = _p1_row()
    _, p2 = _p2_row()
    calls = []
    _serve(monkeypatch, presentation=EdgarError(ErrorCode.TIMEOUT, "slow"), **_p2_served(), calls=calls)
    asyncio.run(pipeline.refuse_note_cash(1, p1, reads))
    assert reads.failed is True and [kind for kind, _ in calls] == ["presentation"]
    asyncio.run(pipeline.refuse_securities_inside_cash(1, p2, reads))
    asyncio.run(pipeline.refuse_note_cash(1, p1, reads))
    assert [kind for kind, _ in calls] == ["presentation"]               # nothing more was read
    assert p2["short_term_securities"] == 639 and p1["cash"] == 5_200


def test_other_cash_tags_never_read_a_file(monkeypatch):
    _, row = _cash_row({"CashAndCashEquivalentsAtCarryingValue": 5_200})
    calls = []
    _serve(monkeypatch, calls=calls)
    asyncio.run(pipeline.refuse_note_cash(1, row))
    assert calls == [] and row["cash"] == 5_200


def test_printed_cash_is_kept(monkeypatch):
    _, row = _cash_row({"Cash": 7_901, TOTAL_CASH: 7_901})
    _serve(monkeypatch)
    asyncio.run(pipeline.refuse_note_cash(1, row))
    assert (row["cash"], row.cash_method) == (7_901, "tagged") and row.sources["cash"].tag == "Cash"


# ------------------------------------------------------------------ wiring in company_report

@pytest.fixture
def report(googl_offline, monkeypatch):
    def install(tags, **served):
        cf = _cf({"Revenues": [(100, "2025-12-31", FILED, "2024-12-31", ACC, "10-K")], **tags})

        async def company_facts(cik):
            return cf

        monkeypatch.setattr(pipeline, "company_facts", company_facts)
        _serve(monkeypatch, **served)
    return install


def test_company_report_applies_both_refusals(report):
    shown = {BS: (*DAIO[BS], "us-gaap:ShortTermInvestments")}
    report({**_bal(Cash=5_200, ShortTermInvestments=639, **{TOTAL_CASH: 7_901, SUBTOTAL: 7_901})}, presentation=shown,
           roles=[Role(CALC, tuple(CASS_TREE))], facts=[*DAIO_FACTS, _inst(SUBTOTAL, 7_901.0)])
    row = asyncio.run(pipeline.company_report("x", years=1)).rows[-1]
    assert (row["cash"], row.cash_method) == (7_901, "total_minus_restricted")
    assert (row["short_term_securities"], row.securities_method, row.excess_cash_reason) == (
        None, None, "unclassified_securities")


def test_company_report_rules_off_never_calls_them(report, monkeypatch):
    report(_bal(Cash=5_200, **{TOTAL_CASH: 7_901}))

    async def forbidden(*_):
        raise AssertionError("called with the rules off")

    monkeypatch.setattr(pipeline, "refuse_note_cash", forbidden)
    monkeypatch.setattr(pipeline, "refuse_securities_inside_cash", forbidden)
    row = asyncio.run(pipeline.company_report("x", years=1, proven_tags=False)).rows[-1]
    assert row["cash"] == 5_200 and row.cash_method is None


def test_company_report_passes_its_reads_to_both_refusals(report, monkeypatch):
    report(_bal(Cash=5_200, **{TOTAL_CASH: 7_901}))
    seen = {}

    def spy(name):
        async def refuse(cik, row, reads=None):
            seen[name] = reads
        return refuse

    monkeypatch.setattr(pipeline, "refuse_note_cash", spy("p1"))
    monkeypatch.setattr(pipeline, "refuse_securities_inside_cash", spy("p2"))
    asyncio.run(pipeline.company_report("x", years=1))
    assert isinstance(seen["p1"], pipeline.S43Reads) and seen["p1"] is seen["p2"]
