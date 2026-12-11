"""valuation_report avec une capitalisation ou un cours fourni (Alpaca lu pour les seuls splits en mode price) et garde split."""
from __future__ import annotations

import asyncio
import dataclasses
import math
from datetime import date, timedelta

import pytest

from value_machine import pipeline
from value_machine.providers.fred import service as fred
from value_machine.providers.prices import alpaca, pit
from value_machine.quant import parser_xbrl as px

T = date(2025, 6, 30)
DEI = ("dei", "EntityCommonStockSharesOutstanding")


@pytest.fixture
def no_alpaca(monkeypatch, googl_offline):
    async def forbidden(*a, **k):
        raise AssertionError("Alpaca must not be called when a value is given")

    async def dgs10(series, t):
        return (4.0, date(2025, 6, 27))

    monkeypatch.setattr(alpaca, "fetch_bars", forbidden)
    monkeypatch.setattr(fred, "observation_before", dgs10)


@pytest.fixture
def bars(monkeypatch, googl_offline):
    """Cours Alpaca fournis par le test (DGS10 fige). ``bars(serie)`` pose la serie ; une exception
    posee est levee par ``fetch_bars``. Sans appel : serie sans split qui couvre [depot - 10 j, T]."""
    state: dict = {"series": None}
    calls: list = []

    async def fetch(symbol, start, end):
        calls.append((symbol, start, end))
        series = state["series"]
        if isinstance(series, BaseException):
            raise series
        if series is None:
            return [pit.Bar(start, 100.0), pit.Bar(end, 100.0)]
        return list(series)

    async def dgs10(series, t):
        return (4.0, date(2025, 6, 27))

    def setter(series):
        state["series"] = series

    setter.calls = calls                      # appels (symbole, debut, fin) a ``fetch_bars``
    monkeypatch.setattr(alpaca, "fetch_bars", fetch)
    monkeypatch.setattr(fred, "observation_before", dgs10)
    return setter


def _dei(value: float, filed: date, form: str = "10-Q", accession: str | None = None) -> px.Fact:
    return px.Fact(tag=DEI[1], unit="shares", value=value, start=None, end=filed - timedelta(days=5),
                   filed=filed, form=form, accession=accession or f"acc-{filed.isoformat()}",
                   fiscal_year=None, fiscal_period=None)


async def _with_dei(monkeypatch, entries) -> float:
    """Ajoute des faits dei aux companyfacts GOOGL ; ``entries(S)`` recoit les actions du rapport."""
    base = await pipeline.company_facts("0001652044")
    report_shares = (await pipeline.company_report("GOOGL", as_of=T)).rows[-1].shares.value
    facts = dict(base.facts)
    facts[DEI] = {"shares": tuple(entries(report_shares))}
    cf = dataclasses.replace(base, facts=facts)

    async def patched(cik):
        return cf
    monkeypatch.setattr(pipeline, "company_facts", patched)
    return report_shares


async def test_valuation_user_market_cap_skips_alpaca(no_alpaca):
    r = await pipeline.valuation_report("GOOGL", as_of=T, market_cap=2.0e12)
    assert r.market_cap == 2.0e12 and r.market_cap_source == "user_market_cap"
    assert r.market_cap_reason is None
    assert r.price_day is None and r.raw_close is None and r.split_factor is None
    assert r.oe0.value is not None and r.rf is not None
    assert r.oe_yield.value is not None and r.implied_growth.value is not None


async def test_valuation_user_price_uses_latest_dei_shares(bars, monkeypatch):
    s = await _with_dei(monkeypatch, lambda s: [
        _dei(s * 0.99, date(2025, 2, 5), form="10-K"),
        _dei(s * 1.02, date(2025, 4, 25)),
    ])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap_source == "user_price" and r.market_cap_reason is None
    assert r.cover_shares == pytest.approx(s * 1.02) and r.cover_shares_filed == date(2025, 4, 25)
    assert r.shares == pytest.approx(s) and r.market_cap == pytest.approx(170.0 * s)
    assert r.price_day is None and r.raw_close is None and r.split_factor == 1.0


async def test_valuation_user_price_split_guard(bars, monkeypatch):
    s = await _with_dei(monkeypatch, lambda s: [_dei(s * 20, date(2025, 4, 25))])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap is None and r.market_cap_reason == "possible_split_use_market_cap"
    assert r.cover_shares == pytest.approx(s * 20) and r.cover_shares_filed == date(2025, 4, 25)
    assert r.oe_yield.value is None and r.implied_growth.value is None


async def test_valuation_user_price_split_guard_reverse(bars, monkeypatch):
    await _with_dei(monkeypatch, lambda s: [_dei(s / 10, date(2025, 4, 25))])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap is None and r.market_cap_reason == "possible_split_use_market_cap"


def test_split_guard_ratio_frozen():
    assert pipeline.SPLIT_GUARD_RATIO == 1.2          # REGISTER "garde de split du mode price (1,2)"
    assert pipeline.COVER_MAX_AGE_DAYS == 120


@pytest.mark.parametrize("factor", [1.2, 1 / 1.2, 1.25, 4 / 3, 1.5])
async def test_valuation_user_price_split_guard_boundary(bars, monkeypatch, factor):
    # 6:5 (exactement 1,2), 5:4, 4:3, 3:2 et regroupement 5:6 : refuses
    await _with_dei(monkeypatch, lambda s: [_dei(s * factor, date(2025, 4, 25))])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap is None and r.market_cap_reason == "possible_split_use_market_cap"


async def test_valuation_user_price_just_under_guard_passes(bars, monkeypatch):
    # revue : la borne passe de 1,5 a 1,2 ; juste sous la garde = 1,19 (etait 1,49)
    s = await _with_dei(monkeypatch, lambda s: [_dei(s * 1.19, date(2025, 4, 25))])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap == pytest.approx(170.0 * s)


async def _tenk_filed() -> date:
    return (await pipeline.company_report("GOOGL", as_of=T)).rows[-1].original_filing_date


