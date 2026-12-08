"""Prix Point-in-Time : capitalisation et rendement total sur cours BRUTS."""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from value_machine.providers.prices import pit
from value_machine.providers.prices.pit import Bar

D = date(2022, 7, 15)   # Alphabet : split 20:1, ex-date 2022-07-18


def googl_like():
    return pit.validate([
        Bar(date(2022, 2, 1), 2750.0),
        Bar(date(2022, 7, 15), 2235.0),
        Bar(date(2022, 7, 18), 109.0, split_ratio=20.0),
        Bar(date(2023, 2, 3), 105.0),
    ])


def test_market_cap_uses_the_raw_close_and_the_shares_basis():
    bars = googl_like()
    # actions deposees avant le split (base pre-split), cours de T avant le split
    m = pit.market_cap_at(bars, D, 13.3e9 / 20, date(2022, 2, 1))
    assert m.value == pytest.approx(2235.0 * 13.3e9 / 20) and m.split_factor == 1.0
    # meme depot pre-split, T apres le split : actions x 20, cours brut post-split
    m = pit.market_cap_at(bars, date(2022, 7, 20), 13.3e9 / 20, date(2022, 2, 1))
    assert m.value == pytest.approx(109.0 * 13.3e9) and m.split_factor == 20.0
    # depot post-split (10-K de fevrier 2023) : aucun facteur
    m = pit.market_cap_at(bars, date(2023, 2, 10), 13.3e9, date(2023, 2, 3))
    assert m.value == pytest.approx(105.0 * 13.3e9) and m.split_factor == 1.0


def test_market_cap_guards():
    bars = googl_like()
    assert pit.market_cap_at(bars, D, None, D).reason == "missing_shares"
    assert pit.market_cap_at(bars, D, 0, D).reason == "non_positive_shares"
    assert pit.market_cap_at(bars, D, 1e9, D + timedelta(days=1)).reason == "shares_filed_after_t"
    assert pit.market_cap_at(bars, date(2021, 1, 1), 1e9, date(2020, 1, 1)).reason == "no_price_at_t"


def test_bar_at_is_never_after_t_and_rejects_stale_prices():
    bars = googl_like()
    assert pit.bar_at(bars, date(2022, 7, 17)).day == date(2022, 7, 15)    # week-end : vendredi
    assert pit.bar_at(bars, date(2022, 7, 22)).day == date(2022, 7, 18)
    assert pit.bar_at(bars, date(2022, 7, 26)) is None                     # 8 jours : perime
    assert pit.bar_at(bars, date(2022, 7, 25)).day == date(2022, 7, 18)    # 7 jours : accepte


def test_split_factor_interval_is_open_left_closed_right():
    bars = googl_like()
    assert pit.split_factor_between(bars, date(2022, 7, 17), date(2022, 7, 18)) == 20.0
    assert pit.split_factor_between(bars, date(2022, 7, 18), date(2023, 1, 1)) == 1.0
    assert pit.split_factor_between(bars, date(2022, 1, 1), date(2022, 7, 17)) == 1.0


def test_total_return_neutralises_splits_and_reinvests_dividends():
    bars = pit.validate([
        Bar(date(2024, 1, 2), 100.0),
        Bar(date(2024, 1, 3), 50.0, split_ratio=2.0),          # 2:1, aucune creation de valeur
        Bar(date(2024, 1, 4), 49.0, dividend=1.0),             # dividende 1 $, ex-date
        Bar(date(2024, 1, 5), 55.0),
    ])
    assert pit.total_return(bars, date(2024, 1, 2), date(2024, 1, 3)) == pytest.approx(0.0)
    assert pit.total_return(bars, date(2024, 1, 3), date(2024, 1, 4)) == pytest.approx(0.0)
    assert pit.total_return(bars, date(2024, 1, 2), date(2024, 1, 5)) == pytest.approx(55 / 49 - 1)
    assert pit.total_return(bars, date(2023, 1, 1), date(2024, 1, 5)) is None


@pytest.mark.parametrize("bad", [
    [Bar(date(2024, 1, 2), 10.0), Bar(date(2024, 1, 2), 11.0)],
    [Bar(date(2024, 1, 3), 10.0), Bar(date(2024, 1, 2), 11.0)],
    [Bar(date(2024, 1, 2), 0.0)],
    [Bar(date(2024, 1, 2), float("nan"))],
    [Bar(date(2024, 1, 2), 10.0, split_ratio=0.0)],
    [Bar(date(2024, 1, 2), 10.0, dividend=-0.1)],
])
def test_validate_rejects_malformed_series(bad):
    with pytest.raises(pit.PriceError):
        pit.validate(bad)
