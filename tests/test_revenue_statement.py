"""0.1.38 R1: pure reader of the statement revenue total (real fixtures plus synthetic roles)."""
import json
from datetime import date
from pathlib import Path

import pytest

from value_machine.providers.sec_edgar.calculation import Arc, Role
from value_machine.providers.sec_edgar.instance import InstanceFact
from value_machine.quant.revenue_statement import (
    Outcome,
    part_of_total,
    statement_total,
    without_settlement,
)

FIXTURES = Path(__file__).parent / "fixtures" / "revenue_statement"
END = date(2020, 12, 31)
START = date(2020, 1, 1)


def total(key):
    doc = json.loads((FIXTURES / f"{key}.json").read_text(encoding="utf-8"))
    roles = [Role(r["uri"], tuple(Arc(*a) for a in r["arcs"])) for r in doc["roles"]]
    facts = [InstanceFact(f["name"], f["taxonomy"], f["value"], f["unit"],
                          date.fromisoformat(f["start"]) if f["start"] else None, date.fromisoformat(f["end"]),
                          tuple(tuple(d) for d in f["dims"])) for f in doc["facts"]]
    out = statement_total(roles, facts, date.fromisoformat(doc["end"]))
    return out.value, out.qname


def test_rusha_2020():
    assert total("rusha_2020") == (4_735_940_000.0, "us-gaap:Revenues")


def test_txnm_2016():
    assert total("txnm_2016") == (1_362_951_000.0, "us-gaap:ElectricUtilityRevenue")


def test_hto_2025():
    assert total("hto_2025") == (800_590_000.0, "us-gaap:Revenues")


def arc(parent, child, prohibited=False):
    return Arc(f"us-gaap:{parent}" if ":" not in parent else parent,
               f"us-gaap:{child}" if ":" not in child else child, 1.0, prohibited)


def role(arcs, uri="http://x/role/ConsolidatedStatementsOfIncome"):
    return Role(uri, tuple(arcs))


def fact(name, value=100.0, taxonomy="us-gaap", start=START, end=END, unit="USD", dims=()):
    return InstanceFact(name, taxonomy, value, unit, start, end, dims)


BASE = [arc("OperatingIncomeLoss", "Revenues")]


def run(roles, facts):
    return statement_total(roles, facts, END)


def test_served_basic():
    out = run([role(BASE)], [fact("Revenues")])
    assert (out.value, out.qname, out.why) == (100.0, "us-gaap:Revenues", None)


def test_no_roles_falls_back():
    out = run(None, [fact("Revenues")])
    assert out.value is None and out.why == "no_calculation"
    out = run([role(BASE)], None)
    assert out.value is None and out.why == "no_instance"


def test_no_statement_role():
    for uri in ("http://x/role/BalanceSheet", "http://x/role/IncomeStatementParenthetical",
                "http://x/role/SegmentIncome", "http://x/role/AccountingPoliciesRevenueDetail"):
        out = run([role(BASE, uri)], [fact("Revenues")])
        assert out.value is None and out.why == "no_statement_role", uri
    out = run([role([arc("Assets", "Cash")])], [fact("Revenues")])
    assert out.value is None and out.why == "no_statement_role"


def test_no_revenue_total():
    out = run([role([arc("OperatingIncomeLoss", "CostOfRevenue")])], [fact("Revenues")])
    assert out.value is None and out.why == "no_revenue_total"


def test_two_top_candidates():
    out = run([role([arc("OperatingIncomeLoss", "Revenues"), arc("OperatingIncomeLoss", "SalesRevenueNet")])],
              [fact("Revenues"), fact("SalesRevenueNet")])
    assert out.value is None and out.why == "several_totals"


def test_child_candidate_is_not_top():
    arcs = BASE + [arc("Revenues", "OperatingLeasesIncomeStatementLeaseRevenue")]
    out = run([role(arcs)], [fact("Revenues", 7.0), fact("OperatingLeasesIncomeStatementLeaseRevenue", 5.0)])
    assert (out.value, out.qname) == (7.0, "us-gaap:Revenues")


