"""Defensive JSON/CSV -> dict. Raise PARSE_FAILED on structural surprises.

**The single most important line in this package is that a missing observation
becomes ``None`` and never ``0.0``.**

FRED writes a missing value as ``"."`` in the JSON API and as an empty field in the
CSV. Both are extremely easy to coerce to zero — `float(".")` raises, so a
well-meaning `try/except: return 0.0` is a natural-looking mistake — and the result
is catastrophic in exactly the series this server exists for: a missing high-yield
OAS reading as a **0.00% credit spread** is not a slightly-off number, it is the
most bullish credit reading physically possible, produced by an absence. The same
absence in `DGS10` is a 0% ten-year yield.

Holidays alone guarantee this path is hit constantly: every daily rate series has a
blank row on every market holiday.
"""
from __future__ import annotations

import csv
import io
import json
from typing import Any, Optional

from .errors import ErrorCode, FredError

# The tokens FRED uses for "no observation". Anything in here is an ABSENCE, and an
# absence is None. Never 0, never carried forward from the previous row, never
# dropped silently — a caller computing a change across a gap must be able to see it.
_MISSING_TOKENS = frozenset({".", "", "NA", "N/A", "null", "None"})


def parse_value(raw: Any) -> Optional[float]:
    """FRED observation value -> float, or None when the observation is missing."""
    if raw is None:
        return None
    text = str(raw).strip()
    if text in _MISSING_TOKENS:
        return None
    try:
        return float(text.replace(",", ""))
    except ValueError:
        # An unparseable value is still an ABSENCE, not a zero. Returning None keeps
        # the row visible in the series with a null, which is honest; returning 0.0
        # would invent an observation.
        return None


def parse_observations_json(payload: str) -> list[dict[str, Any]]:
    """Parse the official API's ``/fred/series/observations`` response."""
    try:
        raw = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise FredError(
            ErrorCode.PARSE_FAILED, f"FRED observations are not valid JSON: {exc}"
        ) from exc
    if not isinstance(raw, dict) or "observations" not in raw:
        raise FredError(
            ErrorCode.PARSE_FAILED,
            "FRED response has no `observations` array — this is not an observations "
            "document.",
        )
    rows = raw.get("observations")
    if not isinstance(rows, list):
        raise FredError(
            ErrorCode.PARSE_FAILED,
            f"`observations` should be a list, got {type(rows).__name__}.",
        )

    parsed: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict) or "date" not in row:
            continue
        parsed.append({
            "date": row["date"],
            "value": parse_value(row.get("value")),
            # realtime_start is the VINTAGE: when this value was the current one.
            # Carried through because a revised series read at today's vintage is
            # look-ahead bias in any backtest, and the only defence is being able
            # to see which vintage you got.
            "realtime_start": row.get("realtime_start"),
        })
    return parsed


def parse_observations_csv(payload: str) -> list[dict[str, Any]]:
    """Parse the keyless ``fredgraph.csv`` response.

    The header is ``observation_date,<SERIES_ID>`` — the value column is named after
    the series, so it is read positionally rather than by a hardcoded name.
    """
    text = payload.lstrip("﻿")  # fredgraph serves a BOM
    reader = csv.reader(io.StringIO(text))
    try:
        header = next(reader)
    except StopIteration:
        raise FredError(
            ErrorCode.PARSE_FAILED, "fredgraph returned an empty document."
        ) from None
    if len(header) < 2:
        raise FredError(
            ErrorCode.PARSE_FAILED,
            f"fredgraph header should be 'observation_date,<SERIES_ID>', got {header!r}. "
            "An HTML error page reaching this parser looks exactly like this.",
        )

    parsed: list[dict[str, Any]] = []
    for row in reader:
        if len(row) < 2 or not row[0].strip():
            continue
        parsed.append({
            "date": row[0].strip(),
            "value": parse_value(row[1]),
            # The keyless endpoint carries no vintage information at all. Explicitly
            # None rather than absent, so a consumer sees "unknown" instead of
            # silently treating this path as if it had answered the question.
            "realtime_start": None,
        })
    if not parsed:
        raise FredError(
            ErrorCode.PARSE_FAILED,
            "fredgraph returned a header but no observation rows. A bad series id "
            "returns an HTML page rather than an empty CSV, so this is a format "
            "problem rather than an empty window.",
        )
    return parsed


def parse_series_metadata(payload: str) -> dict[str, Any]:
    """Parse the official API's ``/fred/series`` response (one series' metadata)."""
    try:
        raw = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise FredError(
            ErrorCode.PARSE_FAILED, f"FRED series metadata is not valid JSON: {exc}"
        ) from exc
    entries = raw.get("seriess") if isinstance(raw, dict) else None  # sic — FRED's spelling
    if not isinstance(entries, list) or not entries:
        raise FredError(
            ErrorCode.PARSE_FAILED,
            "FRED series response has no `seriess` array. (The doubled 's' is FRED's "
            "own spelling, not a typo here — correcting it silently returns nothing.)",
        )
    entry = entries[0]
    return {
        "series_id": entry.get("id"),
        "title": entry.get("title"),
        # The three fields that make a number interpretable. Without them, comparing
        # DGS10 (percent) to CPIAUCSL (index 1982-84=100) is arithmetic on unrelated
        # quantities that produces a number rather than an error.
        "units": entry.get("units"),
        "units_short": entry.get("units_short"),
        "frequency": entry.get("frequency"),
        "seasonal_adjustment": entry.get("seasonal_adjustment"),
        "observation_start": entry.get("observation_start"),
        "observation_end": entry.get("observation_end"),
        "last_updated": entry.get("last_updated"),
        "popularity": entry.get("popularity"),
        "notes": entry.get("notes"),
    }


def parse_series_search(payload: str, limit: int = 10) -> list[dict[str, Any]]:
    """Parse ``/fred/series/search`` into a short, self-sufficient result list."""
    try:
        raw = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise FredError(
            ErrorCode.PARSE_FAILED, f"FRED search is not valid JSON: {exc}"
        ) from exc
    entries = raw.get("seriess") if isinstance(raw, dict) else None
    if not isinstance(entries, list):
        raise FredError(
            ErrorCode.PARSE_FAILED, "FRED search response has no `seriess` array."
        )
    return [
        {
            "series_id": e.get("id"),
            "title": e.get("title"),
            "units": e.get("units"),
            "frequency": e.get("frequency"),
            "seasonal_adjustment": e.get("seasonal_adjustment"),
            "observation_end": e.get("observation_end"),
            "popularity": e.get("popularity"),
        }
        for e in entries[:limit]
        if isinstance(e, dict)
    ]
