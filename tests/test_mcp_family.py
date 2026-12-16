"""REGISTER 0.1.23, S31.2 : l'avertissement propre a la famille remplace financial_sector_out_of_model dans les deux outils."""
from __future__ import annotations

from datetime import date

import pytest
from mcp_helpers import call
from test_mcp_numbers import _with_sic

from value_machine.providers.fred import service as fred
from value_machine.quant import financial_family as ff

OLD = "financial_sector_out_of_model"
ARGS = {"ticker": "GOOGL", "as_of": "2025-06-30"}


@pytest.fixture
def dgs10(monkeypatch):
    async def obs(series, t):
        return (4.0, date(2025, 6, 27))
    monkeypatch.setattr(fred, "observation_before", obs)


async def test_financial_sic_without_family_tags_is_financial_other(googl_offline, dgs10, monkeypatch):
    _with_sic(monkeypatch, "6022")
    f = (await call("vm_financials", {**ARGS, "years": 5})).structured_content
    v = (await call("vm_valuation", {**ARGS, "market_cap": 2.0e12})).structured_content
    for out in (f, v):
        assert "financial_other" in out["warnings"] and OLD not in out["warnings"]
    assert v["warnings"][0] == "financial_other"
    assert v["epv"]["reason"] == OLD and v["epv"]["equity"] is None         # aucune valeur existante ne change


async def test_non_financial_issuer_has_no_family_warning(googl_offline, dgs10, monkeypatch):
    _with_sic(monkeypatch, "7370")
    f = (await call("vm_financials", {**ARGS, "years": 5})).structured_content
    v = (await call("vm_valuation", {**ARGS, "market_cap": 2.0e12})).structured_content
    for out in (f, v):
        assert not [w for w in out["warnings"] if w.startswith("financial_")]


async def test_a_detected_family_replaces_the_warning_and_keeps_the_financial_logic(googl_offline, dgs10, monkeypatch):
    _with_sic(monkeypatch, "3571")                                          # SIC non financier, famille detectee (BDC)
    monkeypatch.setattr(ff, "detect_family", lambda cf, sic, *, as_of: "bdc")
    f = (await call("vm_financials", {**ARGS, "years": 5})).structured_content
    v = (await call("vm_valuation", {**ARGS, "market_cap": 2.0e12})).structured_content
    assert "financial_bdc" in f["warnings"] and "financial_bdc" in v["warnings"]
    assert v["epv"]["reason"] == OLD and v["altman_z"]["reason"] == "financial_issuer"
    assert f["scores"]["reason"] == "financial_issuer"                      # vm_financials suit la meme logique financiere


async def test_family_detection_failure_never_fails_the_tool(googl_offline, dgs10, monkeypatch):
    _with_sic(monkeypatch, "6022")
    def boom(cf, sic, *, as_of):
        raise RuntimeError("detection down")
    monkeypatch.setattr(ff, "detect_family", boom)
    v = (await call("vm_valuation", {**ARGS, "market_cap": 2.0e12})).structured_content
    assert OLD in v["warnings"]                                             # repli : le comportement 0.1.22


# ------------------------------------------------------------------ tache 5 : le bloc `financial` des deux outils (S31.3 a S31.8)

from datetime import date as _date

from value_machine import pipeline
from value_machine.mcp import tools_numbers as tn
from value_machine.quant.financial_family import Figure

E_END = _date(2025, 12, 31)


def block(family="bank", figures=None):
    figs = {"tce": Figure(65.0, None, ("Goodwill",), "tagged"), "rotce": Figure(None, "missing_prior_year"),
            "ffo_per_share": Figure(8.5), "nav_per_share": Figure(19.5)}
    return pipeline.FamilyBlock(family, E_END, "0000000001-26-000001", figs if figures is None else figures)


def test_financial_payload_masks_an_unvalidated_family():
    out = tn.financial_payload(block(), {"bank": False}, detailed=False)
    assert out["family"] == "bank" and out["validated"] is False
    assert out["fiscal_year_end"] == "2025-12-31" and out["accession"] == "0000000001-26-000001"
    assert out["figures"]["tce"] == {"value": None, "reason": "family_not_validated"}
    assert out["figures"]["rotce"] == {"value": None, "reason": "family_not_validated"}


def test_financial_payload_shows_a_validated_family():
    out = tn.financial_payload(block(), {"bank": True}, detailed=False)
    assert out["validated"] is True
    assert out["figures"]["tce"] == {"value": 65.0, "reason": None}
    assert out["figures"]["rotce"] == {"value": None, "reason": "missing_prior_year"}