def test_excluded_names():
    arcs = BASE + [arc("OperatingIncomeLoss", "GainLossOnSalesOfAssets"),
                   arc("OperatingIncomeLoss", "SalesAndMarketingExpense")]
    out = run([role(arcs)], [fact("Revenues")])
    assert (out.value, out.qname) == (100.0, "us-gaap:Revenues")


def test_period_bounds():
    for days, served in ((364, True), (371, True), (182, False)):
        start = date.fromordinal(END.toordinal() - days)
        out = run([role(BASE)], [fact("Revenues", start=start)])
        if served:
            assert out.value == 100.0, days
        else:
            assert out.value is None and out.why == "no_fact"


def test_other_end_unit_and_open_start_ignored():
    for bad in (fact("Revenues", end=date(2019, 12, 31), start=date(2019, 1, 1)),
                fact("Revenues", unit="EUR"), fact("Revenues", start=None)):
        out = run([role(BASE)], [bad])
        assert out.value is None and out.why == "no_fact"


def test_duplicate_fact_values():
    assert run([role(BASE)], [fact("Revenues"), fact("Revenues")]).value == 100.0
    assert run([role(BASE)], [fact("Revenues", 100.0), fact("Revenues", 100.4)]).value == 100.0
    out = run([role(BASE)], [fact("Revenues", 100.0), fact("Revenues", 200.0)])
    assert out.value is None and out.why == "conflicting_facts"


def test_dimensional_fact_ignored():
    out = run([role(BASE)], [fact("Revenues", dims=(("us-gaap:StatementBusinessSegmentsAxis", "x:A"),))])
    assert out.value is None and out.why == "no_fact"


def test_taxonomy_must_match():
    out = run([role(BASE)], [fact("Revenues", taxonomy="http://rusha/2020")])
    assert out.value is None and out.why == "no_fact"


def test_prohibited_arc_ignored():
    arcs = BASE + [arc("OperatingIncomeLoss", "SalesRevenueNet", prohibited=True)]
    out = run([role(arcs)], [fact("Revenues"), fact("SalesRevenueNet")])
    assert (out.value, out.qname) == (100.0, "us-gaap:Revenues")
    out = run([role([arc("OperatingIncomeLoss", "Revenues", prohibited=True)])], [fact("Revenues")])
    assert out.value is None and out.why == "no_statement_role"


def test_combined_filing_roles_agree_or_fall_back():
    r1 = role(BASE, "http://x/role/IncomeStatementA")
    r2 = role([arc("NetIncomeLoss", "SalesRevenueNet")], "http://x/role/IncomeStatementB")
    r3 = role([arc("NetIncomeLoss", "OperatingLeasesIncomeStatementLeaseRevenue")], "http://x/role/IncomeStatementC")
    agree = run([r1, r2], [fact("Revenues"), fact("SalesRevenueNet")])
    assert agree.value == 100.0
    differ = run([r1, r2], [fact("Revenues"), fact("SalesRevenueNet", 250.0)])
    assert differ.value is None and differ.why == "several_totals"
    only = run([r1, r3], [fact("Revenues")])                      # r3 yields no fact: dropped
    assert (only.value, only.qname) == (100.0, "us-gaap:Revenues")
    none = run([r1, r3], [])
    assert none.value is None and none.why == "no_fact"


def test_extension_total():
    arcs = [arc("OperatingIncomeLoss", "rusha:TotalRevenue")]
    out = run([role(arcs)], [fact("TotalRevenue", 9.0, taxonomy="http://rusha/2020")])
    assert (out.value, out.qname) == (9.0, "rusha:TotalRevenue")
    out = run([role(arcs)], [fact("TotalRevenue", 9.0, taxonomy="us-gaap")])
    assert out.value is None and out.why == "no_fact"


