"""Service tests: path selection, the change/percentile arithmetic, and the
fail-closed rules that keep an unknown from reading as a fact.
"""
from __future__ import annotations

from datetime import date

import pytest

from value_machine.providers.fred import service
from value_machine.providers.fred.errors import ErrorCode, FredError


@pytest.fixture(autouse=True)
def frozen_today(monkeypatch):
    """Pin 'today' so the fixtures' dates stay inside every window and the staleness
    arithmetic is deterministic. Without it these tests rot the moment real time
    moves past the recorded observations."""
    monkeypatch.setattr(service, "_today", lambda: date(2026, 7, 20))


# ------------------------------------------------- path selection

async def test_no_key_uses_the_keyless_csv_endpoint(patched_fetch, fixture):
    calls = patched_fetch({"fredgraph.csv": fixture("observations_dgs10.csv")})
    result = await service.series("DGS10")
    assert result["source"]["path"] == "fredgraph-csv"
    assert result["source"]["metadata_available"] is False
    assert [host for host, _, _ in calls] == ["graph"]


async def test_a_key_uses_the_official_api_and_fetches_metadata(
    patched_fetch, fixture, api_key_state
):
    api_key_state("test-key")
    calls = patched_fetch({
        "series/observations": fixture("observations_dgs10.json"),
        "fred/series": fixture("series_dgs10.json"),
    })
    result = await service.series("DGS10")
    assert result["source"]["path"] == "fred-api"
    assert result["units"] == "Percent"
    assert result["frequency"] == "Daily"
    assert {host for host, _, _ in calls} == {"api"}


async def test_a_failure_on_the_configured_path_does_NOT_fall_back(
    patched_fetch, fixture, api_key_state
):
    """The central rule of this package: the path is chosen by CONFIGURATION, never
    by failure.

    A quiet fallback would mean a revoked key, a rate-limit block or an outage all
    present as a successful but thinner answer — the caller sees numbers, believes
    they came from the configured source, and never learns the units went missing.
    So a configured-path failure stays a failure.
    """
    api_key_state("test-key")
    patched_fetch({
        "series/observations": FredError(ErrorCode.INVALID_CREDENTIALS, "key revoked"),
        "fredgraph.csv": fixture("observations_dgs10.csv"),  # present, must NOT be used
    })
    with pytest.raises(FredError) as exc:
        await service.series("DGS10")
    assert exc.value.code is ErrorCode.INVALID_CREDENTIALS


async def test_the_source_block_is_stamped_on_every_payload(patched_fetch, fixture):
    """A caller must never have to infer which endpoint answered — that inference is
    what goes wrong when a key is added or removed and nobody re-reads the docs."""
    patched_fetch({"fredgraph.csv": fixture("observations_dgs10.csv")})
    assert "source" in await service.series("DGS10")
    assert "source" in await service.snapshot(groups=["credit"])
    assert "source" in await service.selftest()


# ------------------------------------------------- metadata honesty

async def test_without_a_key_units_are_null_not_guessed(patched_fetch, fixture):
    """Reporting `units: null` plus a caveat is the honest answer. Defaulting to
    'Percent' would be right for DGS10 and catastrophically wrong for CPIAUCSL (an
    index) and PAYEMS (thousands of persons)."""
    patched_fetch({"fredgraph.csv": fixture("observations_dgs10.csv")})
    result = await service.series("DGS10")
    assert result["units"] is None
    assert result["frequency"] is None
    assert result["seasonal_adjustment"] is None
    assert "Do NOT assume" in result["metadata_caveat"]


async def test_with_a_key_there_is_no_caveat(patched_fetch, fixture, api_key_state):
    """Negative control — a caveat that appears unconditionally teaches readers to
    skip it."""
    api_key_state("test-key")
    patched_fetch({
        "series/observations": fixture("observations_dgs10.json"),
        "fred/series": fixture("series_dgs10.json"),
    })
    assert "metadata_caveat" not in await service.series("DGS10")


# ------------------------------------------------- staleness

def test_staleness_is_unknown_without_a_frequency():
    """Age alone cannot distinguish a discontinued daily series from a perfectly
    current monthly one. Guessing produces either a missed outage or a weekly false
    alarm, and an alarm that cries wolf gets switched off."""
    result = service._staleness(date(2026, 6, 1), None)
    assert result["status"] == "UNKNOWN"
    assert result["age_days"] == 49


