"""revenue : CA prouve par l'identite du compte de resultat (REGISTER "Serveur MCP 0.1.13", B1 a B3).

Faits synthetiques en M$ aux montants reels (NEE, GM, Alliant, CVX, KO) ; les fixtures reelles
(GOOGL, MSFT, NVDA, KEYS, CHKP) ne doivent pas bouger.
"""
from __future__ import annotations

import dataclasses
import gzip
import json
from datetime import date, timedelta
from pathlib import Path

import pytest
from test_financials_10y import _cf

from value_machine.quant import financials_10y as f10
from value_machine.quant import parser_xbrl as px
from value_machine.quant import revenue as rv

FIXTURES = Path(__file__).parent / "fixtures"
RFC = "RevenueFromContractWithCustomerExcludingAssessedTax"
RFC_TAX = "RevenueFromContractWithCustomerIncludingAssessedTax"
REG = "RegulatedAndUnregulatedOperatingRevenue"
OPEX, COSTS, EBIT, GAIN = "OperatingExpenses", "CostsAndExpenses", "OperatingIncomeLoss", "GainLossOnDispositionOfAssets1"
END25 = date(2025, 12, 31)
FILED25, ACC25 = "2026-02-10", "k25"


def _a(val, year=2025, filed=FILED25, accn=ACC25, form="10-K"):
    """Un fait annuel (val, end, filed, start, accn, form) ; fin au 31 decembre de ``year``."""
    return (val, f"{year}-12-31", filed, f"{year - 1}-12-31", accn, form)


def _facts(**by_tag):
    """tag -> valeur 2025 (ou liste de faits deja formes) ; renvoie un CompanyFacts."""
    return _cf({t: (v if isinstance(v, list) else [_a(v)]) for t, v in by_tag.items()})


def _rv_resolve(*args, **kw):
    """(faits, methodes) ; les exercices douteux sont testes dans test_mixed_revenue.py."""
    return rv.resolve(*args, **kw)[:2]


def _resolve(cf, *, as_of=None):
    chain = px.resolve_chain(cf, px.CHAINS["revenue"], unit="USD", as_of=as_of)
    return _rv_resolve(cf, chain, as_of=as_of)


def _nee(**extra):
    """NEE 2025 : contrats 25 800, total reglemente 27 412, charges 19 392, E 8 280, cession 439."""
    tags = {RFC_TAX: 25_800, REG: 27_412, OPEX: 19_392, EBIT: 8_280, GAIN: 439}
    tags.update(extra)
    return _facts(**{t: v for t, v in tags.items() if v is not None})


def test_constants():
    assert (rv.PROOF_TOLERANCE, rv.CHAIN, rv.PROVEN_TOTAL, rv.GOODS_NET) == \
        (0.005, "chain", "proven_total", "goods_net_proven")


def test_nee_2025_total_replaces_the_contract_revenue():
    facts, methods = _resolve(_nee())
    assert facts[END25].value == 27_412 and facts[END25].tag == REG
    assert methods == {END25: rv.PROVEN_TOTAL}


def test_nee_2025_without_the_disposal_fact_is_unchanged():
    """Ecart 260 > 0,5 % de 27 412 (137) : sans la cession, pas de preuve."""
    facts, methods = _resolve(_nee(**{GAIN: None}))
    assert facts[END25].value == 25_800 and facts[END25].tag == RFC_TAX
    assert methods == {END25: rv.CHAIN}


def test_gm_2025_revenues_proven_by_costs_and_expenses():
    cf = _facts(**{RFC: 167_971, "Revenues": 185_019, COSTS: 170_000, EBIT: 15_019})
    facts, methods = _resolve(cf)
    assert facts[END25].value == 185_019 and facts[END25].tag == "Revenues"
    assert methods[END25] == rv.PROVEN_TOTAL