async def test_valuation_cover_before_last_10k_is_stale(bars, monkeypatch):
    # cover sans dimension depose avant le dernier 10-K (ex. UPS 2010 vs 10-K 2026) : jamais utilise
    k = await _tenk_filed()
    await _with_dei(monkeypatch, lambda s: [_dei(s, k - timedelta(days=1))])
    r = await pipeline.valuation_report("GOOGL", as_of=k + timedelta(days=30), price=170.0)
    assert r.market_cap is None and r.market_cap_reason == "stale_shares"
    assert r.market_cap_source == "user_price" and r.cover_shares_filed == k - timedelta(days=1)


async def test_valuation_cover_older_than_max_age_is_stale(bars, monkeypatch):
    k = await _tenk_filed()
    t = k + timedelta(days=pipeline.COVER_MAX_AGE_DAYS + 1)
    await _with_dei(monkeypatch, lambda s: [_dei(s, k)])        # depose avec le 10-K, 121 j avant T
    r = await pipeline.valuation_report("GOOGL", as_of=t, price=170.0)
    assert r.market_cap is None and r.market_cap_reason == "stale_shares"


async def test_valuation_cover_at_max_age_passes(bars, monkeypatch):
    k = await _tenk_filed()
    t = k + timedelta(days=pipeline.COVER_MAX_AGE_DAYS)
    s = await _with_dei(monkeypatch, lambda s: [_dei(s, k)])    # le jour du 10-K, 120 j avant T
    r = await pipeline.valuation_report("GOOGL", as_of=t, price=170.0)
    assert r.market_cap == pytest.approx(170.0 * s) and r.market_cap_reason is None


async def test_valuation_late_amendment_does_not_displace_newer_cover(bars, monkeypatch):
    # un 10-K/A depose apres le 10-Q mais repetant une date de couverture plus ancienne
    s = await _with_dei(monkeypatch, lambda s: [
        _dei(s * 1.01, date(2025, 4, 25)),                                        # 10-Q, fin 04-20
        px.Fact(DEI[1], "shares", s * 0.9, None, date(2025, 1, 25), date(2025, 5, 10),
                "10-K/A", "acc-ka", None, None),
    ])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.cover_shares == pytest.approx(s * 1.01) and r.cover_shares_filed == date(2025, 4, 25)


async def test_valuation_dei_after_t_ignored(bars, monkeypatch):
    s = await _with_dei(monkeypatch, lambda s: [
        _dei(s * 1.01, date(2025, 4, 25)),
        _dei(s * 1.2, date(2025, 7, 24)),            # depose apres T : jamais lu
    ])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.cover_shares == pytest.approx(s * 1.01) and r.cover_shares_filed == date(2025, 4, 25)


# 0.1.4 (REGISTER "mode price sans page de garde") : sans page de garde utilisable, la
# capitalisation est calculee sur les actions diluees du 10-K, avec share_count_unchecked.
async def test_valuation_user_price_without_dei_is_unchecked(bars, monkeypatch):
    await _with_dei(monkeypatch, lambda s: [])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap == pytest.approx(170.0 * r.shares) and r.market_cap_reason is None
    assert r.market_cap_source == "user_price" and r.cover_shares is None
    assert r.warnings == ("share_count_unchecked",)


async def test_valuation_user_price_ignores_other_forms(bars, monkeypatch):
    await _with_dei(monkeypatch, lambda s: [_dei(s, date(2025, 4, 25), form="S-8")])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap == pytest.approx(170.0 * r.shares)
    assert r.warnings == ("share_count_unchecked",)


async def test_valuation_user_price_conflicting_dei_is_unchecked(bars, monkeypatch):
    # deux valeurs dans le meme depot (une par classe) : jamais choisies ni sommees ; garde non faite
    await _with_dei(monkeypatch, lambda s: [_dei(s * 0.5, date(2025, 4, 25), accession="a1"),
                                           _dei(s * 0.4, date(2025, 4, 25), accession="a1")])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap == pytest.approx(170.0 * r.shares)
    assert r.warnings == ("share_count_unchecked",) and r.cover_shares is None


async def test_valuation_user_price_checked_cover_has_no_warning(bars, monkeypatch):
    s = await _with_dei(monkeypatch, lambda s: [_dei(s * 1.01, date(2025, 4, 25))])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap == pytest.approx(170.0 * s) and r.warnings == ()


def test_market_cap_from_price_without_cover_or_shares():
    from value_machine.pipeline import market_cap_from_price as f
    from value_machine.quant import share_check as sc
    unchecked = sc.check_shares(None, None, None, 100.0, last_10k_filed=date(2025, 2, 4), t=T)
    assert f(10.0, unchecked, 100.0) == (1000.0, "share_count_unchecked")
    assert f(10.0, unchecked, None) == (None, "missing_shares")


@pytest.mark.parametrize("kwargs", [
    {"market_cap": 1.0, "price": 1.0},
    {"market_cap": 0.0}, {"market_cap": -1.0}, {"market_cap": math.nan}, {"market_cap": math.inf},
    {"price": 0.0}, {"price": -1.0}, {"price": math.nan}, {"price": math.inf},
])
async def test_valuation_invalid_user_value_raises(no_alpaca, kwargs):
    with pytest.raises(ValueError):
        await pipeline.valuation_report("GOOGL", as_of=T, **kwargs)


async def test_valuation_alpaca_source(googl_offline, monkeypatch):
    from value_machine.providers.prices import pit

    async def bars(symbol, start, end):
        return [pit.Bar(date(2025, 6, 27), 175.0)]

    async def dgs10(series, t):
        return (4.0, date(2025, 6, 27))
    monkeypatch.setattr(alpaca, "fetch_bars", bars)
    monkeypatch.setattr(fred, "observation_before", dgs10)
    r = await pipeline.valuation_report("GOOGL", as_of=T)
    assert r.market_cap is not None and r.market_cap_source == "alpaca"


