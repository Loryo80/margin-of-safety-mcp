"""vm_financials : parametre ``sections`` et resume des scores (0.1.14), hors reseau.

Emetteurs reels charges par la fabrique issuer_offline (MSFT ; JPM, financiere).
"""
from __future__ import annotations

from typing import Any

import pytest
from mcp import Client
from mcp_helpers import call, err_payload

from value_machine.mcp import tools_numbers as tn
from value_machine.mcp.serialize import fit, json_text
from value_machine.mcp.server import build_server

BLOCKS = ("rows", "buffett", "flags", "quarterly", "capital_allocation", "trends", "scores")
DEFAULT_MAX_CHARS = 30_000


async def _tool(**args: Any) -> dict[str, Any]:
    r = await call("vm_financials", args)
    assert not r.is_error, r.content[0].text
    return r.structured_content


@pytest.fixture
def msft(issuer_offline):
    issuer_offline("MSFT")


async def test_default_gives_every_block_and_a_summary_of_the_scores(msft):
    s, full = await _tool(ticker="MSFT"), (await _tool(ticker="MSFT", sections=["scores"]))["scores"]
    assert set(BLOCKS) <= set(s) and "sections_omitted" not in s
    assert s["scores"]["detail"] == "summary" and full["detail"] == "full"
    assert len(s["scores"]["years"]) == len(full["years"]) == 10
    for short, y in zip(s["scores"]["years"], full["years"]):
        assert short == {
            "fiscal_year_end": y["fiscal_year_end"],
            "piotroski": {k: y["piotroski"][k] for k in ("score", "reason", "components_known")},
            "altman_z2": {k: y["altman_z2"][k] for k in ("score", "reason")},
            "beneish": {k: y["beneish"][k] for k in ("score", "reason", "components_known")}}
        assert len(y["piotroski"]["criteria"]) == 9 and len(y["beneish"]["indices"]) == 8 and "x4" in y["altman_z2"]
    references = {k: v for k, v in s["scores"].items() if k not in ("years", "detail")}
    assert references == {k: v for k, v in full.items() if k not in ("years", "detail")} and "beneish_reference" in references


async def test_default_stays_small(msft):
    r = await call("vm_financials", {"ticker": "MSFT"})
    # S44.5.4 : "sbc_method" des lignes concises (0.1.31), compte a part : sans cette exemption MSFT depasse de 117 caracteres
    sbc_method = sum(len(json_text({"sbc_method": row["sbc_method"]})) - 1 for row in r.structured_content["rows"])
    assert len(r.content[0].text) - sbc_method < DEFAULT_MAX_CHARS


@pytest.mark.parametrize("fmt", ["concise", "detailed"])
async def test_sections_keep_only_the_blocks_asked_and_name_the_others(msft, fmt):
    whole = await _tool(ticker="MSFT", response_format=fmt)
    some = await _tool(ticker="MSFT", response_format=fmt, sections=["flags", "rows"])
    assert some.pop("sections_omitted") == ["buffett", "quarterly", "capital_allocation", "trends", "scores", "financial"]
    assert some == {k: v for k, v in whole.items() if k not in BLOCKS or k in ("flags", "rows")}
    assert {"ticker", "name", "cik" if fmt == "concise" else "cik_padded", "source", "warnings", "history_gaps", "years_requested",
            "years_returned", "latest_10q", "latest_10q_reason", "history_note"} <= set(some)


async def test_detailed_keeps_the_full_scores(msft):
    d = await _tool(ticker="MSFT", response_format="detailed")
    assert d["scores"] == (await _tool(ticker="MSFT", sections=["scores"]))["scores"]


async def test_sections_are_read_leniently(msft):
    assert await _tool(ticker="MSFT", sections=[" Rows", "rows", "FLAGS "]) == await _tool(
        ticker="MSFT", sections=["rows", "flags"])
    for empty in ([], ["", "  "], None):
        assert await _tool(ticker="MSFT", sections=empty) == await _tool(ticker="MSFT")
    assert (await _tool(ticker="MSFT", sections=[*BLOCKS, "financial"]))["sections_omitted"] == []


async def test_unknown_section_is_refused_with_the_valid_names(msft):
    r = await call("vm_financials", {"ticker": "MSFT", "sections": ["rows", "balance"]})
    assert r.is_error
    error = err_payload(r)["error"]
    assert error["code"] == "INVALID_PARAMS" and "balance" in error["message"]
    assert all(b in error["message"] for b in BLOCKS)


