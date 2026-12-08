"""parser_xbrl : lecture des companyfacts SEC en series annuelles Point-in-Time.

Deux familles de tests :
- synthetiques : une regle par test (fenetre annuelle, premiere valeur deposee, as_of,
  chaine de repli, conflits, unites, formulaires) ;
- reelles : extrait non modifie des companyfacts d'Alphabet (tests/fixtures/), pour les
  pieges 6 (split 20:1), 7 (chaine de tags ASC 606) et 8 (premiere valeur deposee).
"""
from __future__ import annotations

import gzip
import json
from datetime import date
from pathlib import Path

import pytest

from value_machine.quant import parser_xbrl as px

FIXTURE = Path(__file__).parent / "fixtures" / "googl_companyfacts.json.gz"


# ------------------------------------------------------------------ helpers synthetiques

def obs(val, end, filed, start=None, form="10-K", accn=None, fy=None, fp="FY"):
    o = {"val": val, "end": end, "filed": filed, "form": form,
         "accn": accn or f"acc-{filed}", "fy": fy, "fp": fp}
    if start is not None:
        o["start"] = start
    return o


def payload(tags: dict[str, list[dict]], unit: str = "USD") -> dict:
    return {"cik": 1, "entityName": "Test Co",
            "facts": {"us-gaap": {t: {"label": t, "units": {unit: o}} for t, o in tags.items()}}}


@pytest.fixture(scope="module")
def googl() -> px.CompanyFacts:
    return px.load_company_facts(json.loads(gzip.decompress(FIXTURE.read_bytes())))


# ------------------------------------------------------------------ chargement

def test_load_rejects_a_payload_without_facts():
    with pytest.raises(px.XbrlError):
        px.load_company_facts({"cik": 1})


def test_an_untagged_concept_is_absent_not_zero():
    cf = px.load_company_facts(payload({"Revenues": [obs(10, "2024-12-31", "2025-02-01", "2024-01-01")]}))
    assert px.annual_series(cf, "NetIncomeLoss", unit="USD") == {}


# ------------------------------------------------------------------ fenetre annuelle (piege 1 des notes)

def test_quarters_and_nine_month_spans_are_not_annual():
    # Les pieges sont places AVANT la valeur annuelle : l'ordre ne doit pas sauver le test.
    cf = px.load_company_facts(payload({"Revenues": [
        obs(26, "2024-12-31", "2025-02-01", "2024-10-01"),          # Q4 dans le 10-K
        obs(75, "2024-12-31", "2025-02-01", "2024-04-01"),          # 9 mois dans le 10-K
        obs(25, "2024-03-31", "2024-04-30", "2024-01-01", form="10-Q", fp="Q1"),
        obs(100, "2024-12-31", "2025-02-01", "2024-01-01"),
    ]}))
    s = px.annual_series(cf, "Revenues", unit="USD")
    assert list(s) == [date(2024, 12, 31)]
    assert s[date(2024, 12, 31)].value == 100


def test_a_multi_year_cumulative_span_is_not_annual():
    cf = px.load_company_facts(payload({"Revenues": [
        obs(190, "2024-12-31", "2025-02-01", "2023-01-01"),         # 2 ans cumules
        obs(100, "2024-12-31", "2025-02-01", "2024-01-01"),
    ]}))
    assert px.annual_series(cf, "Revenues", unit="USD")[date(2024, 12, 31)].value == 100


@pytest.mark.parametrize("start", ["2024-02-01", "2022-12-01"])  # 334 et 761 jours
def test_spans_just_outside_the_window_are_rejected(start):
    cf = px.load_company_facts(payload({"Revenues": [obs(100, "2024-12-31", "2025-02-01", start)]}))
    assert px.annual_series(cf, "Revenues", unit="USD") == {}


