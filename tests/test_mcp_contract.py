"""Contrat du serveur MCP : outils, prompts et ressources exposes ; aucune fuite d'identifiant.

Les tests anti-fuite posent des valeurs factices reconnaissables pour les quatre identifiants,
appellent chaque outil avec des arguments valides (services remplaces hors ligne) et verifient
qu'aucune reponse ni erreur ne contient une de ces valeurs.
"""
from __future__ import annotations

import json
from datetime import date

import pytest
from mcp import Client
from mcp_helpers import call, install_annual_index

from value_machine import __version__, credentials
from value_machine.mcp.serialize import json_text
from value_machine.mcp.server import build_server
from value_machine.providers.fred import service as fred
from value_machine.providers.fred.errors import ErrorCode as FredErrorCode
from value_machine.providers.fred.errors import FredError
from value_machine.providers.prices import alpaca, pit
from value_machine.providers.sec_edgar import report_text, sections, service
from value_machine.store import fsds

EXPECTED_TOOLS = {"vm_company", "vm_financials", "vm_valuation", "vm_filings", "vm_insiders",
                  "vm_holdings_13f", "vm_passages", "vm_check_quote", "vm_macro", "vm_selftest",
                  "vm_version", "vm_guide", "vm_screen", "vm_company_sheet", "vm_prefilter"}

FAKE_SECRETS = {
    "SEC_USER_AGENT": "Leakcheck Research ua-SECRET-4711@example.invalid",
    "FRED_API_KEY": "fred-SECRET-0815",
    "ALPACA_API_KEY": "alpaca-key-SECRET-2323",
    "ALPACA_SECRET_KEY": "alpaca-sec-SECRET-4242",
}


# ------------------------------------------------------------------ contrat

async def test_contract():
    async with Client(build_server()) as c:
        names = {t.name for t in (await c.list_tools()).tools}
        assert names == EXPECTED_TOOLS
        prompts = {p.name for p in (await c.list_prompts()).prompts}
        assert prompts == {"buffett_review"}
        resources = {str(r.uri) for r in (await c.list_resources()).resources}
        assert resources == {"vm://grid"}


async def test_every_tool_has_structured_output_and_description():
    async with Client(build_server()) as c:
        tools = (await c.list_tools()).tools
    for t in tools:
        assert t.description and t.description.strip(), t.name
        assert t.output_schema is not None, t.name


async def test_every_tool_says_it_is_read_only_and_has_a_title():
    async with Client(build_server()) as c:
        tools = (await c.list_tools()).tools
    for t in tools:
        hints = t.annotations
        assert hints is not None and hints.read_only_hint is True and hints.destructive_hint is False, t.name
        assert hints.idempotent_hint is True, t.name
        assert hints.open_world_hint is (t.name not in ("vm_version", "vm_guide")), t.name
    titles = [t.title for t in tools]
    assert all(titles) and len(set(titles)) == len(tools)


async def test_every_parameter_is_described():
    async with Client(build_server()) as c:
        tools = (await c.list_tools()).tools
    missing = [f"{t.name}.{k}" for t in tools for k, v in t.input_schema.get("properties", {}).items()
               if not v.get("description")]
    assert missing == []


# ------------------------------------------------------------------ anti-fuite

