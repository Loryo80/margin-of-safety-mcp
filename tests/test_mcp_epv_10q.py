"""REGISTER S33.3 et S33.4 (0.1.25) : tresorerie relue du dernier 10-Q et EPV des fonds propres a ce bilan."""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from value_machine.mcp import tools_numbers as tn
from value_machine.quant import financials_10y as f10
from value_machine.quant import parser_xbrl as px

CASH, SEC = "CashAndCashEquivalentsAtCarryingValue", "MarketableSecuritiesCurrent"
SUBTOTAL = "CashCashEquivalentsAndShortTermInvestments"
Q_END = date(2026, 9, 30)


def fact(tag, value, acc="q-acc", end=Q_END, form="10-Q"):
    return px.Fact(tag, "USD", value, None, end, date(2026, 10, 30), form, acc, 2027, "Q3")


def cf(*facts):
    by_tag = {}
    for f in facts:
        by_tag.setdefault(("us-gaap", f.tag), []).append(f)
    return px.CompanyFacts(1, "X", {k: {"USD": tuple(v)} for k, v in by_tag.items()})


def latest(acc="q-acc", end=Q_END):
    return SimpleNamespace(accession=acc, period_end=end, filed=date(2026, 10, 30))


def last_row(securities_method="tagged", cash_method="tagged", tags=(CASH, SEC)):
    names = {CASH: "cash", SEC: "short_term_securities", SUBTOTAL: "cash_and_short_term"}
    return f10.FinancialYear(date(2025, 12, 31), {}, {names[t]: fact(t, 1.0, "k-acc", date(2025, 12, 31), "10-K") for t in tags},
                             securities_method=securities_method, cash_method=cash_method)


def test_cash_10q_tagged():
    assert tn.cash_10q(cf(fact(CASH, 100.0), fact(SEC, 20.0)), latest(), last_row()) == (120.0, "tagged", None)


def test_cash_10q_other_tag_is_never_a_fallback():
    out = tn.cash_10q(cf(fact(CASH, 100.0), fact("ShortTermInvestments", 20.0)), latest(), last_row())
    assert out == (None, None, "not_in_10q")


def test_cash_10q_other_accession():
    out = tn.cash_10q(cf(fact(CASH, 100.0), fact(SEC, 20.0, "other-acc")), latest(), last_row())
    assert out == (None, None, "not_in_10q")


@pytest.mark.parametrize("row", [
    last_row(securities_method="none_reported_instance"),
    last_row(securities_method="balance_structure"),
    last_row(cash_method="total_minus_restricted"),
    last_row(securities_method=None),
])
def test_cash_10q_not_rereadable(row):
    out = tn.cash_10q(cf(fact(CASH, 100.0), fact(SEC, 20.0)), latest(), row)
    assert out == (None, None, "cash_method_not_rereadable")


def test_cash_10q_cash_and_short_term():
    row = last_row("cash_and_short_term", None, (SUBTOTAL,))
    assert tn.cash_10q(cf(fact(SUBTOTAL, 130.0)), latest(), row) == (130.0, "cash_and_short_term", None)


def test_cash_10q_uses_the_latest_10q_only():
    """Le depot lu est celui de ``latest_10q`` (connu a as_of), jamais un 10-Q posterieur present dans les faits."""
    old, new = date(2026, 6, 30), Q_END
    facts = cf(fact(CASH, 10.0, "old", old), fact(SEC, 1.0, "old", old), fact(CASH, 99.0, "new", new), fact(SEC, 9.0, "new", new))
    assert tn.cash_10q(facts, latest("old", old), last_row())[0] == 11.0


def debt(value=194827.0, change_reason=None):
    return {"value": value, "change_reason": change_reason}


def test_epv_10q_equity():
    out = tn.epv_10q_payload(314734.0, (123029.0, "tagged", None), debt(), 2732627.0, latest(), None)
    assert out["equity"] == pytest.approx(242936.0) and out["reason"] is None
    assert out["margin_of_safety"] == pytest.approx(1 - 2732627 / 242936)
    assert (out["excess_cash"], out["debt"]) == (123029.0, 194827.0)
    assert (out["period_end"], out["accession"]) == ("2026-09-30", "q-acc")


@pytest.mark.parametrize(("operations", "cash", "debt_10q", "reason"), [
    (314734.0, (123029.0, "tagged", None), debt(change_reason="finance_lease_not_in_10q"), "debt_10q_not_comparable"),
    (314734.0, (123029.0, "tagged", None), debt(value=None), "debt_10q_unavailable"),
    (314734.0, (123029.0, "tagged", None), None, "debt_10q_unavailable"),
    (314734.0, (None, None, "not_in_10q"), debt(), "cash_unavailable"),
    (None, (123029.0, "tagged", None), debt(), "missing_epv"),
])
def test_epv_10q_reasons(operations, cash, debt_10q, reason):
    out = tn.epv_10q_payload(operations, cash, debt_10q, 2732627.0, latest(), None)
    assert out["equity"] is None and out["margin_of_safety"] is None and out["reason"] == reason
    assert out["excess_cash"] == cash[0] and out["excess_cash_reason"] == cash[2]


def test_epv_10q_without_market_cap_says_why_the_margin_is_null():
    out = tn.epv_10q_payload(314734.0, (123029.0, "tagged", None), debt(), None, latest(), None)
    assert out["equity"] is not None and out["margin_of_safety"] is None and out["reason"] == "missing_market_cap"


