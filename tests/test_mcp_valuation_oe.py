"""vm_valuation : oe0 et ses derives null pour les financieres (0.1.31, S41.5), hors reseau."""
from __future__ import annotations

from datetime import date
from typing import Any

import pytest
from mcp_helpers import call

from value_machine import pipeline
from value_machine.providers.fred import service as fred
from value_machine.providers.sec_edgar import service

FIN = "financial_sector_out_of_model"
CAP = 3.0e12


async def _tool(name: str, **args: Any) -> dict[str, Any]:
    r = await call(name, args)
    assert not r.is_error, r.content[0].text
    return r.structured_content


def _sic(monkeypatch, sic: str) -> None:
    async def subs(cik_padded):
        return {"sic": sic, "exchanges": ["Nasdaq"], "filings": []}

    monkeypatch.setattr(service, "_submissions", subs)


@pytest.fixture
def msft(issuer_offline, monkeypatch):
    issuer_offline("MSFT")

    async def obs(series, t):
        return (4.0, date(2025, 6, 27))

    monkeypatch.setattr(fred, "observation_before", obs)


async def test_non_financial_headline_is_kept_without_normalized_figures(msft, monkeypatch):
    _sic(monkeypatch, "7372")
    s = await _tool("vm_valuation", ticker="MSFT", market_cap=CAP)
    r = await pipeline.valuation_report("MSFT", market_cap=CAP)
    assert not [k for k in s if k.startswith("oe_normalized")]
    assert s["oe0"] == {"value": r.oe0.value, "reason": None}
    assert s["oe_yield"]["value"] == r.oe_yield.value == r.oe0.value / CAP
    assert s["implied_growth"]["value"] == r.implied_growth.value is not None
    assert s["margin_of_safety"] == pytest.approx(1 - CAP / s["epv"]["equity"])


async def test_financial_oe0_is_always_null(msft, monkeypatch):
    r = await pipeline.valuation_report("MSFT", market_cap=CAP)
    last = r.company.rows[-1]
    assert r.oe0.value is not None and None not in (last["ocf"], last["capex"], last["sbc"])
    _sic(monkeypatch, "6153")
    s = await _tool("vm_valuation", ticker="MSFT", market_cap=CAP)
    assert s["oe0"] == {"value": None, "reason": FIN}
    assert s["oe_yield"] == {"value": None, "spread_vs_rf": None, "reason": FIN}
    assert s["implied_growth"] == {"value": None, "reason": FIN, "iterations": 0}
    assert s["oe0_vs_fcf_after_sbc"] == {"ratio": None, "reason": FIN}
    assert s["oe0_detail"].pop("reason") == FIN and set(s["oe0_detail"].values()) == {None}
    assert "oe0_above_fcf_after_sbc" not in s["warnings"]
    assert s["graham"]["pb"] is not None and s["capital_return"] is not None


async def test_financial_oe0_raises_no_oe0_warning(msft, monkeypatch):
    from value_machine.mcp import tools_numbers as tn
    seen = []
    monkeypatch.setattr(tn, "oe0_warnings", lambda oe0, fcf: seen.append(oe0) or [])
    _sic(monkeypatch, "6153")
    await _tool("vm_valuation", ticker="MSFT", market_cap=CAP)
    assert seen == [None]


async def test_valuation_description_says_oe0_is_null_for_financials():
    from mcp import Client

    from value_machine.mcp.server import build_server
    async with Client(build_server()) as c:
        d = next(t.description for t in (await c.list_tools()).tools if t.name == "vm_valuation")
    d = " ".join(d.split())
    assert "oe0 is null (financial_sector_out_of_model)" in d and "oe0, when null," not in d


async def test_financial_ttm_check_is_null_and_never_warns(msft, monkeypatch):
    """S45.6 : memes cles que pour les autres emetteurs, toutes null, sans ``ttm_differs_from_fiscal_year``."""
    from value_machine.mcp import tools_numbers as tn
    served = (await _tool("vm_valuation", ticker="MSFT", market_cap=CAP))["ttm_check"]
    monkeypatch.setattr(tn._quarterly, "ttm_differs", lambda *a: True)
    other = await _tool("vm_valuation", ticker="MSFT", market_cap=CAP)
    _sic(monkeypatch, "6153")
    s = await _tool("vm_valuation", ticker="MSFT", market_cap=CAP)
    assert other["ttm_check"]["differs"] is True and "ttm_differs_from_fiscal_year" in other["warnings"]
    assert list(s["ttm_check"]) == list(served) and s["ttm_check"].pop("reason") == FIN
    assert set(s["ttm_check"].values()) == {None} and "ttm_differs_from_fiscal_year" not in s["warnings"]