@pytest.mark.parametrize("start", ["2024-01-01", "2023-12-26", "2024-01-08"])  # 365, 371, 358 jours
def test_52_53_week_years_are_annual(start):
    cf = px.load_company_facts(payload({"Revenues": [obs(100, "2024-12-31", "2025-02-01", start)]}))
    assert date(2024, 12, 31) in px.annual_series(cf, "Revenues", unit="USD")


def test_instant_concepts_have_no_span():
    cf = px.load_company_facts(payload({"StockholdersEquity": [
        obs(500, "2024-12-31", "2025-02-01"),
        obs(400, "2024-06-30", "2024-07-30", form="10-Q", fp="Q2"),
    ]}))
    s = px.annual_series(cf, "StockholdersEquity", unit="USD", kind="instant")
    assert {k: v.value for k, v in s.items()} == {date(2024, 12, 31): 500}


def test_a_flow_query_never_returns_an_instant_and_vice_versa():
    for order in (1, -1):  # l'ordre de la liste ne doit jamais decider
        cf = px.load_company_facts(payload({"X": [
            obs(1, "2024-12-31", "2025-02-01"),
            obs(2, "2024-12-31", "2025-02-01", "2024-01-01"),
        ][::order]}))
        assert px.annual_series(cf, "X", unit="USD", kind="flow")[date(2024, 12, 31)].value == 2
        assert px.annual_series(cf, "X", unit="USD", kind="instant")[date(2024, 12, 31)].value == 1


def test_two_different_annual_spans_for_one_year_end_in_one_filing_conflict():
    cf = px.load_company_facts(payload({"X": [
        obs(100, "2024-12-31", "2025-02-01", "2024-01-01", accn="a1"),   # 365 j
        obs(104, "2024-12-31", "2025-02-01", "2023-12-26", accn="a1"),   # 371 j
    ]}))
    with pytest.raises(px.XbrlError, match="conflict"):
        px.annual_series(cf, "X", unit="USD")


# ------------------------------------------------------------------ formulaires

def test_20f_is_annual_but_40f_and_10q_are_excluded():
    """20-F us-gaap (STMicroelectronics) accepte ; 40-F (canadien, souvent IFRS) et 10-Q exclus."""
    cf = px.load_company_facts(payload({"Revenues": [
        obs(1, "2024-12-31", "2025-03-01", "2024-01-01", form="20-F"),
        obs(2, "2023-12-31", "2024-03-01", "2023-01-01", form="40-F"),
        obs(3, "2022-12-31", "2023-03-01", "2022-01-01", form="10-Q"),
    ]}))
    assert list(px.annual_series(cf, "Revenues", unit="USD")) == [date(2024, 12, 31)]


def test_original_annual_filing_is_the_earliest_across_all_tags():
    """Amphenol FY2016 : CA tague (ASC 606) seulement dans le 10-K de 2019 ; le 10-K
    d'origine (2017) est trouve par un autre flux annuel du meme exercice."""
    cf = px.load_company_facts(payload({
        "RevenueFromContractWithCustomerExcludingAssessedTax": [
            obs(100, "2016-12-31", "2019-02-13", "2016-01-01", accn="a-2019")],
        "NetIncomeLoss": [
            obs(10, "2016-12-31", "2017-02-17", "2016-01-01", accn="a-2017"),
            obs(10, "2016-12-31", "2018-02-21", "2016-01-01", accn="a-2018"),
            obs(9, "2016-12-31", "2017-01-20", "2016-10-01", accn="q-2017", form="10-Q"),   # trimestriel
            obs(9, "2016-12-31", "2017-01-25", "2016-07-01", accn="s-2017")],             # 6 mois : pas annuel
    }))
    got = px.original_annual_filings(cf, [date(2016, 12, 31)])
    assert got[date(2016, 12, 31)].accession == "a-2017"
    assert px.original_annual_filings(cf, [date(2016, 12, 31)], as_of=date(2017, 1, 1)) == {}
    assert px.original_annual_filings(cf, [date(2015, 12, 31)]) == {}