def test_contract_tag_is_a_candidate_and_its_child_is_not_served():
    arcs = [arc("OperatingIncomeLoss", "RevenueFromContractWithCustomerExcludingAssessedTax"),
            arc("RevenueFromContractWithCustomerExcludingAssessedTax", "OperatingLeasesIncomeStatementLeaseRevenue")]
    out = run([role(arcs)], [fact("RevenueFromContractWithCustomerExcludingAssessedTax", 8.0),
                             fact("OperatingLeasesIncomeStatementLeaseRevenue", 3.0)])
    assert (out.value, out.qname) == (8.0, "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax")


def test_tax_lines_are_not_candidates():
    arcs = BASE + [arc("OperatingIncomeLoss", "ExciseAndSalesTaxes")]
    out = run([role(arcs)], [fact("Revenues"), fact("ExciseAndSalesTaxes", 5.0)])
    assert (out.value, out.qname) == (100.0, "us-gaap:Revenues")


def test_ambiguous_role_blocks_serving_role():
    good = role(BASE, "http://x/role/IncomeStatementA")
    ambiguous = role([arc("NetIncomeLoss", "SalesRevenueNet"),
                      arc("NetIncomeLoss", "RevenueFromContractWithCustomerIncludingAssessedTax")],
                     "http://x/role/IncomeStatementB")
    out = run([good, ambiguous], [fact("Revenues"), fact("SalesRevenueNet", 90.0)])
    assert out.value is None and out.why == "several_totals"


def test_conflicting_role_blocks_serving_role():
    good = role(BASE, "http://x/role/IncomeStatementA")
    conflicting = role([arc("NetIncomeLoss", "SalesRevenueNet")], "http://x/role/IncomeStatementB")
    out = run([good, conflicting], [fact("Revenues"), fact("SalesRevenueNet", 1.0), fact("SalesRevenueNet", 2.0)])
    assert out.value is None and out.why == "conflicting_facts"


def test_oxy_2023():
    assert total("oxy_2023") == (28_257_000_000.0, "us-gaap:Revenues")


def test_operating_and_nonoperating_total_is_not_a_candidate():
    arcs = [arc("OperatingIncomeLoss", "oxy:RevenuesOperatingAndNonoperating"),
            arc("oxy:RevenuesOperatingAndNonoperating", "Revenues")]
    out = run([role(arcs)], [fact("RevenuesOperatingAndNonoperating", 120.0, taxonomy="http://oxy/2023"),
                             fact("Revenues", 100.0)])
    assert (out.value, out.qname) == (100.0, "us-gaap:Revenues")


def test_mgrc_2019():
    assert total("mgrc_2019") == (570_230_000.0, "us-gaap:Revenues")


def test_grandchild_candidate_under_non_candidate_is_not_top():
    arcs = BASE + [arc("Revenues", "mgrc:OperatingLeaseLeaseAndRelatedServicesIncome"),
                   arc("mgrc:OperatingLeaseLeaseAndRelatedServicesIncome", "OperatingLeasesIncomeStatementLeaseRevenue")]
    out = run([role(arcs)], [fact("Revenues", 570.0), fact("OperatingLeasesIncomeStatementLeaseRevenue", 101.0)])
    assert (out.value, out.qname) == (570.0, "us-gaap:Revenues")


def test_candidate_cycle_is_deterministic():
    arcs = [arc("OperatingIncomeLoss", "Revenues"), arc("Revenues", "SalesRevenueNet"), arc("SalesRevenueNet", "Revenues")]
    out = run([role(arcs)], [fact("Revenues"), fact("SalesRevenueNet")])
    assert out.value is None and out.why == "no_revenue_total"
    arcs = [arc("OperatingIncomeLoss", "Revenues"), arc("Revenues", "x:Other"), arc("x:Other", "Revenues")]
    assert run([role(arcs)], [fact("Revenues")]).value == 100.0       # self-cycle through a non-candidate


# ------------------------------------------------------------------ S53.5 P3 / P4

RFC = "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax"
LEASE = "us-gaap:LeaseIncome"


