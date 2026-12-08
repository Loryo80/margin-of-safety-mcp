"""Fusion Alpaca : barres brutes + splits + dividendes -> pit.Bar, controle croise des splits."""
from __future__ import annotations

from datetime import date

import pytest

from value_machine.providers.prices import alpaca
from value_machine.providers.prices.pit import PriceError

BARS = [{"t": "2022-07-14T04:00:00Z", "c": 2207.35}, {"t": "2022-07-15T04:00:00Z", "c": 2235.55},
        {"t": "2022-07-18T04:00:00Z", "c": 109.03}, {"t": "2022-07-19T04:00:00Z", "c": 113.81}]


def ca(**kinds):
    return {k: v for k, v in kinds.items()}


def test_googl_20_for_1_split_lands_on_the_ex_date():
    bars = alpaca.merge(BARS, ca(forward_splits=[
        {"symbol": "GOOGL", "ex_date": "2022-07-18", "new_rate": 20, "old_rate": 1},
        {"symbol": "AAPL", "ex_date": "2022-07-18", "new_rate": 4, "old_rate": 1}]), "GOOGL")
    assert [b.split_ratio for b in bars] == [1.0, 1.0, 20.0, 1.0]
    assert bars[2].raw_close == 109.03


def test_reverse_split_and_events_on_a_day_without_bar():
    raw = [{"t": "2024-01-05", "c": 1.0}, {"t": "2024-01-08", "c": 10.0}, {"t": "2024-01-09", "c": 10.0}]
    bars = alpaca.merge(raw, ca(reverse_splits=[{"symbol": "X", "ex_date": "2024-01-06", "new_rate": 1, "old_rate": 10}],
                                cash_dividends=[{"symbol": "X", "ex_date": "2024-01-09", "rate": 0.25},
                                                {"symbol": "X", "ex_date": "2023-12-01", "rate": 9.0}]), "X")
    assert [b.split_ratio for b in bars] == [1.0, pytest.approx(0.1), 1.0]     # samedi -> lundi
    assert [b.dividend for b in bars] == [0.0, 0.0, 0.25]                       # avant la fenetre : ignore


def test_a_split_invisible_in_raw_prices_is_an_error():
    with pytest.raises(PriceError, match="invisible"):
        alpaca.merge(BARS, ca(forward_splits=[{"symbol": "GOOGL", "ex_date": "2022-07-15",
                                               "new_rate": 20, "old_rate": 1}]), "GOOGL")


def test_unreadable_bar_is_an_error():
    with pytest.raises(PriceError):
        alpaca.merge([{"t": "2022-07-14", "c": None}], {}, "X")


def test_missing_credentials(monkeypatch):
    monkeypatch.delenv(alpaca.KEY_ENV, raising=False)
    with pytest.raises(alpaca.PriceAuthError):
        alpaca.credentials()


def test_cache_is_reused_for_a_closed_window(tmp_path, monkeypatch):
    monkeypatch.setenv("VALUE_MACHINE_CACHE", str(tmp_path))
    calls = []

    async def fake_paged(client, path, params, key):
        calls.append(path)
        return BARS if key == "bars" else {}

    monkeypatch.setattr(alpaca, "_paged", fake_paged)
    monkeypatch.setenv(alpaca.KEY_ENV, "k")
    monkeypatch.setenv(alpaca.SECRET_ENV, "s")
    import asyncio
    args = ("GOOGL", date(2022, 7, 14), date(2022, 7, 19))
    a = asyncio.run(alpaca.fetch_bars(*args, today=date(2026, 12, 7)))
    b = asyncio.run(alpaca.fetch_bars(*args, today=date(2026, 12, 8)))
    assert a == b and len(calls) == 2                                   # 1 seul telechargement


def test_window_is_capped_to_closed_sessions(tmp_path, monkeypatch):
    """T = aujourd'hui : jamais la seance en cours (inconnue a T, et SIP recent refuse)."""
    monkeypatch.setenv("VALUE_MACHINE_CACHE", str(tmp_path))
    seen = []

    async def fake_paged(client, path, params, key):
        seen.append(params["end"])
        return [] if key == "bars" else {}

    monkeypatch.setattr(alpaca, "_paged", fake_paged)
    monkeypatch.setenv(alpaca.KEY_ENV, "k")
    monkeypatch.setenv(alpaca.SECRET_ENV, "s")
    import asyncio
    asyncio.run(alpaca.fetch_bars("X", date(2026, 12, 1), date(2026, 12, 7), today=date(2026, 12, 7)))
    assert seen == ["2026-12-06", "2026-12-06"]
    assert asyncio.run(alpaca.fetch_bars("X", date(2026, 12, 7), date(2026, 12, 7), today=date(2026, 12, 7))) == []