def test_alliant_regulated_segment_is_rejected():
    """Contrats = Revenues = 4 362, balise reglementee 140 (un segment) : inchange."""
    cf = _facts(**{RFC: 4_362, "Revenues": 4_362, REG: 140, COSTS: 3_337, EBIT: 1_025})
    facts, methods = _resolve(cf)
    assert facts[END25].value == 4_362 and methods == {END25: rv.CHAIN}
    # meme si le fait actuel n'est pas prouve (E faux), 140 ne l'est pas non plus
    cf = _facts(**{RFC: 4_362, REG: 140, COSTS: 3_337, EBIT: 900})
    facts, methods = _resolve(cf)
    assert facts[END25].value == 4_362 and methods == {END25: rv.CHAIN}


def test_cvx_revenues_without_operating_income_is_unproven():
    cf = _facts(**{RFC: 184_432, "Revenues": 189_031})
    facts, methods = _resolve(cf)
    assert facts[END25].value == 184_432 and methods == {END25: rv.CHAIN}


def test_candidate_with_operating_income_but_no_charges_is_unproven():
    cf = _facts(**{RFC: 184_432, "Revenues": 189_031, EBIT: 5_000})
    facts, _ = _resolve(cf)
    assert facts[END25].value == 184_432


def test_current_fact_proven_and_candidate_proven_is_unchanged():
    # actuel 1 000 : r = 0 ; candidat 1 100 : r = -100, dans la borne de cession [-100, 0]
    cf = _facts(**{RFC: 1_000, "Revenues": 1_100, OPEX: 800, EBIT: 200, GAIN: -100})
    assert rv.is_proven(cf, 1_100, end=END25, accession=ACC25)
    assert rv.is_proven(cf, 1_000, end=END25, accession=ACC25)
    facts, methods = _resolve(cf)
    assert facts[END25].value == 1_000 and methods == {END25: rv.CHAIN}


def test_two_proven_different_candidates_leave_the_value_unchanged():
    # E + C = 1 004,5 : 1 000 (r = 4,5) et 1 009 (r = -4,5) sont tous deux dans 0,5 %, et
    # different de 0,9 % ; le fait actuel 900 n'est pas prouve
    cf = _facts(**{RFC: 900, "Revenues": 1_000, REG: 1_009, OPEX: 800, EBIT: 204.5})
    assert rv.is_proven(cf, 1_000, end=END25, accession=ACC25)
    assert rv.is_proven(cf, 1_009, end=END25, accession=ACC25)
    facts, methods = _resolve(cf)
    assert facts[END25].value == 900 and methods == {END25: rv.CHAIN}


def test_two_proven_equal_candidates_replace():
    cf = _facts(**{RFC: 900, "Revenues": 1_000, REG: 1_001, OPEX: 800, EBIT: 200})
    facts, methods = _resolve(cf)
    assert (facts[END25].tag, facts[END25].value) == ("Revenues", 1_000)
    assert methods == {END25: rv.PROVEN_TOTAL}


def test_proven_candidate_close_to_the_current_value_still_counts_for_ambiguity():
    # actuel 1 000 non prouve (r = 400 > 398) ; Revenues 1 002 prouve (r = 398, borne de cession) ;
    # total reglemente 1 400 prouve (r = 0) : deux candidats prouves et differents -> inchange
    cf = _facts(**{RFC: 1_000, "Revenues": 1_002, REG: 1_400, OPEX: 800, EBIT: 600, GAIN: 398})
    assert not rv.is_proven(cf, 1_000, end=END25, accession=ACC25)
    assert rv.is_proven(cf, 1_002, end=END25, accession=ACC25) and rv.is_proven(cf, 1_400, end=END25, accession=ACC25)
    facts, methods = _resolve(cf)
    assert facts[END25].value == 1_000 and methods == {END25: rv.CHAIN}


@pytest.mark.parametrize("candidate, replaced", [(1_005, False), (1_006, True)])
def test_gap_of_exactly_half_a_percent_is_unchanged(candidate, replaced):
    # actuel 1 000 : r = 9 > 5 (non prouve) ; candidat : r = 9 - (candidat - 1 000)
    cf = _facts(**{RFC: 1_000, "Revenues": candidate, OPEX: 800, EBIT: 209})
    assert not rv.is_proven(cf, 1_000, end=END25, accession=ACC25)
    assert rv.is_proven(cf, candidate, end=END25, accession=ACC25)
    facts, methods = _resolve(cf)
    assert (facts[END25].value == candidate) is replaced
    assert methods[END25] == (rv.PROVEN_TOTAL if replaced else rv.CHAIN)