def test_a_monthly_series_weeks_old_is_CURRENT_not_stale():
    """CPI for a month publishes mid-way through the next one. Flagging that is the
    cry-wolf failure AUTOMATION_PLAN §5d catalogues."""
    result = service._staleness(date(2026, 6, 1), {"frequency": "Monthly"})
    assert result["status"] == "CURRENT"


def test_core_pce_at_85_days_is_CURRENT_the_live_false_positive():
    """The regression this allowance was widened for, with the REAL numbers.

    Found by the first live run, not by a test: FRED dates a monthly observation to
    the period's START, so core PCE for May is `2026-05-01`. Published at the end of
    June, it reads 85 days old on 2026-07-25 — and the original 60-day allowance
    called it STALE. Two lags stack (period-start dating, then release lag) and the
    first cut counted only the second.
    """
    assert service._staleness(date(2026, 5, 1), {"frequency": "Monthly"})["status"] == "CURRENT"


def test_a_monthly_series_that_has_actually_stopped_is_still_caught():
    """The negative control that keeps the widened allowance honest. Loosening a
    threshold to kill a false positive is only safe if the true positive still fires
    — otherwise a cry-wolf fix has quietly become a blind spot."""
    assert service._staleness(date(2025, 6, 1), {"frequency": "Monthly"})["status"] == "STALE"


def test_gdp_at_205_days_is_CURRENT_the_same_bug_one_frequency_over():
    """Quarterly stacks a third lag term. An observation dated to quarter Q's start
    stays latest until Q+1 PUBLISHES — ~30 days after Q+1 ends. Observed live: GDPC1
    dated 2026-01-01 was still the latest on 2026-07-25, 205 days, entirely healthy.
    """
    assert service._staleness(date(2026, 1, 1), {"frequency": "Quarterly"})["status"] == "CURRENT"


def test_a_quarterly_series_that_has_actually_stopped_is_still_caught():
    """Negative control for the widened quarterly allowance, same as the monthly one."""
    assert service._staleness(date(2025, 1, 1), {"frequency": "Quarterly"})["status"] == "STALE"


def test_a_weekly_series_with_fred_frequency_wording_is_matched():
    """FRED writes 'Weekly, Ending Saturday', not 'Weekly'. An exact-match lookup
    would fall through to UNKNOWN for every weekly series — ICSA included."""
    result = service._staleness(date(2026, 7, 18), {"frequency": "Weekly, Ending Saturday"})
    assert result["status"] == "CURRENT"
    assert result["allowance_days"] == 14


def test_a_daily_series_weeks_old_is_STALE():
    result = service._staleness(date(2026, 6, 1), {"frequency": "Daily"})
    assert result["status"] == "STALE"
    assert "discontinued" in result["note"]


def test_a_daily_series_over_a_weekend_is_still_CURRENT():
    """The allowance has to clear a normal weekend plus a holiday, or every Monday
    morning run reports the entire rates group stale."""
    assert service._staleness(date(2026, 7, 17), {"frequency": "Daily"})["status"] == "CURRENT"


# ------------------------------------------------- changes

def _rows(pairs):
    return [{"date": d, "value": v, "realtime_start": None} for d, v in pairs]


def test_a_change_reports_the_date_it_actually_compared_against():
    """A 1-month change quietly measured over a different span is a wrong number that
    reads as right. The dates and `actual_span_days` are how a reader notices."""
    rows = _rows([("2026-05-01", 4.00), ("2026-06-20", 4.20), ("2026-07-15", 4.55)])
    changes = service._changes(rows)
    assert changes["1m"]["requested_date"] == "2026-06-15"
    assert changes["1m"]["from_date"] == "2026-06-20"
    assert changes["1m"]["actual_span_days"] == 25
    assert changes["1m"]["change_abs"] == pytest.approx(0.35)


def test_the_nearest_observation_wins_even_when_it_is_slightly_LATER():
    """The alternative rule ('most recent at or before the target') would pick
    2026-05-01 here — measuring a 75-day change and labelling it `1m`, because the
    much closer observation sits five days on the wrong side of the target. The rule
    that looks more conservative produces the wronger number on sparse series."""
    rows = _rows([("2026-05-01", 4.00), ("2026-06-20", 4.20), ("2026-07-15", 4.55)])
    assert service._changes(rows)["1m"]["from_date"] == "2026-06-20"


