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
    kw = {"last_10k_filed": date(2025, 2, 4), "t": T}
    assert f(10.0, None, 100.0, **kw) == (1000.0, "share_count_unchecked")
    assert f(10.0, None, None, **kw) == (None, "missing_shares")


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
    fact = _dei(cover, date(2025, 4, 25))
    value, reason = pipeline.market_cap_from_price(10.0, fact, report, last_10k_filed=date(2025, 2, 5), t=T)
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