def test_chain_fact_outside_the_contract_tags_is_unchanged():
    """Chaine sur `Revenues` seul (pas de balise de contrats) : jamais corrige."""
    cf = _facts(**{"Revenues": 1_000, REG: 1_100, OPEX: 800, EBIT: 300})
    assert rv.is_proven(cf, 1_100, end=END25, accession=ACC25)
    facts, methods = _resolve(cf)
    assert facts[END25].value == 1_000 and facts[END25].tag == "Revenues" and methods == {END25: rv.CHAIN}


def test_candidate_must_come_from_the_same_filing():
    cf = _cf({RFC: [_a(25_800)], REG: [_a(27_412, accn="k26", filed="2027-02-10")],
              OPEX: [_a(19_392)], EBIT: [_a(8_280)], GAIN: [_a(439)]})
    facts, _ = _resolve(cf)
    assert facts[END25].value == 25_800


@pytest.mark.parametrize("gain, r, proven", [
    (-300, -200, True), (-300, -300, True), (-300, -301, False), (-300, -400, False),
    (-300, 100, False), (-300, 0, True),
    (300, 200, True), (300, 300, True), (300, 301, False), (300, -100, False),
])
def test_disposal_bound_holds_on_both_sides_whatever_the_sign(gain, r, proven):
    # V = 1 000, C = 800 -> V - C = 200 ; E = r + 200 (r hors de 0,5 % de V sauf r = 0)
    cf = _facts(**{OPEX: 800, EBIT: r + 200, GAIN: gain})
    assert rv.is_proven(cf, 1_000, end=END25, accession=ACC25) is proven


def test_tolerance_is_half_a_percent_of_the_revenue():
    for e, expected in ((205, True), (205.1, False), (195, True), (194.9, False)):
        cf = _facts(**{OPEX: 800, EBIT: e})
        assert rv.is_proven(cf, 1_000, end=END25, accession=ACC25) is expected


def test_costs_and_expenses_is_enough_and_either_charge_tag_suffices():
    assert rv.is_proven(_facts(**{COSTS: 800, EBIT: 200}), 1_000, end=END25, accession=ACC25)
    # OperatingExpenses ne ferme pas, CostsAndExpenses oui : un seul suffit
    cf = _facts(**{OPEX: 100, COSTS: 800, EBIT: 200})
    assert rv.is_proven(cf, 1_000, end=END25, accession=ACC25)
    assert not rv.is_proven(_facts(**{OPEX: 100, COSTS: 700, EBIT: 200}), 1_000, end=END25, accession=ACC25)


def test_proof_needs_operating_income_and_charges_in_the_same_filing():
    cf = _cf({OPEX: [_a(800)], EBIT: [_a(200, accn="k26", filed="2027-02-10")]})
    assert not rv.is_proven(cf, 1_000, end=END25, accession=ACC25)
    assert not rv.is_proven(_facts(**{EBIT: 200}), 1_000, end=END25, accession=ACC25)


# --- B3 : annees sans CA de chaine ---------------------------------------------------------

def _ko(**extra):
    """KO 2015 : ventes de biens 44 294, marge brute 26 812, cout des biens vendus 17 482."""
    tags = {"SalesRevenueGoodsNet": [_a(44_294, 2015, "2016-02-26", "k15")],
            "GrossProfit": [_a(26_812, 2015, "2016-02-26", "k15")],
            "CostOfGoodsSold": [_a(17_482, 2015, "2016-02-26", "k15")]}
    tags.update(extra)
    return _cf(tags)


def test_ko_2015_goods_net_proven_by_gross_profit():
    facts, methods = _rv_resolve(_ko(), {}, as_of=None)
    end = date(2015, 12, 31)
    assert facts[end].value == 44_294 and facts[end].tag == "SalesRevenueGoodsNet"
    assert methods == {end: rv.GOODS_NET}


def test_ko_2015_with_services_in_the_filing_is_absent():
    cf = _ko(SalesRevenueServicesNet=[_a(1_000, 2015, "2016-02-26", "k15")])
    assert _rv_resolve(cf, {}, as_of=None) == ({}, {})


