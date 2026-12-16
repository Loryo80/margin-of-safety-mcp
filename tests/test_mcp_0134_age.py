"""REGISTER S48.3 : avertissement ``stale_annual_figures`` sur la seule date (> 550 jours) ; S48.2 : ``net_income`` defini."""
from __future__ import annotations

from datetime import date, timedelta

import pytest
from mcp_helpers import call

from value_machine.mcp import guide, tools_numbers
from value_machine.providers.fred import service as fred
from value_machine.quant import normalizer as nz

END = date(2024, 12, 31)
WARNING = "stale_annual_figures"


@pytest.fixture(autouse=True)
def dgs10(monkeypatch):
    async def obs(series_id, on, max_age_days=7):
        return 4.0, date(2025, 6, 27)

    monkeypatch.setattr(fred, "observation_before", obs)


@pytest.mark.parametrize("days, expected", [(0, []), (550, []), (551, [WARNING]), (5000, [WARNING])])
def test_age_alone_decides(days, expected):
    assert tools_numbers.stale_warnings(END, END + timedelta(days=days)) == expected


def test_without_as_of_the_reference_is_today(monkeypatch):
    monkeypatch.setattr(tools_numbers, "_today", lambda: END + timedelta(days=551))
    assert tools_numbers.stale_warnings(END, None) == [WARNING]
    monkeypatch.setattr(tools_numbers, "_today", lambda: END + timedelta(days=550))
    assert tools_numbers.stale_warnings(END, None) == []


def test_no_fiscal_year_no_warning():
    assert tools_numbers.stale_warnings(None, END) == []


@pytest.mark.parametrize("tool, args", [
    ("vm_financials", {}), ("vm_financials", {"response_format": "detailed"}), ("vm_valuation", {"market_cap": 1e12}),
])
@pytest.mark.parametrize("today, shown", [(date(2026, 12, 16), False), (date(2100, 1, 1), True)])
async def test_tools_carry_the_warning(issuer_offline, monkeypatch, tool, args, today, shown):
    issuer_offline("MSFT")
    monkeypatch.setattr(tools_numbers, "_today", lambda: today)
    reply = await call(tool, {"ticker": "MSFT", **args})
    assert not reply.is_error, reply.content[0].text
    assert (WARNING in reply.structured_content["warnings"]) is shown


@pytest.mark.parametrize("topic", ["financials.warnings_and_history", "valuation.warnings"])
def test_guide_documents_the_warning(topic):
    text = guide._BY_NAME[topic].text
    assert WARNING in text and "550" in text


def test_guide_defines_net_income_as_read():
    text = guide.normalize(guide._BY_NAME["financials.rows"].text)
    assert nz.NET_INCOME_CHAIN == ["NetIncomeLossAvailableToCommonStockholdersDiluted", "NetIncomeLoss"]
    assert "net_income is the income available to common stockholders (diluted)" in text
    assert "else NetIncomeLoss" in text and "ProfitLoss less the noncontrolling share" in text
    assert "read from the first two tags" in guide.normalize(guide._BY_NAME["financials.quarterly"].text)