async def test_economics_is_not_a_section(msft):
    """0.1.31 ne sert que des corrections : ni bloc ``economics`` ni sa raison d'omission."""
    for fmt in ("concise", "detailed"):
        assert not {"economics", "economics_omitted_reason"} & set(await _tool(ticker="MSFT", response_format=fmt))
    r = await call("vm_financials", {"ticker": "MSFT", "sections": ["economics"]})
    assert r.is_error and err_payload(r)["error"]["code"] == "INVALID_PARAMS"


async def test_financial_issuer_has_no_scores_in_either_form(issuer_offline):
    issuer_offline("JPM")
    for args in ({}, {"sections": ["scores"]}):
        s = (await _tool(ticker="JPM", **args))["scores"]
        assert s["years"] == [] and s["reason"] == "financial_issuer"


async def test_fallback_to_concise_keeps_the_sections_filter(msft, monkeypatch):
    concise = await _tool(ticker="MSFT", sections=["rows", "scores"])
    limit = len(json_text({**concise, "truncated": True}))
    monkeypatch.setattr(tn, "fit", lambda payload, **kw: fit(payload, **{**kw, "limit": limit}))
    got = await _tool(ticker="MSFT", sections=["rows", "scores"], response_format="detailed")
    assert got == {**concise, "truncated": True}


async def test_too_large_error_names_sections(msft, monkeypatch):
    monkeypatch.setattr(tn, "fit", lambda payload, **kw: fit(payload, **{**kw, "limit": 10}))
    for fmt in ("concise", "detailed"):
        r = await call("vm_financials", {"ticker": "MSFT", "response_format": fmt})
        assert r.is_error and "sections" in err_payload(r)["error"]["message"]


async def test_descriptions_fit_the_client_limit():
    """Claude Code coupe une aide chargee a la demande au-dela de 16 384 caracteres."""
    async with Client(build_server()) as c:
        for t in (await c.list_tools()).tools:
            assert len(t.description) <= 16_384, t.name


@pytest.mark.asyncio
async def test_descriptions_name_the_0121_additions():
    from mcp_helpers import full_spec
    tools = {name: await full_spec(name) for name in ("vm_financials", "vm_valuation")}
    for word in ("debt_note", "current_debt_disagrees", "current_debt_conflict", "current_debt_may_include_leases", "sector_unknown",
                 "current_debt_unproven", "finance_lease_location_unclear", "debt_leases_inside"):
        assert word in tools["vm_financials"], word
    for word in ("sector_unknown", "assumptions", "inputs"):
        assert word in tools["vm_valuation"], word


@pytest.mark.asyncio
async def test_descriptions_name_the_0123_additions():
    from mcp_helpers import full_spec
    tools = {name: await full_spec(name) for name in ("vm_financials", "vm_valuation")}
    for word in ("financial_bank", "financial_other", "family_not_validated"):
        assert word in tools["vm_financials"], word
    for word in ("financial_bank", "price_to_tbv", "price_to_ffo", "price_to_nav"):
        assert word in tools["vm_valuation"], word


@pytest.mark.asyncio
async def test_descriptions_name_the_0122_additions():
    from mcp_helpers import full_spec
    tools = {name: await full_spec(name) for name in ("vm_financials", "vm_valuation")}
    for word in ("non_operating_gap", "ttm_check"):
        assert word in tools["vm_financials"], word
    for word in ("cover_shares_basis", "sum_of_classes", "ttm_check", "ttm_differs_from_fiscal_year", "BRK-B"):
        assert word in tools["vm_valuation"], word
    # ordre documente : capex_surge, puis ttm_differs_from_fiscal_year, puis l'avertissement de cotation
    doc = tools["vm_valuation"]
    assert doc.index('"capex_surge"') < doc.index('"ttm_differs_from_fiscal_year"') < doc.index("the listing")


@pytest.mark.asyncio
async def test_valuation_description_says_what_a_non_confirming_sum_changes():
    """Revue finale 0.1.22 : une somme qui ne confirme pas leve quand meme le refus stale_shares de la 0.1.20 ; un document illisible le garde."""
    from mcp_helpers import full_spec
    doc = await full_spec("vm_valuation")
    assert "0.1.20 refused it" in doc and "over 20 s" in doc and "Up-C" in doc