def test_ko_2015_with_false_identity_is_absent():
    cf = _ko(CostOfGoodsSold=[_a(17_000, 2015, "2016-02-26", "k15")])
    assert _rv_resolve(cf, {}, as_of=None) == ({}, {})


def test_goods_net_identity_tolerance_and_cost_tags():
    # 26 812 + 17 482 = 44 294 ; 0,5 % = 221 : ecart 220 passe, 222 non
    ok = _ko(CostOfGoodsSold=[_a(17_482 + 220, 2015, "2016-02-26", "k15")])
    ko = _ko(CostOfGoodsSold=[_a(17_482 + 222, 2015, "2016-02-26", "k15")])
    assert len(_rv_resolve(ok, {}, as_of=None)[0]) == 1 and _rv_resolve(ko, {}, as_of=None)[0] == {}
    # cout sous une autre balise de la liste
    cf = _cf({"SalesRevenueGoodsNet": [_a(44_294, 2015, "2016-02-26", "k15")],
              "GrossProfit": [_a(26_812, 2015, "2016-02-26", "k15")],
              "CostOfRevenue": [_a(17_482, 2015, "2016-02-26", "k15")]})
    assert len(_rv_resolve(cf, {}, as_of=None)[0]) == 1
    # marge brute absente : pas de preuve
    cf = _cf({"SalesRevenueGoodsNet": [_a(44_294, 2015, "2016-02-26", "k15")],
              "CostOfGoodsSold": [_a(17_482, 2015, "2016-02-26", "k15")]})
    assert _rv_resolve(cf, {}, as_of=None)[0] == {}


def _nee_2013(**extra):
    tags = {REG: [_a(15_136, 2013, "2014-02-27", "k13")], OPEX: [_a(11_895, 2013, "2014-02-27", "k13")],
            EBIT: [_a(3_241, 2013, "2014-02-27", "k13")]}
    tags.update(extra)
    return _cf(tags)


def test_nee_2013_missing_year_is_added_as_proven_total():
    facts, methods = _rv_resolve(_nee_2013(), {}, as_of=None)
    end = date(2013, 12, 31)
    assert facts[end].value == 15_136 and facts[end].tag == REG
    assert methods == {end: rv.PROVEN_TOTAL}


def test_new_year_is_read_in_the_oldest_annual_filing():
    cf = _nee_2013(**{REG: [_a(15_136, 2013, "2014-02-27", "k13"), _a(14_000, 2013, "2015-02-27", "k14")]})
    facts, _ = _rv_resolve(cf, {}, as_of=None)
    assert facts[date(2013, 12, 31)].value == 15_136 and facts[date(2013, 12, 31)].accession == "k13"


def test_unproven_total_adds_no_year():
    cf = _nee_2013(**{EBIT: [_a(3_000, 2013, "2014-02-27", "k13")]})
    assert _rv_resolve(cf, {}, as_of=None) == ({}, {})


def test_new_year_must_be_a_real_annual_period_in_an_annual_filing():
    quarter = (15_136, "2013-12-31", "2014-02-27", "2013-10-01", "k13", "10-K")
    tenq = (15_136, "2013-12-31", "2014-02-27", "2012-12-31", "q13", "10-Q")
    for fact in (quarter, tenq):
        cf = _nee_2013(**{REG: [fact]})
        assert _rv_resolve(cf, {}, as_of=None) == ({}, {})


def test_chain_years_are_never_replaced_by_b3_and_results_are_sorted():
    cf = _cf({RFC: [_a(100, 2014, "2015-02-27", "k14")], REG: [_a(15_136, 2013, "2014-02-27", "k13")],
              OPEX: [_a(11_895, 2013, "2014-02-27", "k13")], EBIT: [_a(3_241, 2013, "2014-02-27", "k13")]})
    chain = px.resolve_chain(cf, px.CHAINS["revenue"], unit="USD")
    facts, methods = _rv_resolve(cf, chain, as_of=None)
    assert list(facts) == [date(2013, 12, 31), date(2014, 12, 31)]
    assert facts[date(2014, 12, 31)].value == 100
    assert methods == {date(2013, 12, 31): rv.PROVEN_TOTAL, date(2014, 12, 31): rv.CHAIN}