async def test_price_mode_uses_diluted_shares(bars, monkeypatch):
    # cover = 0,99 x S, fraiche : le produit utilise S (actions diluees du 10-K), la cover est une garde
    s = await _with_dei(monkeypatch, lambda s: [_dei(s * 0.99, date(2025, 4, 25))])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=100.0)
    assert r.market_cap_reason is None
    assert r.market_cap == pytest.approx(100.0 * s)
    assert r.shares == pytest.approx(s) and r.shares_basis == "diluted_last_10k"
    assert r.cover_shares == pytest.approx(s * 0.99) and r.cover_shares_filed == date(2025, 4, 25)
    assert r.shares_filed == (await _tenk_filed())


async def test_market_cap_mode_reports_diluted_shares(no_alpaca):
    s = (await pipeline.company_report("GOOGL", as_of=T)).rows[-1].shares.value
    r = await pipeline.valuation_report("GOOGL", as_of=T, market_cap=2.0e12)
    assert r.shares == pytest.approx(s) and r.shares_basis == "diluted_last_10k"
    assert r.shares_filed == (await _tenk_filed())
    assert r.cover_shares is None and r.cover_shares_filed is None


@pytest.mark.parametrize(("cover", "report", "refused"), [
    (5.95e9, 5.0e9, False),          # 1,19 : passe
    (6.0e9, 5.0e9, True),            # 1,2 exactement (6:5) : refuse
    (5.0e9, 6.0e9, True),            # 1,2 a l'envers (regroupement 5:6) : refuse
    (4.0e9, 3.0e9, True),            # 1,33 (4:3) : refuse
    (5.0e9, 4.0e9, True),            # 1,25 (5:4) : refuse
])
def test_market_cap_from_price_split_guard_at_1_2(cover, report, refused):
    from value_machine.quant import share_check as sc
    check = sc.check_shares(_dei(cover, date(2025, 4, 25)), None, None, report, last_10k_filed=date(2025, 2, 5), t=T)
    value, reason = pipeline.market_cap_from_price(10.0, check, report)
    if refused:
        assert value is None and reason == "possible_split_use_market_cap"
    else:
        assert value == pytest.approx(10.0 * report) and reason is None


# 0.1.12 (REGISTER "Serveur MCP 0.1.12", point 1) : controle de split du mode price par Alpaca.
async def test_price_mode_split_since_10k_is_refused(bars):
    k = await _tenk_filed()
    bars([pit.Bar(k - timedelta(days=3), 1700.0), pit.Bar(date(2025, 6, 10), 170.0, split_ratio=10.0),
          pit.Bar(date(2025, 6, 27), 171.0)])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap is None and r.market_cap_reason == "split_since_last_10k"
    assert r.split_factor == 10.0 and r.market_cap_source == "user_price"
    assert r.oe_yield.value is None and r.implied_growth.value is None


async def test_price_mode_reverse_split_is_refused(bars):
    k = await _tenk_filed()
    bars([pit.Bar(k - timedelta(days=3), 10.0), pit.Bar(date(2025, 6, 10), 80.0, split_ratio=0.125),
          pit.Bar(date(2025, 6, 27), 81.0)])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=80.0)
    assert r.market_cap is None and r.market_cap_reason == "split_since_last_10k"
    assert r.split_factor == 0.125


async def test_price_mode_no_split_is_unchanged(bars):
    k = await _tenk_filed()
    bars([pit.Bar(k - timedelta(days=3), 170.0), pit.Bar(date(2025, 6, 27), 171.0)])
    s = (await pipeline.company_report("GOOGL", as_of=T)).rows[-1].shares.value
    # GOOGL sans page de garde utilisable : share_count_unchecked, mais le split est controle
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap == pytest.approx(170.0 * s) and r.split_factor == 1.0
    assert r.warnings == ("share_count_unchecked",)


async def test_price_mode_no_split_checked_cover_has_no_warning(bars, monkeypatch):
    s = await _with_dei(monkeypatch, lambda s: [_dei(s * 1.01, date(2025, 4, 25))])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap == pytest.approx(170.0 * s) and r.warnings == () and r.split_factor == 1.0


async def test_price_mode_split_before_10k_is_ignored(bars):
    k = await _tenk_filed()
    bars([pit.Bar(k - timedelta(days=5), 1700.0), pit.Bar(k - timedelta(days=2), 170.0, split_ratio=10.0),
          pit.Bar(date(2025, 6, 27), 171.0)])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.split_factor == 1.0 and r.market_cap is not None and r.market_cap_reason is None


async def test_price_mode_split_on_10k_day_is_ignored(bars):
    k = await _tenk_filed()                      # ]depot, T] : le jour du depot est exclu
    bars([pit.Bar(k - timedelta(days=5), 1700.0), pit.Bar(k, 170.0, split_ratio=10.0),
          pit.Bar(date(2025, 6, 27), 171.0)])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.split_factor == 1.0 and r.market_cap_reason is None


async def test_price_mode_without_keys_is_unchecked(bars, monkeypatch):
    s = await _with_dei(monkeypatch, lambda s: [_dei(s * 1.01, date(2025, 4, 25))])
    bars(alpaca.PriceAuthError("no keys"))
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap == pytest.approx(170.0 * s) and r.market_cap_reason is None
    assert r.warnings == ("split_unchecked",) and r.split_factor is None


@pytest.mark.parametrize("exc", [
    alpaca.PriceProviderError("HTTP 503"), pit.PriceError("split invisible"),
    UnicodeEncodeError("ascii", "x", 0, 1, "bad header"), TypeError("boom"),   # hors PriceError
])
async def test_price_mode_alpaca_failure_is_unchecked(bars, monkeypatch, exc):
    s = await _with_dei(monkeypatch, lambda s: [_dei(s * 1.01, date(2025, 4, 25))])
    bars(exc)
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap == pytest.approx(170.0 * s) and r.market_cap_reason is None
    assert r.warnings == ("split_unchecked",) and r.split_factor is None


def test_split_check_timeout_frozen():
    assert pipeline.SPLIT_CHECK_TIMEOUT_SECONDS == 20   # REGISTER 0.1.12, limite de temps du controle de split