def load(key):
    doc = json.loads((FIXTURES / f"{key}.json").read_text(encoding="utf-8"))
    roles = [Role(r["uri"], tuple(Arc(*a) for a in r["arcs"])) for r in doc["roles"]]
    facts = [InstanceFact(f["name"], f["taxonomy"], f["value"], f["unit"],
                          date.fromisoformat(f["start"]) if f["start"] else None, date.fromisoformat(f["end"]),
                          tuple(tuple(d) for d in f["dims"])) for f in doc["facts"]]
    return roles, facts, date.fromisoformat(doc["end"])


def part(key, qname, value):
    roles, facts, end = load(key)
    out = part_of_total(roles, facts, end, qname, value)
    return out.value, out.qname


def settled(key, kept):
    roles, facts, end = load(key)
    total = statement_total(roles, facts, end)
    assert total.value is not None
    return without_settlement(roles, facts, end, total, kept)


def test_part_of_total_rusha_2022():         # two amounts filed; the lines add up to the second
    assert part("rusha_2022", RFC, 6_779_413_000.0) == (7_101_670_000.0, "us-gaap:Revenues")


def test_part_of_total_bank_subtotal_cass_2025():
    assert part("cass_2025", RFC, 107_997_000.0) == (190_750_000.0, "us-gaap:Revenues")


def test_settlement_vicr_2025():
    assert settled("vicr_2025", kept=407_701_000.0) is True


def test_settlement_needs_the_exact_difference():
    assert settled("vicr_2025", kept=407_700_000.0) is False


@pytest.mark.parametrize("key, kept", [("ge_2018", 113_543_000_000.0), ("v_2018", None), ("rusha_2020", None)])
def test_legitimate_parts_are_no_settlement(key, kept):
    roles, facts, end = load(key)
    total = statement_total(roles, facts, end)
    assert total.value is not None
    if kept is None:
        kept = total.value - 1.0
    assert without_settlement(roles, facts, end, total, kept) is False


def p3(arcs, facts, value=100.0, qname=RFC, roles=None):
    return part_of_total(roles if roles is not None else [role(arcs)], facts, END, qname, value)


P3_ARCS = [arc("OperatingIncomeLoss", "Revenues"), arc("Revenues", RFC.split(":")[1]), arc("Revenues", "LeaseIncome")]
P3_FACTS = [fact("Revenues", 120.0), fact(RFC.split(":")[1], 100.0), fact("LeaseIncome", 20.0)]


def test_p3_synthetic_served():
    out = p3(P3_ARCS, P3_FACTS)
    assert (out.value, out.qname, out.why) == (120.0, "us-gaap:Revenues", None)


def test_p3_served_within_half_percent_is_not_a_part():
    out = p3(P3_ARCS, P3_FACTS, value=119.5)
    assert (out.value, out.qname, out.why) == (None, None, "not_a_part")


def test_p3_total_not_larger_is_not_a_part():
    out = p3(P3_ARCS, P3_FACTS, value=130.0)
    assert out.value is None and out.why == "not_a_part"


def test_p3_element_outside_the_total_is_not_a_part():
    out = p3(P3_ARCS, P3_FACTS, qname="us-gaap:Other")
    assert out.value is None and out.why == "not_a_part"


def test_p3_two_amounts_none_equal_to_the_sum():
    facts = [fact("Revenues", 118.0), fact("Revenues", 125.0), fact(RFC.split(":")[1], 100.0), fact("LeaseIncome", 20.0)]
    out = p3(P3_ARCS, facts)
    assert out.value is None and out.why == "not_a_part"


def test_p3_two_amounts_one_equal_to_the_sum():
    facts = [fact("Revenues", 118.0), fact("Revenues", 120.0), fact(RFC.split(":")[1], 100.0), fact("LeaseIncome", 20.0)]
    assert p3(P3_ARCS, facts).value == 120.0


def test_p3_two_amounts_within_half_dollar_of_the_sum_serve_the_first():
    facts = [fact("Revenues", 120.2), fact("Revenues", 120.0), fact(RFC.split(":")[1], 100.0), fact("LeaseIncome", 20.0)]
    assert p3(P3_ARCS, facts).value == 120.2


