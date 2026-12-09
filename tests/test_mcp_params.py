"""Garde `as_of` futur (correctif #3) : refus INVALID_PARAMS avant tout appel reseau."""
from __future__ import annotations

from datetime import date

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from mcp_helpers import call, err_payload

from value_machine import pipeline
from value_machine.mcp import params
from value_machine.providers.sec_edgar import report_text

TODAY = date(2026, 12, 8)
MESSAGE = "as_of must not be after today (2026-12-08), got '2026-12-09'."


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(params, "today", lambda: TODAY)


@pytest.fixture
def no_network(monkeypatch):
    async def boom(*a, **k):
        raise AssertionError("network/service call after a refused as_of")
    for mod, name in ((pipeline, "company_report"), (pipeline, "valuation_report"),
                      (report_text, "report_sections")):
        monkeypatch.setattr(mod, name, boom)


def test_as_of_today_accepted():
    assert params.as_of_date("2026-12-08") == TODAY
    assert params.as_of_date("2026-12-07") == date(2026, 12, 7)
    assert params.as_of_date(None) is None


def test_as_of_tomorrow_refused():
    with pytest.raises(ToolError) as exc:
        params.as_of_date("2026-12-09")
    assert "INVALID_PARAMS" in str(exc.value)
    assert MESSAGE in str(exc.value)


@pytest.mark.parametrize("tool, args", [
    ("vm_valuation", {"ticker": "GOOGL"}),
    ("vm_financials", {"ticker": "GOOGL"}),
    ("vm_passages", {"ticker": "GOOGL", "section": "1"}),
    ("vm_check_quote", {"ticker": "GOOGL", "section": "1",
                        "quote": "Our business model relies on advertising revenue."}),
])
async def test_future_as_of_refused_without_service_call(no_network, tool, args):
    r = await call(tool, {**args, "as_of": "2026-12-09"})
    assert r.is_error
    p = err_payload(r)["error"]
    assert p["code"] == "INVALID_PARAMS"
    assert p["message"] == MESSAGE