def _slow_alpaca(monkeypatch, delay: float) -> list[str]:
    """``fetch_bars`` qui repond apres ``delay`` s ; rend le journal (debut, fin ou annulation)."""
    events: list[str] = []

    async def slow(symbol, start, end):
        events.append("start")
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            events.append("cancelled")
            raise
        events.append("done")
        return [pit.Bar(start, 100.0), pit.Bar(end, 100.0)]
    monkeypatch.setattr(alpaca, "fetch_bars", slow)
    return events


async def test_price_mode_slow_alpaca_is_cut_and_unchecked(bars, monkeypatch):
    s = await _with_dei(monkeypatch, lambda s: [_dei(s * 1.01, date(2025, 4, 25))])
    events = _slow_alpaca(monkeypatch, 5.0)
    monkeypatch.setattr(pipeline, "SPLIT_CHECK_TIMEOUT_SECONDS", 0.01)
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert events == ["start", "cancelled"]                  # lecture abandonnee, pas laissee en fond
    assert r.market_cap == pytest.approx(170.0 * s) and r.market_cap_reason is None
    assert r.warnings == ("split_unchecked",) and r.split_factor is None


async def test_split_check_lets_an_outer_cancellation_through(monkeypatch):
    # l'annulation par le client n'est pas une erreur Alpaca : elle doit remonter
    events = _slow_alpaca(monkeypatch, 5.0)
    task = asyncio.create_task(pipeline.split_factor_since("GOOGL", date(2025, 2, 5), T))
    while not events:
        await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert events == ["start", "cancelled"]


async def test_alpaca_mode_has_no_split_check_timeout(bars, monkeypatch):
    # la limite ne vaut que pour le mode price : le mode Alpaca garde les delais d'alpaca.py
    events = _slow_alpaca(monkeypatch, 0.1)
    monkeypatch.setattr(pipeline, "SPLIT_CHECK_TIMEOUT_SECONDS", 0.01)
    r = await pipeline.valuation_report("GOOGL", as_of=T)
    assert events == ["start", "done"]
    assert r.market_cap is not None and r.market_cap_source == "alpaca"


async def test_price_mode_failure_log_has_ticker_not_message(bars, monkeypatch, caplog):
    import logging
    await _with_dei(monkeypatch, lambda s: [])
    bars(RuntimeError("secret-key-value"))
    with caplog.at_level(logging.WARNING, logger="value_machine.pipeline"):
        await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert "GOOGL" in caplog.text and "secret-key-value" not in caplog.text


async def test_price_mode_series_not_covering_is_unchecked(bars, monkeypatch):
    k = await _tenk_filed()
    s = await _with_dei(monkeypatch, lambda s: [_dei(s * 1.01, date(2025, 4, 25))])
    for series in (
        [],                                                              # aucune seance
        [pit.Bar(k + timedelta(days=1), 170.0), pit.Bar(date(2025, 6, 27), 171.0)],   # commence apres k
        [pit.Bar(k - timedelta(days=3), 170.0), pit.Bar(date(2025, 6, 20), 171.0)],   # fin > 7 j avant T
    ):
        bars(series)
        r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
        assert r.market_cap == pytest.approx(170.0 * s) and r.market_cap_reason is None
        assert r.warnings == ("split_unchecked",) and r.split_factor is None


async def test_price_mode_unchecked_cover_and_split(bars, monkeypatch):
    await _with_dei(monkeypatch, lambda s: [])
    bars(alpaca.PriceAuthError("no keys"))
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap == pytest.approx(170.0 * r.shares)
    assert r.warnings == ("share_count_unchecked", "split_unchecked")


async def test_price_mode_cover_guard_skips_alpaca(bars, monkeypatch):
    await _with_dei(monkeypatch, lambda s: [_dei(s * 20, date(2025, 4, 25))])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap is None and r.market_cap_reason == "possible_split_use_market_cap"
    assert r.split_factor is None and bars.calls == []        # garde de page de garde : pas d'appel


async def test_price_mode_asks_alpaca_for_symbol_and_window(bars):
    k = await _tenk_filed()
    await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert bars.calls == [("GOOGL", k - timedelta(days=10), T)]


async def test_price_mode_coverage_boundaries(bars):
    k = await _tenk_filed()
    split = pit.Bar(date(2025, 6, 10), 170.0, split_ratio=10.0)
    # premiere seance exactement le jour du depot ; derniere seance a T - 7 : controle fait
    bars([pit.Bar(k, 1700.0), split, pit.Bar(T - timedelta(days=7), 171.0)])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.split_factor == 10.0 and r.market_cap_reason == "split_since_last_10k"
    # derniere seance a T - 8 : controle non fait
    bars([pit.Bar(k, 1700.0), split, pit.Bar(T - timedelta(days=8), 171.0)])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.split_factor is None and r.market_cap is not None and "split_unchecked" in r.warnings
    # premiere seance un jour apres le depot : controle non fait
    bars([pit.Bar(k + timedelta(days=1), 1700.0), split, pit.Bar(T - timedelta(days=7), 171.0)])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.split_factor is None and "split_unchecked" in r.warnings


async def test_price_mode_shares_filed_unknown_is_unchecked(bars, monkeypatch):
    real = pipeline.company_report

    async def no_filed(*a, **k):
        rep = await real(*a, **k)
        last = dataclasses.replace(rep.rows[-1], shares=dataclasses.replace(rep.rows[-1].shares, filed=None))
        return dataclasses.replace(rep, rows=(*rep.rows[:-1], last))
    monkeypatch.setattr(pipeline, "company_report", no_filed)
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap is not None and r.split_factor is None
    assert r.warnings[-1] == "split_unchecked" and bars.calls == []


def test_split_constants_frozen():
    assert pipeline.SPLIT_SINCE_LAST_10K == "split_since_last_10k"
    assert pipeline.SPLIT_UNCHECKED == "split_unchecked"


# ------------------------------------------------------------------ ecart de page de garde (0.1.20, S28)