def test_an_amendment_does_not_override_the_original_under_first_filed():
    cf = px.load_company_facts(payload({"Revenues": [
        obs(100, "2024-12-31", "2025-02-01", "2024-01-01"),
        obs(90, "2024-12-31", "2025-05-01", "2024-01-01", form="10-K/A"),
    ]}))
    assert px.annual_series(cf, "Revenues", unit="USD")[date(2024, 12, 31)].value == 100
    assert px.annual_series(cf, "Revenues", unit="USD", policy="latest_filed")[date(2024, 12, 31)].value == 90


def test_an_amendment_fills_a_period_the_original_did_not_tag():
    cf = px.load_company_facts(payload({"Revenues": [
        obs(90, "2024-12-31", "2025-05-01", "2024-01-01", form="10-K/A"),
    ]}))
    assert px.annual_series(cf, "Revenues", unit="USD")[date(2024, 12, 31)].form == "10-K/A"


# ------------------------------------------------------------------ Point-in-Time (piege 8)

def test_first_filed_keeps_the_original_and_latest_keeps_the_restatement():
    cf = px.load_company_facts(payload({"NetIncomeLoss": [
        obs(110, "2023-12-31", "2025-02-01", "2023-01-01"),   # retraitement dans le 10-K suivant
        obs(100, "2023-12-31", "2024-02-01", "2023-01-01"),
    ]}))
    first = px.annual_series(cf, "NetIncomeLoss", unit="USD")[date(2023, 12, 31)]
    latest = px.annual_series(cf, "NetIncomeLoss", unit="USD", policy="latest_filed")[date(2023, 12, 31)]
    assert (first.value, first.filed) == (100, date(2024, 2, 1))
    assert (latest.value, latest.filed) == (110, date(2025, 2, 1))


def test_as_of_hides_everything_filed_after_the_date():
    cf = px.load_company_facts(payload({"NetIncomeLoss": [
        obs(100, "2023-12-31", "2024-02-01", "2023-01-01"),
        obs(110, "2023-12-31", "2025-02-01", "2023-01-01"),
        obs(120, "2024-12-31", "2025-02-01", "2024-01-01"),
    ]}))
    s = px.annual_series(cf, "NetIncomeLoss", unit="USD", policy="latest_filed", as_of=date(2024, 12, 31))
    assert {k: v.value for k, v in s.items()} == {date(2023, 12, 31): 100}


def test_as_of_is_inclusive_of_the_filing_day():
    cf = px.load_company_facts(payload({"NetIncomeLoss": [obs(100, "2023-12-31", "2024-02-01", "2023-01-01")]}))
    assert px.annual_series(cf, "NetIncomeLoss", unit="USD", as_of=date(2024, 2, 1))


def test_two_values_for_one_period_in_one_filing_is_an_error_not_a_pick():
    """Typique d'un fait par classe d'actions dont SEC a retire la dimension."""
    cf = px.load_company_facts(payload({"X": [
        obs(5, "2024-12-31", "2025-02-01", "2024-01-01", accn="a1"),
        obs(7, "2024-12-31", "2025-02-01", "2024-01-01", accn="a1"),
    ]}))
    with pytest.raises(px.XbrlError, match="conflict"):
        px.annual_series(cf, "X", unit="USD")


def test_an_exact_duplicate_in_one_filing_is_harmless():
    cf = px.load_company_facts(payload({"X": [
        obs(5, "2024-12-31", "2025-02-01", "2024-01-01", accn="a1"),
        obs(5, "2024-12-31", "2025-02-01", "2024-01-01", accn="a1"),
    ]}))
    assert px.annual_series(cf, "X", unit="USD")[date(2024, 12, 31)].value == 5


# ------------------------------------------------------------------ unites