def test_goods_net_and_total_candidates_that_differ_add_nothing():
    cf = _cf({"SalesRevenueGoodsNet": [_a(44_294, 2015, "2016-02-26", "k15")],
              "GrossProfit": [_a(26_812, 2015, "2016-02-26", "k15")],
              "CostOfGoodsSold": [_a(17_482, 2015, "2016-02-26", "k15")],
              REG: [_a(50_000, 2015, "2016-02-26", "k15")], OPEX: [_a(40_000, 2015, "2016-02-26", "k15")],
              EBIT: [_a(10_000, 2015, "2016-02-26", "k15")]})
    assert _rv_resolve(cf, {}, as_of=None) == ({}, {})


# --- point in time et conflits -------------------------------------------------------------

def test_as_of_before_the_filing_reads_nothing():
    assert _rv_resolve(_nee_2013(), {}, as_of=date(2014, 2, 26)) == ({}, {})
    assert len(_rv_resolve(_nee_2013(), {}, as_of=date(2014, 2, 27))[0]) == 1
    assert _rv_resolve(_ko(), {}, as_of=date(2016, 2, 25)) == ({}, {})


def test_conflict_on_a_new_tag_keeps_the_previous_value():
    # deux valeurs pour la balise reglementee dans le meme depot : candidat ignore, sans erreur
    cf = _cf({RFC_TAX: [_a(25_800)], REG: [_a(27_412), _a(27_000)], OPEX: [_a(19_392)],
              EBIT: [_a(8_280)], GAIN: [_a(439)]})
    facts, methods = _resolve(cf)
    assert facts[END25].value == 25_800 and methods == {END25: rv.CHAIN}
    # conflit sur la balise de charges : la preuve est impossible, valeur d'avant
    cf = _cf({RFC_TAX: [_a(25_800)], REG: [_a(27_412)], OPEX: [_a(19_392), _a(19_000)],
              EBIT: [_a(8_280)], GAIN: [_a(439)]})
    facts, _ = _resolve(cf)
    assert facts[END25].value == 25_800
    # conflit sur la balise reglementee pour une annee absente : aucune annee ajoutee
    cf = _nee_2013(**{REG: [_a(15_136, 2013, "2014-02-27", "k13"), _a(15_000, 2013, "2014-02-27", "k13")]})
    assert _rv_resolve(cf, {}, as_of=None) == ({}, {})


# --- build_financials -----------------------------------------------------------------------

def test_build_financials_corrects_revenue_and_records_the_method():
    cf = _nee()
    [row] = f10.build_financials(cf, years=1)
    assert row["revenue"] == 27_412 and row.sources["revenue"].tag == REG
    assert row.revenue_method == rv.PROVEN_TOTAL
    [old] = f10.build_financials(cf, years=1, proven_tags=False)
    assert old["revenue"] == 25_800 and old.sources["revenue"].tag == RFC_TAX
    assert old.revenue_method is None


def test_build_financials_adds_a_missing_year_to_the_window():
    cf = _cf({RFC: [_a(100, 2014, "2015-02-27", "k14")], REG: [_a(15_136, 2013, "2014-02-27", "k13")],
              OPEX: [_a(11_895, 2013, "2014-02-27", "k13")], EBIT: [_a(3_241, 2013, "2014-02-27", "k13"),
                                                                    _a(50, 2014, "2015-02-27", "k14")]})
    rows = f10.build_financials(cf, years=5)
    assert [r.fiscal_year_end.year for r in rows] == [2013, 2014]
    assert [r.revenue_method for r in rows] == [rv.PROVEN_TOTAL, rv.CHAIN]
    assert [r.fiscal_year_end.year for r in f10.build_financials(cf, years=5, proven_tags=False)] == [2014]


def test_gross_profit_fallback_follows_the_corrected_revenue():
    cf = _nee(CostOfRevenue=[_a(1_000)])
    [row] = f10.build_financials(cf, years=1)
    assert row["gross_profit"] == 27_412 - 1_000 and row.gross_profit_method == "revenue_minus_cost"