def test_cover_gap_ratio_frozen():
    assert pipeline.COVER_GAP_RATIO == 1.10 and pipeline.COVER_SHARES_GAP == "cover_shares_gap"


async def test_valuation_user_price_cover_gap_warns(bars, monkeypatch):
    s = await _with_dei(monkeypatch, lambda s: [_dei(s * 1.15, date(2025, 4, 25))])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap == pytest.approx(170.0 * s) and r.market_cap_reason is None     # jamais annulee
    assert "cover_shares_gap" in r.warnings


@pytest.mark.parametrize("factor,warns", [(1.10, True), (1.099, False), (1.0, False), (0.85, False)])
async def test_valuation_user_price_cover_gap_boundary(bars, monkeypatch, factor, warns):
    await _with_dei(monkeypatch, lambda s: [_dei(s * factor, date(2025, 4, 25))])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap is not None and ("cover_shares_gap" in r.warnings) is warns


async def test_valuation_user_price_refusal_has_no_gap_warning(bars, monkeypatch):
    await _with_dei(monkeypatch, lambda s: [_dei(s * 1.2, date(2025, 4, 25))])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap is None and r.market_cap_reason == "possible_split_use_market_cap"
    assert "cover_shares_gap" not in r.warnings


async def test_cover_gap_ignores_a_stale_cover(bars, monkeypatch):
    k = await _tenk_filed()
    await _with_dei(monkeypatch, lambda s: [_dei(s * 1.15, k - timedelta(days=1))])
    r = await pipeline.valuation_report("GOOGL", as_of=k + timedelta(days=30), price=170.0)
    assert r.market_cap_reason == "stale_shares" and "cover_shares_gap" not in r.warnings


# ------------------------------------------------------------------ meme controle en mode Alpaca (0.1.20, S28.2)

async def test_alpaca_mode_cover_gap_warns(bars, monkeypatch):
    s = await _with_dei(monkeypatch, lambda s: [_dei(s * 1.173, date(2025, 4, 25))])      # cas Intel
    r = await pipeline.valuation_report("GOOGL", as_of=T)
    assert r.market_cap_source == "alpaca" and r.market_cap == pytest.approx(100.0 * s)    # valeur inchangee
    assert r.cover_shares == pytest.approx(s * 1.173) and r.cover_shares_filed == date(2025, 4, 25)
    assert "cover_shares_gap" in r.warnings


async def test_alpaca_mode_small_gap_is_silent_but_cover_is_shown(bars, monkeypatch):
    await _with_dei(monkeypatch, lambda s: [_dei(s * 1.02, date(2025, 4, 25))])
    r = await pipeline.valuation_report("GOOGL", as_of=T)
    assert r.cover_shares is not None and "cover_shares_gap" not in r.warnings


async def test_alpaca_mode_without_usable_cover_has_no_warning(bars):
    r = await pipeline.valuation_report("GOOGL", as_of=T)           # GOOGL : une valeur par classe, pas de page de garde
    assert r.market_cap_source == "alpaca" and r.market_cap is not None
    assert r.cover_shares is None and r.warnings == ()


async def test_alpaca_mode_cover_read_error_never_fails(bars, monkeypatch):
    def boom(*a, **k):
        raise px.XbrlError("boom")
    monkeypatch.setattr(px, "latest_cover_shares", boom)
    r = await pipeline.valuation_report("GOOGL", as_of=T)
    assert r.market_cap is not None and r.cover_shares is None and "cover_shares_gap" not in r.warnings


async def test_alpaca_mode_stale_cover_gives_no_warning_and_keeps_the_value(bars, monkeypatch):
    k = await _tenk_filed()
    await _with_dei(monkeypatch, lambda s: [_dei(s * 1.15, k - timedelta(days=1))])
    r = await pipeline.valuation_report("GOOGL", as_of=k + timedelta(days=30))
    assert r.market_cap is not None and r.market_cap_reason is None and "cover_shares_gap" not in r.warnings


# ------------------------------------------------------------------ corrections de la revue finale 0.1.20

async def test_alpaca_mode_no_gap_warning_after_a_split_since_the_10k(bars, monkeypatch):
    k = await _tenk_filed()
    s = await _with_dei(monkeypatch, lambda s: [_dei(s * 4.0, k + timedelta(days=30))])     # page de garde deja apres le split 4:1
    bars([pit.Bar(k - timedelta(days=3), 100.0), pit.Bar(k + timedelta(days=10), 25.0, split_ratio=4.0),
          pit.Bar(k + timedelta(days=60), 25.0)])
    r = await pipeline.valuation_report("GOOGL", as_of=k + timedelta(days=60))
    assert r.split_factor == 4.0 and r.market_cap == pytest.approx(25.0 * s * 4.0)
    assert "cover_shares_gap" not in r.warnings


@pytest.mark.parametrize("factor", [1.2, 1.5, 4.0])
async def test_alpaca_mode_has_no_upper_limit_for_the_gap_warning(bars, monkeypatch, factor):
    s = await _with_dei(monkeypatch, lambda s: [_dei(s * factor, date(2025, 4, 25))])
    r = await pipeline.valuation_report("GOOGL", as_of=T)
    assert r.market_cap == pytest.approx(100.0 * s) and "cover_shares_gap" in r.warnings


async def test_alpaca_mode_cover_read_edgar_error_never_fails(bars, monkeypatch):
    from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode

    real = pipeline.company_facts
    calls = {"n": 0}

    async def flaky(cik):
        calls["n"] += 1
        if calls["n"] > 1 and getattr(flaky, "armed", False):
            raise EdgarError(next(iter(ErrorCode)), "down")
        return await real(cik)
    await pipeline.company_report("GOOGL", as_of=T)                  # chauffe le cache
    flaky.armed = False
    monkeypatch.setattr(pipeline, "company_facts", flaky)
    monkeypatch.setattr(pipeline, "company_report", _wrap_report_then_arm(flaky))
    r = await pipeline.valuation_report("GOOGL", as_of=T)
    assert r.market_cap is not None and r.cover_shares is None and "cover_shares_gap" not in r.warnings