def test_financial_payload_detailed_adds_tags_and_method():
    out = tn.financial_payload(block(), {"bank": True}, detailed=True)
    assert out["figures"]["tce"] == {"value": 65.0, "reason": None, "tags": ["Goodwill"], "method": "tagged"}


def test_financial_payload_other_has_no_figures_and_says_so():
    out = tn.financial_payload(block("financial_other", {}), {}, detailed=False)
    assert out["figures"] == {} and out["reason"] == "no_family_figures" and out["validated"] is False


def test_financial_payload_without_a_block_is_absent():
    assert tn.financial_payload(None, {}, detailed=False) is None


@pytest.mark.parametrize("family, name, expected", [
    ("bank", "price_to_tbv", 1000.0 / 65.0), ("reit", "price_to_ffo", 100.0 / 8.5), ("bdc", "price_to_nav", 100.0 / 19.5)])
def test_price_ratios_by_family(family, name, expected):
    out = tn.price_ratios_payload(block(family), 1000.0, 100.0, {family: True})
    assert out["family"] == family and out["ratios"][name] == {"value": pytest.approx(expected), "reason": None}


def test_price_ratios_unvalidated_missing_inputs_and_other_families():
    assert tn.price_ratios_payload(block(), 1000.0, 100.0, {"bank": False})["ratios"]["price_to_tbv"] == \
        {"value": None, "reason": "family_not_validated"}
    assert tn.price_ratios_payload(block(), None, None, {"bank": True})["ratios"]["price_to_tbv"] == \
        {"value": None, "reason": "missing_market_cap"}
    assert tn.price_ratios_payload(block("reit"), 1000.0, None, {"reit": True})["ratios"]["price_to_ffo"] == \
        {"value": None, "reason": "missing_price"}
    assert tn.price_ratios_payload(block("insurer"), 1000.0, 100.0, {"insurer": True}) == {"family": "insurer", "ratios": {}}
    assert tn.price_ratios_payload(block("financial_other", {}), 1000.0, 100.0, {}) == {"family": "financial_other", "ratios": {}}


@pytest.mark.parametrize("family, figure, name, reason", [
    ("bank", "tce", "price_to_tbv", "non_positive_tce"), ("reit", "ffo_per_share", "price_to_ffo", "non_positive_ffo"),
    ("bdc", "nav_per_share", "price_to_nav", "non_positive_nav")])
def test_price_ratios_need_a_positive_denominator(family, figure, name, reason):
    figs = {figure: Figure(0.0)}
    out = tn.price_ratios_payload(block(family, figs), 1000.0, 100.0, {family: True})
    assert out["ratios"][name] == {"value": None, "reason": reason}


def test_price_ratio_takes_the_reason_of_a_null_denominator():
    figs = {"tce": Figure(None, "preferred_unknown")}
    out = tn.price_ratios_payload(block("bank", figs), 1000.0, 100.0, {"bank": True})
    assert out["ratios"]["price_to_tbv"] == {"value": None, "reason": "preferred_unknown"}


@pytest.fixture
def bank_block(monkeypatch):
    async def fake(ticker, cik, cf, family, as_of):
        return block("bank")                  # le bloc est fige ; la detection de la famille a ses propres tests
    monkeypatch.setattr(pipeline, "family_block", fake)


async def test_vm_financials_renders_the_financial_block_and_sections_select_it(googl_offline, dgs10, monkeypatch, bank_block):
    _with_sic(monkeypatch, "6022")
    f = (await call("vm_financials", {**ARGS, "years": 5})).structured_content
    assert f["financial"]["family"] == "bank" and f["financial"]["figures"]["tce"]["reason"] == "family_not_validated"
    only = (await call("vm_financials", {**ARGS, "years": 5, "sections": ["financial"]})).structured_content
    assert "financial" in only and "rows" not in only and "financial" not in only["sections_omitted"]
    without = (await call("vm_financials", {**ARGS, "years": 5, "sections": ["rows"]})).structured_content
    assert "financial" not in without and "financial" in without["sections_omitted"]
    d = (await call("vm_financials", {**ARGS, "years": 5, "response_format": "detailed"})).structured_content
    assert "financial" in d


async def test_vm_financials_shows_validated_values(googl_offline, dgs10, monkeypatch, bank_block):
    _with_sic(monkeypatch, "6022")
    monkeypatch.setitem(ff.FAMILY_VALIDATED, "bank", True)
    f = (await call("vm_financials", {**ARGS, "years": 5})).structured_content
    assert f["financial"]["validated"] is True and f["financial"]["figures"]["tce"] == {"value": 65.0, "reason": None}