@pytest.mark.parametrize("name", ["googl", "msft", "nvda", "keys", "chkp"])
def test_real_fixtures_are_unchanged_by_proven_tags(name):
    payload = json.loads(gzip.decompress((FIXTURES / f"{name}_companyfacts.json.gz").read_bytes()))
    cf = px.load_company_facts(payload)
    new = f10.build_financials(cf)
    old = f10.build_financials(cf, proven_tags=False)
    assert all(r.revenue_method is None for r in old)
    assert [dataclasses.replace(r, revenue_method=None, cash_method=None) for r in new] == old
    assert all(r.revenue_method == rv.CHAIN for r in new)


# --- annee ajoutee par B3 : un conflit de dette ou d'actions ne fait pas perdre l'emetteur -------

def _added_year_cf(*extra, conflict_in_chain_year=False):
    """Annee 2014 de chaine ; 2013 ajoutee par B3 (total reglemente prouve). ``extra`` : balises de
    bilan / actions ; le conflit (deux valeurs) porte sur l'annee 2013, ou 2014 si demande."""
    tags = {RFC: [_a(100, 2014, "2015-02-27", "k14")], REG: [_a(15_136, 2013, "2014-02-27", "k13")],
            OPEX: [_a(11_895, 2013, "2014-02-27", "k13")], EBIT: [_a(3_241, 2013, "2014-02-27", "k13")]}
    year, filed, acc = (2014, "2015-02-27", "k14") if conflict_in_chain_year else (2013, "2014-02-27", "k13")
    for tag in extra:
        name, _, unit = tag.partition("@")
        two = [(1_000, f"{year}-12-31", filed, None if unit != "shares" else f"{year - 1}-12-31", acc, "10-K"),
               (2_000, f"{year}-12-31", filed, None if unit != "shares" else f"{year - 1}-12-31", acc, "10-K")]
        tags[tag] = two
    return _cf(tags)


@pytest.mark.parametrize("tag, field, unavailable", [
    ("LongTermDebtNoncurrent", "debt", lambda r: r.debt_method == "unavailable" and r["debt"] is None),
    ("WeightedAverageNumberOfDilutedSharesOutstanding@shares", "diluted_shares",
     lambda r: r.shares.value is None and r["diluted_shares"] is None),
])
def test_conflict_in_an_added_year_makes_the_field_unknown_not_the_issuer_fail(tag, field, unavailable):
    cf = _added_year_cf(tag)
    old = f10.build_financials(cf, years=5, proven_tags=False)
    assert [r.fiscal_year_end.year for r in old] == [2014]
    rows = f10.build_financials(cf, years=5)
    assert [r.fiscal_year_end.year for r in rows] == [2013, 2014]
    added, kept = rows
    assert added.revenue_method == rv.PROVEN_TOTAL and unavailable(added) and field in added.conflicts
    # l'annee de chaine garde exactement ses valeurs d'avant
    assert dataclasses.replace(kept, revenue_method=None) == old[0]


@pytest.mark.parametrize("tag", ["LongTermDebtNoncurrent", "WeightedAverageNumberOfDilutedSharesOutstanding@shares"])
@pytest.mark.parametrize("proven_tags", [True, False])
def test_conflict_in_a_chain_year_still_raises(tag, proven_tags):
    cf = _added_year_cf(tag, conflict_in_chain_year=True)
    with pytest.raises(px.XbrlError) as exc:
        f10.build_financials(cf, years=5, proven_tags=proven_tags)
    assert px.is_conflict(exc.value)


@pytest.mark.parametrize("first, second", [("Revenues", REG), (REG, "Revenues")])
def test_result_does_not_depend_on_which_tag_holds_which_amount(first, second):
    # actuel 1 000 non prouve (r = 5,5 > 5) ; 1 004 (r = 1,5) et 1 006 (r = -0,5) prouves
    cf = _facts(**{RFC: 1_000, first: 1_004, second: 1_006, OPEX: 800, EBIT: 205.5})
    assert not rv.is_proven(cf, 1_000, end=END25, accession=ACC25)
    assert rv.is_proven(cf, 1_004, end=END25, accession=ACC25) and rv.is_proven(cf, 1_006, end=END25, accession=ACC25)
    facts, methods = _resolve(cf)
    # 1 004 differe de 0,4 % du fait actuel (non retenu) ; 1 006 de 0,6 % : c'est lui, quel que soit l'ordre
    assert facts[END25].value == 1_006 and methods == {END25: rv.PROVEN_TOTAL}