def _wrap_report_then_arm(flaky):
    real_report = pipeline.company_report

    async def wrapped(*a, **k):
        out = await real_report(*a, **k)
        flaky.armed = True                                           # la lecture suivante des faits echoue
        return out
    return wrapped


# ------------------------------------------------------------------ non-regression du controle du nombre d'actions (0.1.22, S30)
# Comportement de la 0.1.20 fige AVANT le refactoring : memes sorties apres. Table explicite, pas de mime de la regle.

RATIOS = (0.85, 1.0, 1.099, 1.10, 1.2, 1.5)
OK, GAP, REFUSED = "ok", "gap", "refused"
# page de garde fraiche, mode price : rapport -> issue
PRICE_FRESH = {0.85: OK, 1.0: OK, 1.099: OK, 1.10: GAP, 1.2: REFUSED, 1.5: REFUSED}
# page de garde fraiche, mode Alpaca : jamais de refus, avertissement des 1,10
ALPACA_FRESH = {0.85: OK, 1.0: OK, 1.099: OK, 1.10: GAP, 1.2: GAP, 1.5: GAP}


async def _cover_case(monkeypatch, kind: str, ratio: float):
    """Pose la page de garde de GOOGL (fraiche, perimee, absente, en conflit) ; rend (as_of, actions du rapport)."""
    if kind == "fresh":
        return T, await _with_dei(monkeypatch, lambda s: [_dei(s * ratio, date(2025, 4, 25))])
    if kind == "stale":
        k = await _tenk_filed()
        return k + timedelta(days=30), await _with_dei(monkeypatch, lambda s: [_dei(s * ratio, k - timedelta(days=1))])
    if kind == "absent":
        return T, await _with_dei(monkeypatch, lambda s: [])
    return T, await _with_dei(monkeypatch, lambda s: [_dei(s * ratio, date(2025, 4, 25), accession="acc-x"),
                                                      _dei(s * ratio * 2, date(2025, 4, 25), accession="acc-x")])


@pytest.mark.parametrize("ratio", RATIOS)
@pytest.mark.parametrize("kind", ["fresh", "stale", "absent", "conflict"])
async def test_share_check_price_mode_matches_0_1_20(bars, monkeypatch, kind, ratio):
    as_of, s = await _cover_case(monkeypatch, kind, ratio)
    r = await pipeline.valuation_report("GOOGL", as_of=as_of, price=170.0)
    if kind == "stale":
        assert (r.market_cap, r.market_cap_reason, r.warnings) == (None, "stale_shares", ())
        assert r.cover_shares == pytest.approx(s * ratio)
    elif kind in ("absent", "conflict"):
        assert r.market_cap == pytest.approx(170.0 * s) and r.market_cap_reason is None
        assert r.warnings == ("share_count_unchecked",) and r.cover_shares is None
    else:
        outcome = PRICE_FRESH[ratio]
        if outcome == REFUSED:
            assert (r.market_cap, r.market_cap_reason) == (None, "possible_split_use_market_cap")
            assert r.warnings == ()
        else:
            assert r.market_cap == pytest.approx(170.0 * s) and r.market_cap_reason is None
            assert r.warnings == (("cover_shares_gap",) if outcome == GAP else ())
        assert r.cover_shares == pytest.approx(s * ratio)


@pytest.mark.parametrize("ratio", RATIOS)
@pytest.mark.parametrize("kind", ["fresh", "stale", "absent", "conflict"])
async def test_share_check_alpaca_mode_matches_0_1_20(bars, monkeypatch, kind, ratio):
    as_of, s = await _cover_case(monkeypatch, kind, ratio)
    r = await pipeline.valuation_report("GOOGL", as_of=as_of)
    assert r.market_cap_source == "alpaca" and r.market_cap == pytest.approx(100.0 * s) and r.market_cap_reason is None
    if kind == "fresh":
        assert r.warnings == (("cover_shares_gap",) if ALPACA_FRESH[ratio] == GAP else ())
        assert r.cover_shares == pytest.approx(s * ratio)
    elif kind == "stale":
        assert r.warnings == () and r.cover_shares == pytest.approx(s * ratio)
    else:
        assert r.warnings == () and r.cover_shares is None


# ------------------------------------------------------------------ somme des classes dans le controle (0.1.22, S30.1 a S30.3, S30.9)

import types

from value_machine.providers.sec_edgar import instance as xbrl_instance
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode

CLASS_AXIS = "us-gaap:StatementClassOfStockAxis"


def _class_facts(total: float, end: date = date(2025, 4, 20)) -> list:
    return [xbrl_instance.InstanceFact("EntityCommonStockSharesOutstanding", "dei", total * share, "shares", None, end,
                                       ((CLASS_AXIS, member),))
            for member, share in (("us-gaap:CommonClassAMember", 0.4), ("us-gaap:CommonClassBMember", 0.6))]


async def _target(as_of: date) -> tuple[str, date]:
    """Depot que le controle doit lire a ``as_of`` : le 10-Q le plus recent, sinon le 10-K du dernier exercice."""
    rep = await pipeline.company_report("GOOGL", as_of=as_of)
    if rep.latest_10q is not None:
        return rep.latest_10q.accession, rep.latest_10q.filed
    return rep.rows[-1].original.accession, rep.rows[-1].original_filing_date


Q1_10Q = {"form": "10-Q", "filing_date": "2025-04-25", "report_date": "2025-03-31", "accession": "0001652044-25-000043"}
Q2_10Q = {"form": "10-Q", "filing_date": "2025-07-24", "report_date": "2025-06-30", "accession": "0001652044-25-000062"}