def test_p3_two_amounts_one_figure_when_within_half_dollar():
    facts = [fact("Revenues", 120.0), fact("Revenues", 120.3), fact(RFC.split(":")[1], 100.0)]
    arcs = [arc("OperatingIncomeLoss", "Revenues"), arc("Revenues", RFC.split(":")[1])]
    assert p3(arcs, facts).value == 120.0         # one figure: no sum needed (the sum, 100, would match neither)


def test_p3_negative_weight_in_the_sum():
    arcs = [arc("OperatingIncomeLoss", "Revenues"), arc("Revenues", RFC.split(":")[1]),
            arc("Revenues", "Other"), Arc("us-gaap:Revenues", "us-gaap:SalesReturns", -1.0, False)]
    facts = [fact("Revenues", 130.0), fact("Revenues", 120.0), fact(RFC.split(":")[1], 100.0), fact("Other", 30.0),
             fact("SalesReturns", 10.0)]
    assert p3(arcs, facts).value == 120.0           # 100 + 30 - 10; with the sign ignored the sum would be 140


def test_p3_prohibited_arc_ignored_in_the_sum_and_the_descent():
    arcs = [arc("OperatingIncomeLoss", "Revenues"), arc("Revenues", RFC.split(":")[1]),
            arc("Revenues", "LeaseIncome", prohibited=True)]
    facts = [fact("Revenues", 120.0), fact("Revenues", 130.0), fact(RFC.split(":")[1], 100.0), fact("LeaseIncome", 20.0)]
    assert p3(arcs, facts).why == "not_a_part"                      # sum is 100: neither amount matches
    arcs = [arc("OperatingIncomeLoss", "Revenues"), arc("Revenues", "LeaseIncome", prohibited=True)]
    assert p3(arcs, P3_FACTS).why == "not_a_part"                   # the contract line is no longer below Revenues


def test_p3_revenues_absent_from_the_role():
    out = p3([arc("OperatingIncomeLoss", RFC.split(":")[1])], P3_FACTS)
    assert out.value is None and out.why == "not_a_part"


def test_p3_roles_without_revenues_are_ignored_roles_giving_different_totals_are_not_a_part():
    other = role([arc("OperatingIncomeLoss", "SalesRevenueNet")], uri="http://x/role/IncomeStatementOther")
    assert p3(None, P3_FACTS, roles=[role(P3_ARCS), other]).value == 120.0
    second = role(P3_ARCS, uri="http://x/role/ConsolidatedStatementsOfOperations")
    facts = [fact("Revenues", 120.0), fact("Revenues", 150.0), fact(RFC.split(":")[1], 100.0), fact("LeaseIncome", 20.0)]
    assert p3(None, facts, roles=[role(P3_ARCS), second]).value == 120.0     # same sum, same total in both roles
    third_arcs = [arc("OperatingIncomeLoss", "Revenues"), arc("Revenues", RFC.split(":")[1]), arc("Revenues", "Other")]
    facts = P3_FACTS + [fact("Revenues", 130.0), fact("Other", 30.0)]
    out = p3(None, facts, roles=[role(P3_ARCS), role(third_arcs, uri="http://x/role/ConsolidatedStatementsOfOperations")])
    assert out.value is None and out.why == "not_a_part"


BANK_ARCS = [arc("IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest", "Revenues"),
             arc("NoninterestIncome", RFC.split(":")[1])]


def test_p3_noninterest_income_subtotal():
    facts = [fact("Revenues", 190.0), fact("NoninterestIncome", 110.0), fact(RFC.split(":")[1], 100.0)]
    out = p3(BANK_ARCS, facts)
    assert (out.value, out.qname) == (190.0, "us-gaap:Revenues")


@pytest.mark.parametrize("noninterest", [190.0, 200.0])
def test_p3_noninterest_income_not_smaller_than_revenues(noninterest):
    facts = [fact("Revenues", 190.0), fact("NoninterestIncome", noninterest), fact(RFC.split(":")[1], 100.0)]
    out = p3(BANK_ARCS, facts)
    assert out.value is None and out.why == "not_a_part"