def test_a_window_the_series_cannot_answer_is_REFUSED_not_mislabelled():
    """A sparse series asked for a 1-week change cannot answer it.

    Reporting the nearest observation anyway would put a 6-month move in a row
    labelled `1w`. Fail-closed instead — the same rule the money path uses for an
    unverifiable condition: refuse, never 'probably fine'. The nearest span is still
    reported, so nothing is hidden.
    """
    rows = _rows([("2026-01-15", 4.00), ("2026-07-15", 4.55)])
    entry = service._changes(rows)["1w"]
    assert entry["status"] == "UNAVAILABLE"
    assert entry["nearest_span_days"] == 181
    assert "change_abs" not in entry


def test_a_1y_window_is_not_answered_by_a_1_day_old_observation():
    """The regression that made this rule necessary: 'nearest' will always find
    SOMETHING, so without a tolerance a 1-day move gets reported under `1y` — which
    on a dashboard reads as 'the year was quiet'."""
    rows = _rows([("2026-07-14", 4.58), ("2026-07-15", 4.55)])
    assert service._changes(rows)["1y"]["status"] == "UNAVAILABLE"


def test_a_span_close_to_the_requested_window_is_accepted():
    """Negative control: a rule that refuses on ordinary weekends and holidays would
    empty the dashboard. A 1m change measured over 29 days is fine."""
    rows = _rows([("2026-06-16", 4.20), ("2026-07-15", 4.55)])
    entry = service._changes(rows)["1m"]
    assert entry["actual_span_days"] == 29
    assert entry["change_abs"] == pytest.approx(0.35)


def test_change_abs_is_in_the_series_own_units():
    """For every rate and OAS here that means percentage POINTS. A HY OAS change_abs
    of 0.75 is a 75bp widening, not 75%."""
    rows = _rows([("2026-06-15", 3.00), ("2026-07-15", 3.75)])
    changes = service._changes(rows)
    assert changes["1m"]["change_abs"] == pytest.approx(0.75)
    assert changes["1m"]["change_pct_relative"] == pytest.approx(25.0)


def test_an_unreachable_window_is_UNAVAILABLE_not_zero():
    """No prior observation must never read as 'no change'."""
    rows = _rows([("2026-07-14", 4.58), ("2026-07-15", 4.55)])
    changes = service._changes(rows)
    assert changes["1y"]["status"] == "UNAVAILABLE"
    assert "change_abs" not in changes["1y"]


def test_gaps_are_excluded_from_arithmetic_but_kept_in_the_series():
    rows = _rows([("2026-06-15", 4.00), ("2026-07-03", None), ("2026-07-15", 4.55)])
    changes = service._changes(rows)
    # The gap must not be selected as the comparison point.
    assert changes["1m"]["from_date"] == "2026-06-15"


# ------------------------------------------------- percentile

def test_percentile_always_reports_n():
    """A percentile over 11 observations is not a percentile in any useful sense, and
    without the count it is indistinguishable from one over 1,300."""
    rows = _rows([(f"2026-0{1 + i // 28}-{1 + i % 28:02d}", float(i)) for i in range(40)])
    result = service._percentile(rows, years=5)
    assert result["n"] == 40
    assert result["percentile"] == pytest.approx(97.5)


def test_percentile_is_unavailable_on_a_thin_window():
    result = service._percentile(_rows([("2026-07-15", 4.55)]), years=5)
    assert result["status"] == "UNAVAILABLE"
    assert result["n"] == 1


# ------------------------------------------------- validation and groups

@pytest.mark.parametrize("bad", ["", "  ", "DGS10; DROP", "../etc/passwd", "DGS 10"])
def test_a_malformed_series_id_is_rejected_before_any_fetch(bad):
    with pytest.raises(FredError) as exc:
        service._validate_series_id(bad)
    assert exc.value.code is ErrorCode.INVALID_PARAMS


def test_the_curated_groups_cover_what_was_commissioned():
    """Rates+curve, credit spreads, inflation and employment — the three the operator
    selected, split so a caller can ask for one."""
    assert set(service.SERIES_GROUPS) == {"rates", "credit", "inflation", "employment"}
    ids = {e["id"] for entries in service.SERIES_GROUPS.values() for e in entries}
    # The rate-shock and credit-spread gauges.
    assert "DGS10" in ids and "BAMLH0A0HYM2" in ids
    # Every entry explains itself: a bare series id is unreadable.
    assert all(
        e.get("why") for entries in service.SERIES_GROUPS.values() for e in entries
    )


