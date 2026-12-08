"""Parser tests. The first block is the most important in the package.

A missing macro observation that becomes 0.0 is not a slightly-wrong number: a
high-yield OAS of 0.00% is the most bullish credit reading physically possible,
invented out of an absence, in the very series read to detect a credit-spread
widening.
"""
from __future__ import annotations

import json

import pytest

from value_machine.providers.fred import parsers
from value_machine.providers.fred.errors import ErrorCode, FredError


# ------------------------------------------------- the missing-value contract

@pytest.mark.parametrize("raw", [".", "", " ", "NA", "N/A", None, "not-a-number"])
def test_a_missing_observation_is_none_and_never_zero(raw):
    """`float('.')` raises, so a well-meaning `except: return 0.0` is the natural
    mistake here. It would invent an observation."""
    parsed = parsers.parse_value(raw)
    assert parsed is None
    assert parsed != 0.0


@pytest.mark.parametrize(
    "raw,expected", [("4.55", 4.55), ("0", 0.0), ("-0.42", -0.42), ("1,234.5", 1234.5)]
)
def test_a_real_observation_survives_including_a_genuine_zero(raw, expected):
    """The negative control, and it matters: a REAL 0.0 (T10Y2Y at exactly flat) must
    parse as 0.0 and be distinguishable from a missing one. A parser that mapped both
    to None would lose an inversion crossing."""
    assert parsers.parse_value(raw) == expected


def test_a_real_zero_and_a_missing_value_are_distinguishable():
    assert parsers.parse_value("0") == 0.0
    assert parsers.parse_value(".") is None
    assert parsers.parse_value("0") is not None


# ------------------------------------------------- JSON observations

def test_json_observations_parse_with_the_holiday_gap_intact(fixture):
    rows = parsers.parse_observations_json(fixture("observations_dgs10.json"))
    assert len(rows) == 8
    gap = next(r for r in rows if r["date"] == "2026-07-03")
    assert gap["value"] is None
    assert rows[-1]["value"] == 4.55
    # The vintage is carried through: reading a revised series at today's vintage is
    # look-ahead bias, and the only defence is being able to see which one you got.
    assert rows[-1]["realtime_start"] == "2026-07-25"


def test_json_without_an_observations_array_raises():
    with pytest.raises(FredError) as exc:
        parsers.parse_observations_json(json.dumps({"count": 0}))
    assert exc.value.code is ErrorCode.PARSE_FAILED


def test_json_malformed_raises_parse_failed():
    with pytest.raises(FredError) as exc:
        parsers.parse_observations_json("<html>error</html>")
    assert exc.value.code is ErrorCode.PARSE_FAILED


# ------------------------------------------------- CSV observations

def test_csv_observations_parse_with_the_blank_gap_intact(fixture):
    """fredgraph writes a missing value as an EMPTY field, not a dot. Both spellings
    of absence have to land on None."""
    rows = parsers.parse_observations_csv(fixture("observations_dgs10.csv"))
    assert len(rows) == 8
    assert next(r for r in rows if r["date"] == "2026-07-03")["value"] is None
    assert rows[-1]["value"] == 4.55


def test_csv_reports_no_vintage_rather_than_omitting_the_field(fixture):
    """Explicitly None, so a consumer sees 'unknown' instead of treating the keyless
    path as if it had answered the vintage question."""
    rows = parsers.parse_observations_csv(fixture("observations_dgs10.csv"))
    assert all("realtime_start" in r and r["realtime_start"] is None for r in rows)


def test_csv_reads_the_value_column_positionally():
    """The header is `observation_date,<SERIES_ID>` — the column is NAMED after the
    series, so a hardcoded column name works for exactly one series."""
    rows = parsers.parse_observations_csv(
        "observation_date,BAMLH0A0HYM2\n2026-07-15,3.21\n"
    )
    assert rows[0]["value"] == 3.21


def test_csv_tolerates_the_byte_order_mark():
    rows = parsers.parse_observations_csv("﻿observation_date,DGS10\n2026-07-15,4.55\n")
    assert rows[0]["value"] == 4.55


def test_an_html_error_page_reaching_the_csv_parser_raises():
    """A bad series id returns an HTML page, not an empty CSV. Without this check it
    would parse to zero rows and read as 'this series has no data'."""
    with pytest.raises(FredError) as exc:
        parsers.parse_observations_csv("<!DOCTYPE html><html><body>Not found</body></html>")
    assert exc.value.code is ErrorCode.PARSE_FAILED


def test_a_header_with_no_rows_raises_rather_than_returning_empty():
    with pytest.raises(FredError):
        parsers.parse_observations_csv("observation_date,DGS10\n")


# ------------------------------------------------- metadata

def test_series_metadata_carries_the_three_interpretive_fields(fixture):
    """Units, frequency and seasonal adjustment are what make a number mean anything.
    Without them, comparing DGS10 to CPIAUCSL is arithmetic on unrelated quantities
    that produces a number rather than an error."""
    meta = parsers.parse_series_metadata(fixture("series_dgs10.json"))
    assert meta["series_id"] == "DGS10"
    assert meta["units"] == "Percent"
    assert meta["frequency"] == "Daily"
    assert meta["seasonal_adjustment"] == "Not Seasonally Adjusted"
    assert meta["last_updated"].startswith("2026-07-16")


def test_metadata_reads_freds_doubled_s_spelling(fixture):
    """FRED's array really is `seriess`. 'Correcting' it silently returns nothing."""
    raw = json.loads(fixture("series_dgs10.json"))
    raw["series"] = raw.pop("seriess")  # the spelling someone would "fix" it to
    with pytest.raises(FredError) as exc:
        parsers.parse_series_metadata(json.dumps(raw))
    assert exc.value.code is ErrorCode.PARSE_FAILED


def test_search_results_are_capped_and_shaped():
    payload = json.dumps({"seriess": [
        {"id": f"S{i}", "title": f"series {i}", "units": "Percent", "popularity": i}
        for i in range(20)
    ]})
    results = parsers.parse_series_search(payload, limit=3)
    assert len(results) == 3
    assert results[0]["series_id"] == "S0"