def test_p3_noninterest_income_without_a_fact():
    out = p3(BANK_ARCS, [fact("Revenues", 190.0), fact(RFC.split(":")[1], 100.0)])
    assert out.value is None and out.why == "not_a_part"


def test_p3_missing_inputs():
    assert part_of_total(None, P3_FACTS, END, RFC, 100.0).why == "not_a_part"
    assert part_of_total([role(P3_ARCS)], None, END, RFC, 100.0).why == "not_a_part"
    assert isinstance(part_of_total([role(P3_ARCS)], P3_FACTS, END, RFC, 100.0), Outcome)


# ------------------------------------------------------------------ S53.5bis (legal settlements, band against the served amount)

def _xfact(name, value):
    return fact(name, value, taxonomy="http://x.com/2020")


def _settle(arcs, facts, kept=100.0):
    roles = [role([arc("OperatingIncomeLoss", "Revenues"), *arcs])]
    total = statement_total(roles, facts, END)
    assert total.value == 120.0
    return without_settlement(roles, facts, END, total, kept)


RFC_L = RFC.split(":")[1]
BASE_FACTS = [fact("Revenues", 120.0), fact(RFC_L, 100.0)]


def test_p4_payment_business_is_not_a_settlement():
    arcs = [arc("Revenues", RFC_L), arc("Revenues", "x:SettlementServicesIncome")]
    assert _settle(arcs, [*BASE_FACTS, _xfact("SettlementServicesIncome", 20.0)]) is False


@pytest.mark.parametrize("name", ["PatentLitigationSettlement", "LegalSettlementIncome", "LawsuitProceeds"])
def test_p4_legal_names(name):
    arcs = [arc("Revenues", RFC_L), arc("Revenues", f"x:{name}")]
    assert _settle(arcs, [*BASE_FACTS, _xfact(name, 20.0)]) is True


@pytest.mark.parametrize("extra", [[], [3.0, 9.0]])
def test_p4_unproven_legal_child_gives_no_proof_in_the_role(extra):
    arcs = [arc("Revenues", RFC_L), arc("Revenues", "x:PatentLitigationSettlement"), arc("Revenues", "x:LawsuitIncome")]
    facts = [*BASE_FACTS, _xfact("PatentLitigationSettlement", 20.0), *(_xfact("LawsuitIncome", v) for v in extra)]
    assert _settle(arcs, facts) is False         # skipping the unproven child would give 120 - 20 = 100


def test_p4_duplicate_amounts_of_a_legal_child_are_one():
    arcs = [arc("Revenues", RFC_L), arc("Revenues", "x:PatentLitigationSettlement")]
    facts = [*BASE_FACTS, _xfact("PatentLitigationSettlement", 20.0), _xfact("PatentLitigationSettlement", 20.3)]
    assert _settle(arcs, facts) is True


def test_p3_band_is_measured_against_the_served_amount():
    arcs = [arc("OperatingIncomeLoss", "Revenues"), arc("Revenues", RFC_L)]
    assert p3(arcs, [fact("Revenues", 100_501.0)], value=100_000.0).value == 100_501.0
    assert p3(arcs, [fact("Revenues", 100_499.0)], value=100_000.0).why == "not_a_part"


def test_p3_every_role_must_prove_the_part():
    other = role([arc("OperatingIncomeLoss", "Revenues"), arc("Revenues", "LeaseIncome")],
                 uri="http://x/role/ConsolidatedStatementsOfOperations")
    assert p3(None, P3_FACTS, roles=[role(P3_ARCS), other]).why == "not_a_part"


def test_p3_unknown_child_is_not_a_zero_in_the_sum():
    arcs = [arc("OperatingIncomeLoss", "Revenues"), arc("Revenues", RFC_L), arc("Revenues", "LeaseIncome"), arc("Revenues", "Other")]
    facts = [fact("Revenues", 120.0), fact("Revenues", 125.0), fact(RFC_L, 100.0), fact("Other", 20.0)]   # LeaseIncome: no fact
    assert p3(arcs, facts).why == "not_a_part"