@pytest.fixture
def share_doc(monkeypatch, bars):
    """Document XBRL des classes. Les depots de GOOGL hors reseau recoivent deux 10-Q (T1 le 25 avril 2025, T2 le 24 juillet).
    ``doc.accession`` designe le depot servi, UNIQUEMENT pendant la lecture du controle (les autres lectures du rapport gardent
    le bouchon hors reseau). ``doc.facts`` / ``doc.exc`` / ``doc.delay`` : reponse, erreur, lenteur ; ``doc.calls`` : lectures."""
    from value_machine.providers.sec_edgar import history

    doc = types.SimpleNamespace(accession=None, facts=None, exc=None, delay=0.0, calls=[], armed=False)
    other, real_history, real_read = xbrl_instance.fetch_instance, history.filing_history, pipeline.read_share_check

    async def fetch(cik, accession):
        if not (doc.armed and accession == doc.accession):
            return await other(cik, accession)
        doc.calls.append(accession)
        if doc.delay:
            await asyncio.sleep(doc.delay)
        if doc.exc is not None:
            raise doc.exc
        return doc.facts

    async def with_10q(cik, since):
        h = await real_history(cik, since)
        return dataclasses.replace(h, filings=(*h.filings, Q1_10Q, Q2_10Q))

    async def armed_read(*a, **k):
        doc.armed = True
        try:
            return await real_read(*a, **k)
        finally:
            doc.armed = False

    monkeypatch.setattr(xbrl_instance, "fetch_instance", fetch)
    monkeypatch.setattr(history, "filing_history", with_10q)
    monkeypatch.setattr(pipeline, "read_share_check", armed_read)
    return doc


async def _aimed(doc, as_of=T):
    doc.accession, filed = await _target(as_of)
    return filed


async def test_price_mode_class_sum_confirms_and_clears_the_unchecked_warning(share_doc, monkeypatch):
    s = await _with_dei(monkeypatch, lambda s: [])                       # page de garde simple absente (cas GOOGL, META)
    filed = await _aimed(share_doc)
    share_doc.facts = _class_facts(s * 1.002)
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap == pytest.approx(170.0 * s) and r.market_cap_reason is None and r.warnings == ()
    assert r.cover_shares == pytest.approx(s * 1.002) and r.cover_shares_filed == filed
    assert r.cover_shares_basis == "sum_of_classes"
    assert share_doc.calls == [share_doc.accession]


async def test_price_mode_nke_case_stale_simple_cover_and_a_class_sum(share_doc, monkeypatch):
    k = await _tenk_filed()
    s = await _with_dei(monkeypatch, lambda s: [_dei(s * 0.3, k - timedelta(days=3000))])      # page de garde de 2015
    await _aimed(share_doc)
    share_doc.facts = _class_facts(s * 1.0017)                           # 1 483,5 M contre 1 481 M diluees
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=100.0)
    assert r.market_cap == pytest.approx(100.0 * s) and r.market_cap_reason is None and r.warnings == ()
    assert r.cover_shares_basis == "sum_of_classes" and r.cover_shares == pytest.approx(s * 1.0017)


async def test_price_mode_class_sum_gap_warns_but_keeps_the_value(share_doc, monkeypatch):
    s = await _with_dei(monkeypatch, lambda s: [])
    await _aimed(share_doc)
    share_doc.facts = _class_facts(s * 1.15)
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap == pytest.approx(170.0 * s) and r.warnings == ("cover_shares_gap",)
    assert r.cover_shares_basis == "sum_of_classes"


@pytest.mark.parametrize("factor", [1.2, 3.0, 1 / 3.0])
async def test_price_mode_non_equivalent_classes_stay_unchecked_never_refused(share_doc, monkeypatch, factor):
    s = await _with_dei(monkeypatch, lambda s: [])                       # cas BRK-B : classes non equivalentes
    await _aimed(share_doc)
    share_doc.facts = _class_facts(s * factor)
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap == pytest.approx(170.0 * s) and r.market_cap_reason is None
    assert r.warnings == ("share_count_unchecked",) and r.cover_shares is None and r.cover_shares_basis is None


async def test_price_mode_non_confirming_sum_replaces_the_stale_refusal_by_unchecked(share_doc, monkeypatch):
    k = await _tenk_filed()
    s = await _with_dei(monkeypatch, lambda s: [_dei(s, k - timedelta(days=1))])
    await _aimed(share_doc)
    share_doc.facts = _class_facts(s * 3.0)
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap == pytest.approx(170.0 * s) and r.warnings == ("share_count_unchecked",)
    assert r.cover_shares is None


@pytest.mark.parametrize("failure", ["edgar", "other", "slow", "no_document", "no_classes"])
async def test_unreadable_document_gives_the_0_1_20_answer(share_doc, monkeypatch, failure):
    monkeypatch.setattr(pipeline, "CLASS_READ_TIMEOUT_SECONDS", 0.05)
    k = await _tenk_filed()
    s = await _with_dei(monkeypatch, lambda s: [])
    await _aimed(share_doc)
    if failure == "edgar":
        share_doc.exc = EdgarError(next(iter(ErrorCode)), "down")
    elif failure == "other":
        share_doc.exc = ValueError("boom")
    elif failure == "slow":
        share_doc.delay, share_doc.facts = 5.0, _class_facts(s)
    elif failure == "no_classes":
        share_doc.facts = [f for f in _class_facts(s)[:1]]               # une seule classe : pas de somme
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)    # absente : comme en 0.1.20
    assert r.market_cap == pytest.approx(170.0 * s) and r.warnings == ("share_count_unchecked",)
    assert r.cover_shares is None and r.cover_shares_basis is None
    await _with_dei(monkeypatch, lambda s: [_dei(s, k - timedelta(days=1))])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)    # perimee : le refus de la 0.1.20 reste
    assert r.market_cap is None and r.market_cap_reason == "stale_shares" and r.warnings == ()
    assert r.cover_shares == pytest.approx(s) and r.cover_shares_basis == "cover_page"


async def test_fresh_simple_cover_never_reads_the_document(share_doc, monkeypatch):
    s = await _with_dei(monkeypatch, lambda s: [_dei(s, date(2025, 4, 25))])
    await _aimed(share_doc)
    share_doc.facts = _class_facts(s * 5)
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert share_doc.calls == [] and r.cover_shares_basis == "cover_page" and r.warnings == ()


