"""valuation_report avec une capitalisation ou un cours fourni (sans Alpaca) et garde split."""
from __future__ import annotations

import dataclasses
import math
from datetime import date, timedelta

import pytest

from value_machine import pipeline
from value_machine.providers.fred import service as fred
from value_machine.providers.prices import alpaca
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


async def test_valuation_user_price_uses_latest_dei_shares(no_alpaca, monkeypatch):
    s = await _with_dei(monkeypatch, lambda s: [
        _dei(s * 0.99, date(2025, 2, 5), form="10-K"),
        _dei(s * 1.02, date(2025, 4, 25)),
    ])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap_source == "user_price" and r.market_cap_reason is None
    assert r.cover_shares == pytest.approx(s * 1.02) and r.cover_shares_filed == date(2025, 4, 25)
    assert r.shares == pytest.approx(s) and r.market_cap == pytest.approx(170.0 * s)
    assert r.price_day is None and r.raw_close is None and r.split_factor is None


async def test_valuation_user_price_split_guard(no_alpaca, monkeypatch):
    s = await _with_dei(monkeypatch, lambda s: [_dei(s * 20, date(2025, 4, 25))])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap is None and r.market_cap_reason == "possible_split_use_market_cap"
    assert r.cover_shares == pytest.approx(s * 20) and r.cover_shares_filed == date(2025, 4, 25)
    assert r.oe_yield.value is None and r.implied_growth.value is None


async def test_valuation_user_price_split_guard_reverse(no_alpaca, monkeypatch):
    await _with_dei(monkeypatch, lambda s: [_dei(s / 10, date(2025, 4, 25))])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap is None and r.market_cap_reason == "possible_split_use_market_cap"


def test_split_guard_ratio_frozen():
    assert pipeline.SPLIT_GUARD_RATIO == 1.2          # REGISTER "garde de split du mode price (1,2)"
    assert pipeline.COVER_MAX_AGE_DAYS == 120


@pytest.mark.parametrize("factor", [1.2, 1 / 1.2, 1.25, 4 / 3, 1.5])
async def test_valuation_user_price_split_guard_boundary(no_alpaca, monkeypatch, factor):
    # 6:5 (exactement 1,2), 5:4, 4:3, 3:2 et regroupement 5:6 : refuses
    await _with_dei(monkeypatch, lambda s: [_dei(s * factor, date(2025, 4, 25))])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap is None and r.market_cap_reason == "possible_split_use_market_cap"


async def test_valuation_user_price_just_under_guard_passes(no_alpaca, monkeypatch):
    # revue : la borne passe de 1,5 a 1,2 ; juste sous la garde = 1,19 (etait 1,49)
    s = await _with_dei(monkeypatch, lambda s: [_dei(s * 1.19, date(2025, 4, 25))])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap == pytest.approx(170.0 * s)


async def _tenk_filed() -> date:
    return (await pipeline.company_report("GOOGL", as_of=T)).rows[-1].original_filing_date


async def test_valuation_cover_before_last_10k_is_stale(no_alpaca, monkeypatch):
    # cover sans dimension depose avant le dernier 10-K (ex. UPS 2010 vs 10-K 2026) : jamais utilise
    k = await _tenk_filed()
    await _with_dei(monkeypatch, lambda s: [_dei(s, k - timedelta(days=1))])
    r = await pipeline.valuation_report("GOOGL", as_of=k + timedelta(days=30), price=170.0)
    assert r.market_cap is None and r.market_cap_reason == "stale_shares"
    assert r.market_cap_source == "user_price" and r.cover_shares_filed == k - timedelta(days=1)


async def test_valuation_cover_older_than_max_age_is_stale(no_alpaca, monkeypatch):
    k = await _tenk_filed()
    t = k + timedelta(days=pipeline.COVER_MAX_AGE_DAYS + 1)
    await _with_dei(monkeypatch, lambda s: [_dei(s, k)])        # depose avec le 10-K, 121 j avant T
    r = await pipeline.valuation_report("GOOGL", as_of=t, price=170.0)
    assert r.market_cap is None and r.market_cap_reason == "stale_shares"


async def test_valuation_cover_at_max_age_passes(no_alpaca, monkeypatch):
    k = await _tenk_filed()
    t = k + timedelta(days=pipeline.COVER_MAX_AGE_DAYS)
    s = await _with_dei(monkeypatch, lambda s: [_dei(s, k)])    # le jour du 10-K, 120 j avant T
    r = await pipeline.valuation_report("GOOGL", as_of=t, price=170.0)
    assert r.market_cap == pytest.approx(170.0 * s) and r.market_cap_reason is None


async def test_valuation_late_amendment_does_not_displace_newer_cover(no_alpaca, monkeypatch):
    # un 10-K/A depose apres le 10-Q mais repetant une date de couverture plus ancienne
    s = await _with_dei(monkeypatch, lambda s: [
        _dei(s * 1.01, date(2025, 4, 25)),                                        # 10-Q, fin 04-20
        px.Fact(DEI[1], "shares", s * 0.9, None, date(2025, 1, 25), date(2025, 5, 10),
                "10-K/A", "acc-ka", None, None),
    ])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.cover_shares == pytest.approx(s * 1.01) and r.cover_shares_filed == date(2025, 4, 25)


async def test_valuation_dei_after_t_ignored(no_alpaca, monkeypatch):
    s = await _with_dei(monkeypatch, lambda s: [
        _dei(s * 1.01, date(2025, 4, 25)),
        _dei(s * 1.2, date(2025, 7, 24)),            # depose apres T : jamais lu
    ])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.cover_shares == pytest.approx(s * 1.01) and r.cover_shares_filed == date(2025, 4, 25)


# 0.1.4 (REGISTER "mode price sans page de garde") : sans page de garde utilisable, la
# capitalisation est calculee sur les actions diluees du 10-K, avec share_count_unchecked.
async def test_valuation_user_price_without_dei_is_unchecked(no_alpaca, monkeypatch):
    await _with_dei(monkeypatch, lambda s: [])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap == pytest.approx(170.0 * r.shares) and r.market_cap_reason is None
    assert r.market_cap_source == "user_price" and r.cover_shares is None
    assert r.warnings == ("share_count_unchecked",)


async def test_valuation_user_price_ignores_other_forms(no_alpaca, monkeypatch):
    await _with_dei(monkeypatch, lambda s: [_dei(s, date(2025, 4, 25), form="S-8")])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap == pytest.approx(170.0 * r.shares)
    assert r.warnings == ("share_count_unchecked",)


async def test_valuation_user_price_conflicting_dei_is_unchecked(no_alpaca, monkeypatch):
    # deux valeurs dans le meme depot (une par classe) : jamais choisies ni sommees ; garde non faite
    await _with_dei(monkeypatch, lambda s: [_dei(s * 0.5, date(2025, 4, 25), accession="a1"),
                                           _dei(s * 0.4, date(2025, 4, 25), accession="a1")])
    r = await pipeline.valuation_report("GOOGL", as_of=T, price=170.0)
    assert r.market_cap == pytest.approx(170.0 * r.shares)
    assert r.warnings == ("share_count_unchecked",) and r.cover_shares is None


async def test_valuation_user_price_checked_cover_has_no_warning(no_alpaca, monkeypatch):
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


async def test_price_mode_uses_diluted_shares(no_alpaca, monkeypatch):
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
