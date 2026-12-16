"""REGISTER S47.1 et S47.2 : norme et devise de publication lues dans companyfacts."""
from __future__ import annotations

from datetime import date

from value_machine.quant import issuer_profile as ip
from value_machine.quant import parser_xbrl as px


def fact(tax="us-gaap", unit="USD", *, start="2024-01-01", end="2024-12-31", filed="2025-03-01",
         form="20-F", accn="a", tag="T") -> tuple:
    return tax, unit, tag, {"val": 1, "start": start, "end": end, "filed": filed, "form": form, "accn": accn}


def cf(*facts) -> px.CompanyFacts:
    raw: dict = {}
    for i, (tax, unit, tag, entry) in enumerate(facts):
        raw.setdefault(tax, {}).setdefault(f"{tag}{i}", {"units": {}})["units"].setdefault(unit, []).append(entry)
    return px.load_company_facts({"cik": 1, "entityName": "T", "facts": raw})


def test_eur_us_gaap_20f():
    b = ip.reporting_basis(cf(*[fact(unit="EUR")] * 3))
    assert (b.standard, b.currency, b.form, b.reason) == ("us-gaap", "EUR", "20-F", None)
    assert (b.period_end, b.filed, b.accession) == (date(2024, 12, 31), date(2025, 3, 1), "a")


def test_translation_keeps_the_reporting_currency():
    b = ip.reporting_basis(cf(*[fact(unit="CNY")] * 5, *[fact(unit="USD")] * 2))
    assert (b.standard, b.currency) == ("us-gaap", "CNY")


def test_cad_annual_facts_filed_as_6k():
    b = ip.reporting_basis(cf(*[fact(unit="CAD", form="6-K")] * 3))
    assert (b.standard, b.currency, b.form) == ("us-gaap", "CAD", "6-K")


def test_ifrs():
    b = ip.reporting_basis(cf(*[fact("ifrs-full", "TWD")] * 3))
    assert (b.standard, b.currency) == ("ifrs-full", "TWD")


def test_latest_filing_wins_and_as_of_hides_it():
    facts = cf(fact("us-gaap", "USD", filed="2020-03-01", accn="a"),
               fact("ifrs-full", "EUR", filed="2022-03-01", accn="b"))
    now, then = ip.reporting_basis(facts), ip.reporting_basis(facts, as_of=date(2021, 1, 1))
    assert (now.standard, now.currency) == ("ifrs-full", "EUR")
    assert (then.standard, then.currency) == ("us-gaap", "USD")


def test_amendment_form_is_given_without_its_suffix():
    assert ip.reporting_basis(cf(fact(form="20-F/A"))).form == "20-F"


def test_quarters_instants_shares_and_proxies_are_ignored():
    b = ip.reporting_basis(cf(
        fact(unit="EUR", start="2024-10-01"),                       # 90 jours
        fact(unit="EUR", start=None),                               # instant
        fact(unit="shares"), fact(unit="shares"),
        fact(unit="EUR", form="DEF 14A", filed="2025-06-01", accn="p"),
        fact(unit="EUR", form="10-Q", filed="2025-07-01", accn="q"),
        fact(unit="USD", form="10-K")))
    assert (b.currency, b.form) == ("USD", "10-K")


def test_tie_is_null():
    b = ip.reporting_basis(cf(*[fact(unit="EUR")] * 2, *[fact(unit="USD")] * 2))
    assert (b.standard, b.currency, b.reason) == ("us-gaap", None, "ambiguous")


def test_no_annual_fact():
    b = ip.reporting_basis(cf(fact(start="2024-10-01")))
    assert b == ip.ReportingBasis(None, None, "no_annual_facts", None, None, None, None)