async def test_market_cap_mode_never_reads_the_document(share_doc, monkeypatch, no_alpaca):
    s = await _with_dei(monkeypatch, lambda s: [])
    await _aimed(share_doc)
    share_doc.facts = _class_facts(s * 1.5)
    r = await pipeline.valuation_report("GOOGL", as_of=T, market_cap=2.0e12)
    assert share_doc.calls == [] and r.warnings == () and r.cover_shares is None and r.cover_shares_basis is None


async def test_as_of_in_the_past_reads_the_filing_known_at_that_date(share_doc, monkeypatch):
    s = await _with_dei(monkeypatch, lambda s: [])
    # as_of du 1er aout 2025 : le T2 (24 juillet) est le depot le plus recent ; a T (30 juin) c'est le T1 ; avant le T1 : le 10-K
    share_doc.facts = _class_facts(s)
    seen = {}
    for as_of, expected in ((date(2025, 8, 1), Q2_10Q["accession"]), (T, Q1_10Q["accession"]),
                            (date(2025, 3, 1), "0001652044-25-000014")):
        share_doc.accession, share_doc.calls = expected, []
        r = await pipeline.valuation_report("GOOGL", as_of=as_of, price=170.0)
        seen[as_of] = (share_doc.calls, r.cover_shares_filed)
    assert seen[date(2025, 8, 1)] == ([Q2_10Q["accession"]], date(2025, 7, 24))
    assert seen[T] == ([Q1_10Q["accession"]], date(2025, 4, 25))
    assert seen[date(2025, 3, 1)][0] == ["0001652044-25-000014"]          # le 10-K : jamais un depot posterieur


async def test_alpaca_mode_class_sum_is_shown_and_warns_on_a_gap(share_doc, monkeypatch):
    s = await _with_dei(monkeypatch, lambda s: [])
    filed = await _aimed(share_doc)
    share_doc.facts = _class_facts(s * 1.002)
    r = await pipeline.valuation_report("GOOGL", as_of=T)
    assert r.market_cap == pytest.approx(100.0 * s) and r.warnings == ()
    assert r.cover_shares == pytest.approx(s * 1.002) and r.cover_shares_filed == filed
    assert r.cover_shares_basis == "sum_of_classes"
    share_doc.facts = _class_facts(s * 1.15)
    r = await pipeline.valuation_report("GOOGL", as_of=T)
    assert r.market_cap == pytest.approx(100.0 * s) and r.warnings == ("cover_shares_gap",)


async def test_alpaca_mode_non_equivalent_classes_give_no_warning_and_no_refusal(share_doc, monkeypatch):
    s = await _with_dei(monkeypatch, lambda s: [])
    await _aimed(share_doc)
    share_doc.facts = _class_facts(s * 3.0)
    r = await pipeline.valuation_report("GOOGL", as_of=T)
    assert r.market_cap == pytest.approx(100.0 * s) and r.warnings == ()
    assert r.cover_shares is None and r.cover_shares_basis is None


async def test_alpaca_mode_unreadable_document_never_fails(share_doc, monkeypatch):
    s = await _with_dei(monkeypatch, lambda s: [])
    await _aimed(share_doc)
    share_doc.exc = EdgarError(next(iter(ErrorCode)), "down")
    r = await pipeline.valuation_report("GOOGL", as_of=T)
    assert r.market_cap == pytest.approx(100.0 * s) and r.warnings == () and r.cover_shares is None


# ------------------------------------------------------------------ gardes du controle unique (0.1.22, S30)

async def test_price_mode_cover_read_error_other_than_a_conflict_still_raises(bars, monkeypatch):
    def boom(*a, **k):
        raise px.XbrlError("boom")
    monkeypatch.setattr(px, "latest_cover_shares", boom)
    with pytest.raises(px.XbrlError):
        await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)               # comme en 0.1.20


async def test_price_mode_conflict_is_silent_in_the_journal(bars, monkeypatch, caplog):
    await _cover_case(monkeypatch, "conflict", 1.0)
    with caplog.at_level("WARNING", logger="value_machine.pipeline"):
        r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.warnings == ("share_count_unchecked",) and "cover read skipped" not in caplog.text


async def test_price_mode_no_gap_warning_when_a_split_refuses_the_value(bars, monkeypatch):
    k = await _tenk_filed()
    await _with_dei(monkeypatch, lambda s: [_dei(s * 1.15, k + timedelta(days=30))])
    bars([pit.Bar(k - timedelta(days=3), 100.0), pit.Bar(k + timedelta(days=10), 25.0, split_ratio=4.0),
          pit.Bar(k + timedelta(days=60), 25.0)])
    r = await pipeline.valuation_report("GOOGL", as_of=k + timedelta(days=60), price=25.0)
    assert r.market_cap is None and r.market_cap_reason == "split_since_last_10k"
    assert "cover_shares_gap" not in r.warnings


async def test_non_positive_cover_page_is_missing_shares_in_price_mode_and_silent_in_alpaca_mode(bars, monkeypatch):
    await _with_dei(monkeypatch, lambda s: [_dei(0.0, date(2025, 4, 25))])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert (r.market_cap, r.market_cap_reason, r.warnings) == (None, "missing_shares", ())
    r = await pipeline.valuation_report("GOOGL", as_of=T)
    assert r.market_cap is not None and r.warnings == ()


async def test_read_share_check_without_report_shares_keeps_the_cover_and_reads_no_document(share_doc, monkeypatch):
    from value_machine.quant import share_check as sc
    await _with_dei(monkeypatch, lambda s: [_dei(1_000.0, date(2025, 4, 25))])
    company = await pipeline.company_report("GOOGL", as_of=T)
    share_doc.accession = (await _target(T))[0]
    share_doc.facts = _class_facts(1_000.0)
    for missing in (None, 0.0):
        c = await pipeline.read_share_check(company, T, missing, strict=True)
        assert (c.status, c.cover_shares, c.basis) == (sc.UNCHECKED, 1_000.0, sc.COVER_PAGE)
    assert share_doc.calls == []