def test_epv_10q_without_10q_and_for_financials():
    cash = (123029.0, "tagged", None)
    assert tn.epv_10q_payload(1.0, cash, debt(), 2.0, None, None) is None
    out = tn.epv_10q_payload(1.0, cash, debt(), 2.0, latest(), "financial_sector_out_of_model")
    assert out["reason"] == "financial_sector_out_of_model"
    assert (out["excess_cash"], out["debt"], out["equity"], out["margin_of_safety"]) == (None, None, None, None)


async def test_valuation_description_explains_the_new_blocks_and_the_margin():
    from mcp import Client

    from value_machine.mcp.server import build_server
    async with Client(build_server()) as c:
        doc = " ".join(next(t.description for t in (await c.list_tools()).tools if t.name == "vm_valuation").split())
    for word in ("epv_detail", "oe0_detail", "epv_latest_10q_balance", "cash_method_not_rereadable", "not_in_10q",
                 "debt_10q_not_comparable", "debt_10q_unavailable", "cash_unavailable"):
        assert word in doc, word
    assert "-6.66" in doc and len(doc) <= 16_384


# ------------------------------------------------------------------ S34 : preuves du 10-K appliquees au 10-Q

from value_machine.providers.sec_edgar import instance
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode
from value_machine.quant import balance_structure as bs


def inst(name, value, end=Q_END, dims=()):
    return instance.InstanceFact(name, "us-gaap", value, "USD", None, end, dims)


def proof_row(method="none_reported_instance", cash_method="tagged"):
    row = last_row(securities_method=method, cash_method=cash_method, tags=(CASH,))
    row.revenue_method = "chain"
    return row


@pytest.fixture
def seen(monkeypatch):
    """Instance et structure du 10-Q simulees ; chaque accession demandee est notee."""
    state = {"facts": [inst(CASH, 100.0)], "roles": [], "asked": []}

    async def fetch_instance(cik, accession):
        state["asked"].append(("instance", accession))
        if isinstance(state["facts"], Exception):
            raise state["facts"]
        return state["facts"]

    async def fetch_calculation(cik, accession):
        state["asked"].append(("calculation", accession))
        return state["roles"]
    monkeypatch.setattr(tn.instance, "fetch_instance", fetch_instance)
    monkeypatch.setattr(tn.calculation, "fetch_calculation", fetch_calculation)
    return state


async def route(row, value=100.0):
    return await tn.cash_10q_route(1, cf(fact(CASH, value)), latest(), row)


@pytest.mark.parametrize("method", ["none_reported_instance", "balance_structure", "balance_structure_zero"])
async def test_route_proves_absence_on_the_10q_instance(seen, method):
    assert await route(proof_row(method)) == (100.0, "none_reported_instance", None)
    assert seen["asked"] == [("instance", "q-acc")]


async def test_route_reads_the_10q_structure_when_a_security_is_reported(seen, monkeypatch):
    seen["facts"] = [inst(CASH, 100.0), inst("MarketableSecuritiesCurrent", 20.0)]
    monkeypatch.setattr(tn._bs, "current_securities",
                        lambda roles, facts, end, tag, cash: bs.Outcome(20.0, bs.METHOD_READ) if (tag, cash) == (CASH, 100.0) else None)
    assert await route(proof_row()) == (120.0, "balance_structure", None)


async def test_route_unproven_securities(seen, monkeypatch):
    seen["facts"] = [inst(CASH, 100.0), inst("MarketableSecuritiesCurrent", 20.0)]
    monkeypatch.setattr(tn._bs, "current_securities", lambda *a: bs.Outcome(None, None, unknown="no_total"))
    assert await route(proof_row()) == (None, None, "securities_unproven_in_10q")


@pytest.mark.parametrize("facts", [
    [],                                                        # instance vide : aucune absence prouvee
    [inst(CASH, 100.0, date(2025, 12, 31))],                   # autre periode
    [inst(CASH, 100.0, dims=(("us-gaap:X", "us-gaap:Y"),))],   # seulement dimensionnelle
    [inst(CASH, 99.0)],                                        # autre valeur
    None,
    EdgarError(ErrorCode.TIMEOUT, "boom"),
])
async def test_route_without_a_covering_instance_is_unreadable(seen, facts):
    seen["facts"] = facts
    assert await route(proof_row()) == (None, None, "unreadable")


async def test_route_without_a_structure_is_unreadable(seen):
    seen["facts"], seen["roles"] = [inst(CASH, 100.0), inst("MarketableSecuritiesCurrent", 20.0)], None
    assert await route(proof_row()) == (None, None, "unreadable")


async def test_route_missing_cash_tag_in_10q(seen):
    out = await tn.cash_10q_route(1, cf(fact("Cash", 100.0)), latest(), proof_row())
    assert out == (None, None, "not_in_10q") and seen["asked"] == []


async def test_route_keeps_the_tagged_path_and_refuses_unproven_10k(seen):
    assert await tn.cash_10q_route(1, cf(fact(CASH, 100.0), fact(SEC, 20.0)), latest(), last_row()) == (120.0, "tagged", None)
    assert await route(proof_row(cash_method="total_minus_restricted")) == (None, None, "cash_method_not_rereadable")
    assert await route(proof_row(method=None)) == (None, None, "cash_method_not_rereadable")
    assert seen["asked"] == []


def test_epv_10q_lease_zero_without_a_10k_debt_is_not_comparable():
    d = {"value": 5.0, "change_reason": None, "assumed_zero": ["FinanceLeaseLiability"]}
    out = tn.epv_10q_payload(100.0, (10.0, "tagged", None), d, 50.0, latest(), None, debt_10k=None)
    assert out["equity"] is None and out["reason"] == "debt_10q_not_comparable"
    assert tn.epv_10q_payload(100.0, (10.0, "tagged", None), d, 50.0, latest(), None, debt_10k=4.0)["equity"] == 105.0