def test_the_discontinued_TEDRATE_is_not_in_the_curated_set():
    """TEDRATE was discontinued at the LIBOR sunset in Jan 2022. A discontinued series
    in a dashboard returns real-looking numbers that never change — a silent trap."""
    ids = {e["id"] for entries in service.SERIES_GROUPS.values() for e in entries}
    assert "TEDRATE" not in ids


async def test_an_unknown_group_is_rejected(patched_fetch, fixture):
    patched_fetch({"fredgraph.csv": fixture("observations_dgs10.csv")})
    with pytest.raises(FredError) as exc:
        await service.snapshot(groups=["rates", "nonsense"])
    assert exc.value.code is ErrorCode.INVALID_PARAMS


# ------------------------------------------------- snapshot resilience

async def test_a_dead_series_is_an_error_row_not_a_dropped_one(patched_fetch, fixture):
    """A silently missing series in a risk dashboard is a check the reader believes
    ran. `series_failed` is what makes an incomplete dashboard visible."""
    patched_fetch({"BAMLH0A0HYM2": fixture("observations_dgs10.csv")})
    result = await service.snapshot(groups=["credit"])
    rows = result["groups"]["credit"]
    assert len(rows) == 3  # every series still has a row
    assert result["series_failed_count"] == 2
    assert "BAMLC0A0CM" in result["series_failed"]
    assert all(r.get("why") for r in rows)


# ------------------------------------------------- search

async def test_search_requires_a_key_and_says_so(patched_fetch):
    """A hard MISSING_CREDENTIALS, not a degraded result: the keyless endpoint serves
    a series you can already name but cannot look one up."""
    patched_fetch({})
    with pytest.raises(FredError) as exc:
        await service.search("high yield spread")
    assert exc.value.code is ErrorCode.MISSING_CREDENTIALS
    assert "fredaccount.stlouisfed.org" in exc.value.message


# ------------------------------------------------- selftest

async def test_selftest_range_checks_rather_than_only_parsing(patched_fetch, fixture):
    """A probe that only checks 'it parsed' passes while the column being read
    changes underneath it."""
    patched_fetch({"fredgraph.csv": fixture("observations_dgs10.csv")})
    assert (await service.selftest())["status"] == "ok"

    # Same fetch, same parse, an impossible 10y yield -> must fail.
    patched_fetch({"fredgraph.csv": "observation_date,DGS10\n2026-07-15,455.0\n"})
    with pytest.raises(FredError) as exc:
        await service.selftest()
    assert exc.value.code is ErrorCode.PARSE_FAILED
    assert "outside any plausible range" in exc.value.message


async def test_selftest_says_which_path_it_proved(patched_fetch, fixture):
    """With no key it proves the keyless endpoint only, and must not read as a clean
    bill of health for the server as a whole."""
    patched_fetch({"fredgraph.csv": fixture("observations_dgs10.csv")})
    result = await service.selftest()
    assert result["source"]["path"] == "fredgraph-csv"
    assert "says nothing about whether a key would work" in result["means"]


# ------------------------------------------------- span_mismatch (Correctif #13)

def _span_rows(span_days):
    from datetime import timedelta
    latest = date(2026, 7, 15)
    return _rows([((latest - timedelta(days=span_days)).isoformat(), 4.00), (latest.isoformat(), 4.50)])


def test_monthly_cpi_with_a_missing_month_flags_span_mismatch():
    """CPI-like monthly series: October 2025 is missing around the target, so the 1y
    comparison spans 395 days (2025-09-01 -> 2026-10-01)."""
    rows = _rows([("2025-09-01", 300.0), ("2025-12-01", 302.0), ("2026-03-01", 305.0),
                  ("2026-06-01", 308.0), ("2026-09-01", 311.0), ("2026-10-01", 312.0)])
    entry = service._changes(rows)["1y"]
    assert entry["actual_span_days"] == 395
    assert entry["span_mismatch"] is True


def test_a_regular_monthly_series_does_not_flag_span_mismatch():
    for span in (365, 366):
        assert service._changes(_span_rows(span))["1y"]["span_mismatch"] is False


def test_span_mismatch_boundary_is_seven_days_off():
    assert service._changes(_span_rows(372))["1y"]["span_mismatch"] is False
    assert service._changes(_span_rows(358))["1y"]["span_mismatch"] is False
    assert service._changes(_span_rows(373))["1y"]["span_mismatch"] is True
    assert service._changes(_span_rows(357))["1y"]["span_mismatch"] is True