# --- revue finale : doublons d'exercice (B3) et total nul ou negatif ----------------------------

def _f(val, end, filed, accn, start=None, form="10-K"):
    """Un fait annuel a une fin d'exercice libre (val, end, filed, start, accn, form)."""
    return (val, end, filed, start or f"{int(end[:4]) - 1}{end[4:]}", accn, form)


def test_b3_year_within_a_year_of_a_chain_end_is_not_added_twice():
    # chaine au 2012-12-31, total reglemente prouve au 2012-12-29 : meme exercice, pas de ligne en plus
    cf = _cf({RFC: [_f(100, "2012-12-31", "2013-02-27", "k12")],
              REG: [_f(15_136, "2012-12-29", "2013-02-27", "k12")],
              OPEX: [_f(11_895, "2012-12-29", "2013-02-27", "k12")],
              EBIT: [_f(3_241, "2012-12-29", "2013-02-27", "k12")]})
    rows = f10.build_financials(cf, years=5)
    assert [r.fiscal_year_end for r in rows] == [date(2012, 12, 31)]
    assert rows[0]["revenue"] == 100 and rows[0].revenue_method == rv.CHAIN
    assert [(r.fiscal_year_end, r["revenue"]) for r in f10.build_financials(cf, years=5, proven_tags=False)] \
        == [(date(2012, 12, 31), 100)]


def test_b3_year_just_far_enough_from_a_chain_end_is_added():
    end = date(2012, 12, 31) - timedelta(days=px.ANNUAL_MIN_DAYS)
    cf = _cf({RFC: [_f(100, "2012-12-31", "2013-02-27", "k12")],
              REG: [_f(15_136, end.isoformat(), "2013-02-27", "k12")],
              OPEX: [_f(11_895, end.isoformat(), "2013-02-27", "k12")],
              EBIT: [_f(3_241, end.isoformat(), "2013-02-27", "k12")]})
    facts, _ = _rv_resolve(cf, px.resolve_chain(cf, px.CHAINS["revenue"], unit="USD", as_of=None), as_of=None)
    assert end in facts


def _reg_year(end, val=15_136, acc="k13", proven=True):
    ebit = 3_241 if proven else 3_000
    return {REG: [_f(val, end, "2014-02-27", acc)], OPEX: [_f(11_895, end, "2014-02-27", acc)],
            EBIT: [_f(ebit, end, "2014-02-27", acc)]}


def test_b3_unproven_neighbour_does_not_block_a_proven_year():
    good, bad = _reg_year("2013-12-31"), _reg_year("2013-12-29", proven=False)
    cf = _cf({t: good[t] + bad[t] for t in good})
    facts, methods = _rv_resolve(cf, {}, as_of=None)
    assert list(facts) == [date(2013, 12, 31)] and methods == {date(2013, 12, 31): rv.PROVEN_TOTAL}


def test_b3_two_proven_neighbours_add_neither():
    a, b = _reg_year("2013-12-31"), _reg_year("2013-12-29")
    assert _rv_resolve(_cf({t: a[t] + b[t] for t in a}), {}, as_of=None) == ({}, {})


def _two_candidates_2013(**extra):
    """2013-12-31 : ventes de biens 44 294 et total reglemente 50 000, tous deux prouves et differents ;
    2013-12-29 : total reglemente 15 136 prouve."""
    near = _reg_year("2013-12-29", acc="n13")
    one = {"SalesRevenueGoodsNet": 44_294, "GrossProfit": 26_812, "CostOfGoodsSold": 17_482, REG: 50_000,
           OPEX: 40_000, EBIT: 10_000}
    tags = {t: [_f(v, "2013-12-31", "2014-02-27", "k13")] for t, v in one.items()}
    for t, v in extra.items():                              # seconde valeur dans le meme depot : conflit
        tags[t].append(_f(v, "2013-12-31", "2014-02-27", "k13"))
    return _cf({t: tags.get(t, []) + near.get(t, []) for t in {*tags, *near}})