async def test_secret_never_in_error(monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", "fred-SECRET-987")

    async def leaky(groups):
        raise FredError(FredErrorCode.UPSTREAM_ERROR,
                        "GET https://api.stlouisfed.org/fred/series/observations"
                        "?series_id=DGS10&api_key=fred-SECRET-987 -> HTTP 500")
    monkeypatch.setattr(fred, "snapshot", leaky)
    r = await call("vm_macro")
    assert r.is_error and "fred-SECRET-987" not in r.content[0].text
    assert "[redacted]" in r.content[0].text


def _cut(section: str, text: str) -> sections.Cut:
    return sections.Cut(section, section, 0, len(text), text, None)


@pytest.fixture
def services_offline(monkeypatch, googl_offline):
    """Chaque service appele par un outil, remplace hors ligne (donnees banales, sans identifiant).
    Les sondes de vm_selftest, elles, echouent ou repondent avec les identifiants dans le texte :
    le masquage doit les retirer."""
    async def profile(ticker):
        return {"ticker": "GOOGL", "cik": 1652044, "name": "Alphabet Inc.", "last_10k": None,
                "last_10k_reason": "no_10k_in_recent_filings", "last_annual_filing": None,
                "last_annual_filing_reason": "no_annual_report_in_recent_filings"}

    async def listing(*args, **kwargs):
        return {"ticker": "GOOGL", "rows": [], "truncated": False}

    async def snapshot(groups):
        return {"groups": {g: [] for g in groups}, "series_failed": [], "series_failed_count": 0}

    async def obs(series, t):
        return (4.0, date(2025, 6, 27))

    async def bars(symbol, start, end):
        return [pit.Bar(date(2025, 6, 27), 175.0)]

    text = "Our business model relies on advertising revenue earned across many markets. " * 50
    doc = report_text.SourceDoc("10-K", "0001652044-26-000002", date(2026, 2, 4), "a.htm",
                                "https://www.sec.gov/Archives/edgar/data/1652044/x/a.htm")

    async def report_sections(ticker, as_of, items=("1", "1A", "7"), with_proxy=True):
        return report_text.ReportSections("GOOGL", 1652044, "Alphabet Inc.", doc, None,
                                          "no_proxy_after_10k", {k: _cut(k, text) for k in items})

    async def sec_selftest():
        return {"probed": "GET company_tickers.json -> 200",
                "user_agent": credentials.lookup("SEC_USER_AGENT")}

    async def fred_selftest():
        raise FredError(FredErrorCode.INVALID_CREDENTIALS,
                        f"key rejected: api_key={credentials.lookup('FRED_API_KEY')}")

    async def alpaca_probe(symbol, start, end):
        raise RuntimeError(f"401 for key {credentials.lookup('ALPACA_API_KEY')} / "
                           f"{credentials.lookup('ALPACA_SECRET_KEY')}")

    monkeypatch.setattr(service, "company_profile", profile)
    for name in ("filings", "insider_transactions", "institution_holdings"):
        monkeypatch.setattr(service, name, listing)
    monkeypatch.setattr(fred, "snapshot", snapshot)
    monkeypatch.setattr(fred, "observation_before", obs)
    monkeypatch.setattr(alpaca, "fetch_bars", bars)
    monkeypatch.setattr(report_text, "report_sections", report_sections)
    monkeypatch.setattr(service, "selftest", sec_selftest)
    monkeypatch.setattr(fred, "selftest", fred_selftest)
    install_annual_index(monkeypatch)                  # vm_company_sheet : index des depots annuels hors reseau

    async def recorded(year, quarter):                 # vm_prefilter : trimestres FSDS deja lus (base vide)
        return True

    async def ticker_map():
        return {"GOOGL": {"cik": 1652044, "name": "Alphabet Inc."}}
    monkeypatch.setattr(fsds, "is_recorded", recorded)
    monkeypatch.setattr(service, "_ticker_map", ticker_map)
    return alpaca_probe


TOOL_CALLS: dict[str, dict] = {
    "vm_version": {},
    "vm_guide": {},
    "vm_company": {"ticker": "GOOGL"},
    "vm_financials": {"ticker": "GOOGL", "as_of": "2025-06-30", "years": 5},
    "vm_valuation": {"ticker": "GOOGL", "as_of": "2025-06-30"},
    "vm_filings": {"ticker": "GOOGL"},
    "vm_insiders": {"ticker": "GOOGL"},
    "vm_holdings_13f": {"cik": "1067983"},
    "vm_macro": {},
    "vm_passages": {"ticker": "GOOGL", "section": "1"},
    "vm_check_quote": {"ticker": "GOOGL", "section": "1",
                       "quote": "Our business model relies on advertising revenue earned across many markets."},
    "vm_screen": {"tickers": ["GOOGL"], "as_of": "2025-06-30"},
    "vm_company_sheet": {"tickers": ["GOOGL"], "as_of": "2025-06-30"},
    "vm_prefilter": {"tickers": ["GOOGL"], "as_of": "2025-06-30", "min_revenue_usd": 1e9, "min_growth_pct": 5.0},
    "vm_selftest": {},
}


def test_leak_check_covers_every_tool():
    assert set(TOOL_CALLS) == EXPECTED_TOOLS


async def test_no_tool_output_contains_secrets(monkeypatch, services_offline):
    async def selftest_bars(symbol, start, end):      # vm_selftest seulement : sonde qui echoue
        return await services_offline(symbol, start, end)

    def text_of(r) -> str:
        return " ".join(getattr(b, "text", "") for b in r.content) + json.dumps(r.structured_content)

    outputs: dict[str, str] = {}
    with credentials.use(FAKE_SECRETS):
        async with Client(build_server()) as c:
            for name, args in TOOL_CALLS.items():
                if name == "vm_selftest":
                    continue
                r = await c.call_tool(name, args)
                assert not r.is_error, (name, r.content[0].text)
                outputs[name] = text_of(r)
            # vm_selftest en dernier : sa sonde Alpaca echoue (vm_valuation a besoin de barres).
            monkeypatch.setattr(alpaca, "fetch_bars", selftest_bars)
            r = await c.call_tool("vm_selftest", TOOL_CALLS["vm_selftest"])
            assert not r.is_error, r.content[0].text
            outputs["vm_selftest"] = text_of(r)
    for name, text in outputs.items():
        for secret in FAKE_SECRETS.values():
            assert secret not in text, (name, secret)
    # Les sondes ont bien porte les identifiants jusqu'au masquage.
    assert "[redacted]" in outputs["vm_selftest"]


async def test_no_tool_error_contains_secrets(monkeypatch, services_offline):
    async def leaky(*args, **kwargs):
        raise FredError(FredErrorCode.UPSTREAM_ERROR,
                        "failed: " + " ".join(FAKE_SECRETS.values()))
    for name in ("company_profile", "filings", "insider_transactions", "institution_holdings"):
        monkeypatch.setattr(service, name, leaky)
    monkeypatch.setattr(fred, "snapshot", leaky)
    monkeypatch.setattr(report_text, "report_sections", leaky)
    with credentials.use(FAKE_SECRETS):
        async with Client(build_server()) as c:
            for name in ("vm_company", "vm_filings", "vm_insiders", "vm_holdings_13f", "vm_macro",
                         "vm_passages", "vm_check_quote"):
                r = await c.call_tool(name, TOOL_CALLS[name])
                assert r.is_error, name
                for secret in FAKE_SECRETS.values():
                    assert secret not in r.content[0].text, (name, secret)


async def test_vm_passages_description_states_proxy_rule():
    async with Client(build_server()) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
    assert ("first DEF 14A proxy filed after that 10-K and on or before as_of"
            in " ".join(tools["vm_passages"].description.split()))


async def _descriptions() -> dict[str, str]:
    async with Client(build_server()) as c:
        return {t.name: " ".join(t.description.split()) for t in (await c.list_tools()).tools}


async def test_vm_passages_description_states_word_boundary_pages():
    d = (await _descriptions())["vm_passages"]
    assert "Pages of about 40,000 characters, cut at a word boundary" in d


async def test_vm_holdings_13f_description_states_changes_rule():
    d = (await _descriptions())["vm_holdings_13f"]
    assert "changes compares the two most recent quarters" in d
    assert "Amendments (13F-HR/A) are merged" in d


async def test_vm_macro_description_states_default_groups_and_no_point_in_time():
    d = (await _descriptions())["vm_macro"]
    assert "groups empty or omitted = the three public groups (rates, inflation, employment)" in d
    assert "No as_of: FRED serves revised data, so these figures are not point in time." in d


async def test_vm_macro_description_states_span_fields():
    d = (await _descriptions())["vm_macro"]
    assert "span_mismatch: true when the dates actually compared are more than 7 days off" in d
    assert "actual_span_days" in d


async def test_vm_valuation_description_states_up_to_10_years_and_warning_scope():
    from mcp_helpers import full_spec
    d = await full_spec("vm_valuation")
    assert "over up to 10 fiscal years ending that year" in d
    assert "only when you gave market_cap or price" in d and "never for Alpaca prices" in d
    assert "on the last 10-K's share basis" in d


# ------------------------------------------------------------------ forme des reponses (0.1.14)

async def test_every_tool_text_is_the_compact_structured_output(services_offline):
    with credentials.use(FAKE_SECRETS):
        async with Client(build_server()) as c:
            for name, args in TOOL_CALLS.items():
                r = await c.call_tool(name, args)
                assert not r.is_error, (name, r.content[0].text)
                assert len(r.content) == 1 and r.structured_content, name
                assert r.content[0].text == json_text(r.structured_content), name


async def test_server_announces_its_version():
    async with Client(build_server()) as c:
        assert c.server_info.version == __version__