def test_a_unit_the_concept_does_not_carry_is_absent():
    cf = px.load_company_facts(payload({"Revenues": [obs(1, "2024-12-31", "2025-03-01", "2024-01-01")]}, unit="EUR"))
    assert px.annual_series(cf, "Revenues", unit="USD") == {}
    assert px.annual_series(cf, "Revenues", unit="EUR")


# ------------------------------------------------------------------ chaine de repli (piege 7)

def test_the_chain_resolves_per_period_with_priority_order():
    cf = px.load_company_facts(payload({
        "RevenueFromContractWithCustomerExcludingAssessedTax": [
            obs(200, "2022-12-31", "2023-02-01", "2022-01-01"),
            obs(150, "2021-12-31", "2022-02-01", "2021-01-01"),
        ],
        "Revenues": [
            obs(151, "2021-12-31", "2022-02-01", "2021-01-01"),
            obs(100, "2020-12-31", "2021-02-01", "2020-01-01"),
        ],
    }))
    s = px.resolve_chain(cf, ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues"], unit="USD")
    assert {k.year: (v.value, v.tag) for k, v in s.items()} == {
        2020: (100, "Revenues"),
        2021: (150, "RevenueFromContractWithCustomerExcludingAssessedTax"),
        2022: (200, "RevenueFromContractWithCustomerExcludingAssessedTax"),
    }


def test_the_chain_prefers_the_earliest_filing_over_tag_priority():
    """Piege 8 applique a la chaine : un tag prioritaire depose PLUS TARD ne remplace pas
    la valeur que le marche connaissait deja."""
    cf = px.load_company_facts(payload({
        "Preferred": [obs(101, "2016-12-31", "2018-02-01", "2016-01-01")],
        "Fallback": [obs(100, "2016-12-31", "2017-02-01", "2016-01-01")],
    }))
    first = px.resolve_chain(cf, ["Preferred", "Fallback"], unit="USD")[date(2016, 12, 31)]
    latest = px.resolve_chain(cf, ["Preferred", "Fallback"], unit="USD", policy="latest_filed")[date(2016, 12, 31)]
    assert (first.value, first.tag) == (100, "Fallback")
    assert (latest.value, latest.tag) == (101, "Preferred")


def test_an_empty_chain_is_a_config_error():
    cf = px.load_company_facts(payload({}))
    with pytest.raises(px.XbrlError):
        px.resolve_chain(cf, [], unit="USD")


# ------------------------------------------------------------------ Alphabet reel

def test_googl_revenue_chain_crosses_the_asc606_gaps(googl):
    s = px.resolve_chain(googl, px.CHAINS["revenue"], unit="USD")
    got = {k.year: v.value for k, v in s.items() if k.year >= 2021}
    assert got == {2021: 257_637_000_000, 2022: 282_836_000_000, 2023: 307_394_000_000,
                   2024: 350_018_000_000, 2025: 402_836_000_000}
    assert s[date(2022, 12, 31)].tag == "RevenueFromContractWithCustomerExcludingAssessedTax"
    assert s[date(2025, 12, 31)].tag == "Revenues"


def test_googl_split_is_visible_between_first_filed_and_latest(googl):
    """Piege 6 : EPS FY2021 = 112.20 dans le 10-K d'origine, 5.61 apres le split 20:1."""
    end = date(2021, 12, 31)
    first = px.annual_series(googl, "EarningsPerShareDiluted", unit="USD/shares")[end]
    latest = px.annual_series(googl, "EarningsPerShareDiluted", unit="USD/shares", policy="latest_filed")[end]
    assert first.value == pytest.approx(112.20)
    assert latest.value == pytest.approx(5.61)
    assert first.value / latest.value == pytest.approx(20, rel=0.01)


def test_googl_total_diluted_shares_are_only_tagged_from_fy2022(googl):
    """Piege 1 : avant le 10-K FY2024, Alphabet ne taguait les actions diluees que par classe."""
    s = px.annual_series(googl, "WeightedAverageNumberOfDilutedSharesOutstanding", unit="shares")
    assert min(s).year == 2022