def test_b3_a_date_with_two_different_proven_candidates_still_blocks_its_neighbour():
    assert _rv_resolve(_two_candidates_2013(), {}, as_of=None) == ({}, {})


@pytest.mark.parametrize("tag, value", [(EBIT, 9_000), ("GrossProfit", 20_000)])
def test_b3_a_proven_candidate_beside_a_conflict_still_blocks_its_neighbour(tag, value):
    """EBIT en conflit : seules les ventes de biens sont prouvees ; GrossProfit : seul le total l'est."""
    assert _rv_resolve(_two_candidates_2013(**{tag: value}), {}, as_of=None) == ({}, {})


def test_b3_a_date_with_conflicts_only_blocks_nothing():
    facts, _ = _rv_resolve(_two_candidates_2013(**{EBIT: 9_000, "GrossProfit": 20_000}), {}, as_of=None)
    assert list(facts) == [date(2013, 12, 29)]


@pytest.mark.parametrize("tag, value", [(EBIT, 9_000), ("GrossProfit", 20_000)])
def test_b3_a_conflict_on_one_candidate_still_drops_the_date(tag, value):
    cf = _two_candidates_2013(**{tag: value})
    alone = {k: {u: [f for f in fl if f.end == date(2013, 12, 31)] for u, fl in units.items()}
             for k, units in cf.facts.items()}
    assert _rv_resolve(dataclasses.replace(cf, facts=alone), {}, as_of=None) == ({}, {})


def test_b3_other_errors_are_not_swallowed(monkeypatch):
    def boom(*a, **k):
        raise px.XbrlError("not a conflict")
    monkeypatch.setattr(rv, "_goods_net", boom)
    with pytest.raises(px.XbrlError, match="not a conflict"):
        _rv_resolve(_ko(), {}, as_of=None)


def test_b3_two_tags_dating_the_same_year_differently_add_neither():
    cf = _cf({
        "SalesRevenueGoodsNet": [_f(15_136, "2013-12-31", "2014-02-27", "k13")],
        "GrossProfit": [_f(5_000, "2013-12-31", "2014-02-27", "k13")],
        "CostOfRevenue": [_f(10_136, "2013-12-31", "2014-02-27", "k13")],
        REG: [_f(15_136, "2013-12-29", "2014-02-27", "k13")],
        OPEX: [_f(11_895, "2013-12-29", "2014-02-27", "k13")], EBIT: [_f(3_241, "2013-12-29", "2014-02-27", "k13")]})
    assert _rv_resolve(cf, {}, as_of=None) == ({}, {})


@pytest.mark.parametrize("total", [0, -50])
def test_b2_zero_or_negative_candidate_never_replaces_the_contract_revenue(total):
    cf = _facts(**{RFC: 5, "Revenues": total, COSTS: 100, EBIT: -100})
    facts, methods = _resolve(cf)
    assert facts[END25].value == 5 and methods == {END25: rv.CHAIN}


def test_b3_zero_or_negative_total_adds_no_year():
    cf = _nee_2013(**{REG: [_a(0, 2013, "2014-02-27", "k13")], OPEX: [_a(100, 2013, "2014-02-27", "k13")],
                      EBIT: [_a(-100, 2013, "2014-02-27", "k13")]})
    assert _rv_resolve(cf, {}, as_of=None) == ({}, {})


@pytest.mark.parametrize("goods, gross", [(0, 0), (-5, -105)])
def test_b3_zero_or_negative_goods_net_adds_no_year(goods, gross):
    cf = _cf({"SalesRevenueGoodsNet": [_a(goods, 2013, "2014-02-27", "k13")],
              "GrossProfit": [_a(gross, 2013, "2014-02-27", "k13")],
              "CostOfRevenue": [_a(100, 2013, "2014-02-27", "k13")]})
    assert _rv_resolve(cf, {}, as_of=None) == ({}, {})