async def test_vm_valuation_renders_price_ratios(googl_offline, dgs10, monkeypatch, bank_block):
    _with_sic(monkeypatch, "6022")
    monkeypatch.setitem(ff.FAMILY_VALIDATED, "bank", True)
    v = (await call("vm_valuation", {**ARGS, "market_cap": 1000.0})).structured_content
    assert v["financial"]["family"] == "bank"
    assert v["financial"]["ratios"]["price_to_tbv"]["value"] == pytest.approx(1000.0 / 65.0)


async def test_non_financial_responses_have_no_financial_key(googl_offline, dgs10, monkeypatch, bank_block):
    _with_sic(monkeypatch, "7370")
    f = (await call("vm_financials", {**ARGS, "years": 5})).structured_content
    v = (await call("vm_valuation", {**ARGS, "market_cap": 2.0e12})).structured_content
    assert "financial" not in f and "financial" not in v


async def test_a_failing_family_block_never_fails_the_tools(googl_offline, dgs10, monkeypatch):
    _with_sic(monkeypatch, "6022")

    async def boom(ticker, cik, cf, family, as_of):
        raise RuntimeError("block down")
    monkeypatch.setattr(pipeline, "family_block", boom)
    f = (await call("vm_financials", {**ARGS, "years": 5})).structured_content
    v = (await call("vm_valuation", {**ARGS, "market_cap": 2.0e12})).structured_content
    assert "financial" not in f and "financial" not in v and "financial_other" in f["warnings"]


@pytest.mark.parametrize("code", ["NO_ANNUAL_FINANCIALS", "UNSUPPORTED_FILER"])
async def test_a_bdc_without_annual_revenue_gets_the_financial_block_only(googl_offline, dgs10, monkeypatch, code):
    from value_machine.quant import parser_xbrl as px
    _with_sic(monkeypatch, "")                                              # SIC vide, comme ARCC
    monkeypatch.setattr(ff, "detect_family", lambda cf, sic, *, as_of: "bdc")

    async def no_revenue(*a, **k):
        raise px.XbrlError("no annual revenue", code=code)
    monkeypatch.setattr(pipeline, "company_report", no_revenue)

    async def bdc_block(ticker, cik, cf, family, as_of):
        return block("bdc", {"nav_per_share": Figure(19.5)})
    monkeypatch.setattr(pipeline, "family_block", bdc_block)
    f = (await call("vm_financials", {**ARGS, "years": 5})).structured_content
    assert f["rows"] == [] and f["reason"] == "no_annual_revenue" and f["warnings"] == ["financial_bdc"]
    assert f["financial"]["family"] == "bdc" and f["years_returned"] == 0


async def test_an_issuer_without_annual_revenue_and_without_family_keeps_the_error(googl_offline, dgs10, monkeypatch):
    from value_machine.quant import parser_xbrl as px
    _with_sic(monkeypatch, "7370")

    async def no_revenue(*a, **k):
        raise px.XbrlError("no annual revenue", code=px.NO_ANNUAL_FINANCIALS)
    monkeypatch.setattr(pipeline, "company_report", no_revenue)
    r = await call("vm_financials", {**ARGS, "years": 5})
    assert r.is_error


@pytest.mark.parametrize("family", ["bank", "insurer", "reit", "financial_other"])
async def test_only_a_bdc_gets_the_no_annual_revenue_answer(googl_offline, dgs10, monkeypatch, family):
    """S31.8 : seule une BDC remplace NO_ANNUAL_FINANCIALS ; une autre financiere (SPAC, banque) garde l'erreur et son message."""
    from value_machine.quant import parser_xbrl as px
    _with_sic(monkeypatch, "6770")
    monkeypatch.setattr(ff, "detect_family", lambda cf, sic, *, as_of: family)

    async def no_revenue(*a, **k):
        raise px.XbrlError("no annual revenue", code=px.NO_ANNUAL_FINANCIALS)
    monkeypatch.setattr(pipeline, "company_report", no_revenue)

    async def any_block(ticker, cik, cf, family, as_of):
        return block(family, {})
    monkeypatch.setattr(pipeline, "family_block", any_block)
    r = await call("vm_financials", {**ARGS, "years": 5})
    assert r.is_error


async def test_another_xbrl_error_is_never_replaced_by_a_financial_block(googl_offline, dgs10, monkeypatch, bank_block):
    from value_machine.quant import parser_xbrl as px
    _with_sic(monkeypatch, "6022")

    async def ifrs(*a, **k):
        raise px.XbrlError("ifrs issuer", code=px.OUT_OF_SCOPE)
    monkeypatch.setattr(pipeline, "company_report", ifrs)
    r = await call("vm_financials", {**ARGS, "years": 5})
    assert r.is_error
