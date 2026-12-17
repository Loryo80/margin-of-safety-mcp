"""Outil vm_screen (S51.1) : conditions F1 et mesures de prix sur une liste, sans verdict."""
import asyncio
import dataclasses
from datetime import date

import pytest
from mcp_helpers import call, err_payload

from value_machine.mcp import tools_numbers as tn
from value_machine.mcp import tools_screen as ts
from value_machine.providers.fred import service as fred
from value_machine.providers.prices import alpaca, pit
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode

AS_OF = "2025-06-30"
FORBIDDEN = {"pass", "passed", "passes", "verdict", "score", "rank", "conditions_met"}


@pytest.fixture
def offline(googl_offline, monkeypatch):
    async def obs(series, t):
        return (4.0, date(2025, 6, 27))

    async def bars(symbol, start, end):
        return [pit.Bar(date(2025, 6, 27), 175.0)]

    monkeypatch.setattr(fred, "observation_before", obs)
    monkeypatch.setattr(alpaca, "fetch_bars", bars)


def fake_payload(monkeypatch, bad=(), after=None):
    """Chaque ticker rend le calcul de GOOGL ; ``bad`` leve ; ``seen`` garde les tickers lus."""
    real, seen = tn.valuation_payload, []

    async def fake(ticker, t, market_cap=None, price=None):
        seen.append(ticker)
        if ticker in bad:
            raise EdgarError(ErrorCode.UNKNOWN_TICKER, f"no CIK for {ticker}")
        report, out = await real("GOOGL", t)
        if after:
            after()
        return dataclasses.replace(report, ticker=ticker), out

    monkeypatch.setattr(tn, "valuation_payload", fake)
    return seen


async def screen(tickers, **kw):
    r = await call("vm_screen", {"tickers": tickers, "as_of": AS_OF, **kw})
    assert not r.is_error, r.content[0].text
    return r.structured_content


def keys(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from keys(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from keys(v)


async def test_row_matches_the_two_tools(offline):
    val = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": AS_OF})).structured_content
    fin = (await call("vm_financials", {"ticker": "GOOGL", "as_of": AS_OF})).structured_content
    s = await screen(["GOOGL"])
    assert s["filters"] == "F1" and s["as_of"] == AS_OF and "No overall verdict" in s["note"]
    [row] = s["rows"]
    c = {x["id"]: x for x in row["conditions"]}
    assert row["ticker"] == "GOOGL" and row["sic"] == "7370" and len(c) == 8
    assert c["F1.2"]["value"] == val["market_cap"]
    assert c["F1.3"]["value"] == sum(1 for r in fin["rows"] if (r["net_income"] or 0) > 0)
    assert c["F1.4"]["value"] == fin["buffett"]["roic_total"]["median"]
    assert c["F1.5"]["value"] == val["oe0"]["value"]
    status = {f["name"]: f["status"] for f in fin["flags"]["flags"]}
    for ident in ("F1.6", "F1.7", "F1.8"):
        expected = {"clear": True, "raised": False, "unknown": None}[status[c[ident]["name"]]]
        assert c[ident]["result"] is expected
    p = row["price"]
    assert p["market_cap"] == val["market_cap"] and p["margin_of_safety"] == val["margin_of_safety"]
    assert p["oe_yield"] == val["oe_yield"]["value"] and p["rf"] == val["rf"]
    assert p["implied_growth"] == val["implied_growth"]["value"]
    assert p["revenue_cagr"] == fin["trends"]["revenue_cagr"]["value"]
    assert set(val["warnings"]) | set(fin["warnings"]) <= set(row["warnings"])
    assert len(row["warnings"]) == len(set(row["warnings"]))


async def test_no_verdict(offline):
    assert not FORBIDDEN & set(keys(await screen(["GOOGL"])))


async def test_rows_are_alphabetical_and_unique(offline, monkeypatch):
    seen = fake_payload(monkeypatch)
    s = await screen(["msft", "AAPL", " MSFT ", "brk.b", "BRK-B"])
    assert [r["ticker"] for r in s["rows"]] == ["AAPL", "BRK-B", "MSFT"] == seen


async def test_one_bad_ticker_keeps_the_others(offline, monkeypatch):
    fake_payload(monkeypatch, bad={"ZZZZ"})
    s = await screen(["ZZZZ", "AAPL"])
    good, bad = s["rows"]
    assert good["ticker"] == "AAPL" and len(good["conditions"]) == 8
    assert bad == {"ticker": "ZZZZ", "error": bad["error"]} and bad["error"]["code"] == "UNKNOWN_TICKER"


async def test_budget_spent_gives_retryable_rows(offline, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(ts, "clock", lambda: now[0])
    seen = fake_payload(monkeypatch, after=lambda: now.__setitem__(0, ts.BUDGET_S + 1))
    s = await screen(["AAPL", "KO", "MSFT", "PEP", "WMT"])
    assert seen == ["AAPL", "KO", "MSFT"] and all("conditions" in r for r in s["rows"][:3])
    assert [r["ticker"] for r in s["rows"][3:]] == ["PEP", "WMT"]
    for row in s["rows"][3:]:
        assert row["error"]["code"] == "TIME_BUDGET" and row["error"]["retryable"] is True


async def test_a_stalled_company_does_not_lose_the_others(monkeypatch):
    async def row(ticker, t):
        if ticker == "KO":
            await asyncio.sleep(30)
        return {"ticker": ticker}
    monkeypatch.setattr(ts, "_row", row)
    monkeypatch.setattr(ts, "BUDGET_S", 0.1)
    a, ko, m = (await asyncio.wait_for(screen(["AAPL", "KO", "MSFT"]), 5))["rows"]
    assert a == {"ticker": "AAPL"} and m == {"ticker": "MSFT"}
    assert ko["error"]["code"] == "TIME_BUDGET" and ko["error"]["retryable"] is True


async def test_three_companies_at_a_time_and_rows_stay_in_order(monkeypatch):
    live, peak = set(), []

    async def row(ticker, t):
        live.add(ticker)
        peak.append(len(live))
        await asyncio.sleep(0.03 if ticker == "AAPL" else 0.001)      # la premiere finit la derniere
        live.remove(ticker)
        return {"ticker": ticker}
    monkeypatch.setattr(ts, "_row", row)
    names = [f"T{i}" for i in range(9)]
    s = await screen([*names, "AAPL"])
    assert max(peak) == 3 and [r["ticker"] for r in s["rows"]] == ["AAPL", *names]


async def test_without_price_keys(googl_offline, monkeypatch):
    async def obs(series, t):
        return (4.0, date(2025, 6, 27))

    monkeypatch.setattr(fred, "observation_before", obs)
    for n in ("ALPACA_API_KEY", "ALPACA_SECRET_KEY"):
        monkeypatch.delenv(n, raising=False)
    [row] = (await screen(["GOOGL"]))["rows"]
    c = {x["id"]: x for x in row["conditions"]}
    assert c["F1.2"]["result"] is None and c["F1.2"]["reason"] == "missing_price_credentials"
    assert c["F1.3"]["result"] is not None
    assert row["price"]["market_cap"] is None and row["price"]["market_cap_reason"] == "missing_price_credentials"


@pytest.mark.parametrize("tickers", [[], [f"T{i}" for i in range(11)], [" "]])
async def test_bad_lists_are_invalid_params(tickers):
    r = await call("vm_screen", {"tickers": tickers})
    assert r.is_error and err_payload(r)["error"]["code"] == "INVALID_PARAMS"
