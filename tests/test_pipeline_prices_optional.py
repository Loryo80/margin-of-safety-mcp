"""valuation_report sans cle de prix : option explicite, defaut inchange (CLI)."""
from __future__ import annotations

import json
from datetime import date

import pytest

from value_machine import pipeline
from value_machine.mcp.serialize import to_jsonable
from value_machine.providers.fred import service as fred
from value_machine.providers.prices import alpaca


@pytest.fixture
def no_price_keys(monkeypatch, googl_offline):
    for n in ("ALPACA_API_KEY", "ALPACA_SECRET_KEY"):
        monkeypatch.delenv(n, raising=False)

    async def no_keys(*a, **k):
        raise alpaca.PriceAuthError("ALPACA_API_KEY / ALPACA_SECRET_KEY are not set")

    async def dgs10(series, t):
        return (4.0, date(2025, 6, 27))

    monkeypatch.setattr(alpaca, "fetch_bars", no_keys)
    monkeypatch.setattr(fred, "observation_before", dgs10)


async def test_valuation_without_price_keys(no_price_keys):
    r = await pipeline.valuation_report("GOOGL", as_of=date(2025, 6, 30), missing_prices_ok=True)
    assert r.market_cap is None and r.market_cap_reason == "missing_price_credentials"
    assert r.raw_close is None and r.price_day is None and r.market_cap_source == "none"
    assert r.epv.equity is not None            # l'EPV ne depend pas du prix
    assert r.oe_yield.value is None and r.implied_growth.value is None
    json.dumps(to_jsonable(r), allow_nan=False)


async def test_valuation_default_still_raises(no_price_keys):
    with pytest.raises(alpaca.PriceAuthError):
        await pipeline.valuation_report("GOOGL", as_of=date(2025, 6, 30))


async def test_refused_keys_are_not_reported_as_missing(no_price_keys, monkeypatch):
    """Cles posees mais refusees (revoquees, autre compte, hors abonnement) : autre raison."""
    monkeypatch.setenv("ALPACA_API_KEY", "key-refused-1")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "secret-refused-1")

    async def refused(*a, **k):
        raise alpaca.PriceAuthError("Alpaca refused the credentials (HTTP 401)")
    monkeypatch.setattr(alpaca, "fetch_bars", refused)
    r = await pipeline.valuation_report("GOOGL", as_of=date(2025, 6, 30), missing_prices_ok=True)
    assert r.market_cap is None and r.market_cap_reason == "price_credentials_refused"
    assert r.market_cap_source == "none" and r.epv.equity is not None


async def test_one_key_only_is_still_missing(no_price_keys, monkeypatch):
    monkeypatch.setenv("ALPACA_API_KEY", "key-alone-1")
    r = await pipeline.valuation_report("GOOGL", as_of=date(2025, 6, 30), missing_prices_ok=True)
    assert r.market_cap_reason == "missing_price_credentials"
