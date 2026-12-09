"""Business logic: resolve the path, fetch, parse, and compute the things a macro
series is actually consulted for.

A raw observation list rarely answers the question that was asked. "Has the spread
widened?" and "is this level unusual?" are the usual questions, so :func:`snapshot`
computes changes over standard windows and a historical percentile alongside the level.
That arithmetic lives here in code (CLAUDE.md rule 1): *arithmetic is not something an
LLM should be doing by feel.*

Two properties are surfaced rather than smoothed over, because both silently produce
confident nonsense:

  * **Gaps are visible.** A change is computed against the nearest observation at or
    before the target date, and the ACTUAL date used is reported. A 1-month change
    quietly measured over 6 weeks because of a data gap is a wrong number that looks
    right.
  * **Staleness is judged against FREQUENCY, or not at all.** CPI is released in the
    middle of the following month, so a 40-day-old monthly observation is perfectly
    current while a 40-day-old daily one means the series stopped. Without an API key
    the frequency is unknown, so staleness reads UNKNOWN instead of guessing — the
    same fail-closed discipline the rest of this repo uses for unverifiable
    conditions.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from typing import Any

from . import parsers, provider
from .errors import ErrorCode, FredError

# ---------------------------------------------------------------------------------
# The curated groups
# ---------------------------------------------------------------------------------
#
# Chosen so the usual macro questions are checkable NUMERICALLY: a rate shock, a
# credit-spread widening, and the broader macro regime. Every entry carries a `why`
# because a bare series id is unreadable —
# BAMLH0A3HYC means nothing until you know it is the stress canary.

SERIES_GROUPS: dict[str, list[dict[str, str]]] = {
    "rates": [
        {"id": "DGS10", "why": "10y Treasury — the discount rate under every long-duration equity"},
        {"id": "DGS2", "why": "2y Treasury — the policy-expectations end of the curve"},
        {"id": "DGS3MO", "why": "3m bill — the front end / cash alternative"},
        {"id": "T10Y2Y", "why": "10y-2y spread — the classic inversion gauge; negative = inverted"},
        {"id": "T10Y3M", "why": "10y-3m spread — the inversion the Fed's own research prefers"},
        {"id": "FEDFUNDS", "why": "effective fed funds — realized policy rate (monthly)"},
        {"id": "SOFR", "why": "secured overnight financing rate — the LIBOR successor"},
    ],
    "credit": [
        {"id": "BAMLH0A0HYM2", "why": "US high-yield OAS — THE credit-stress gauge"},
        {"id": "BAMLC0A0CM", "why": "US investment-grade OAS — stress reaching high-quality credit"},
        {"id": "BAMLH0A3HYC", "why": "CCC & lower OAS — the canary; moves first and hardest"},
    ],
    "inflation": [
        {"id": "CPIAUCSL", "why": "CPI all items, SA — an INDEX (1982-84=100), not a rate"},
        {"id": "CPILFESL", "why": "core CPI (ex food & energy), SA — also an index"},
        {"id": "PCEPILFE", "why": "core PCE price index — the Fed's actual target measure"},
    ],
    "employment": [
        {"id": "UNRATE", "why": "unemployment rate, percent"},
        {"id": "PAYEMS", "why": "nonfarm payrolls — THOUSANDS of persons, and heavily revised"},
        {"id": "ICSA", "why": "initial jobless claims, weekly — the highest-frequency labour signal"},
    ],
}

# Windows for the change computation. Trading-day-ish approximations in CALENDAR
# days, because the observation index is calendar-dated and a business-day offset
# would silently shift on holidays.
_CHANGE_WINDOWS: dict[str, int] = {"1w": 7, "1m": 30, "3m": 91, "1y": 365}

# How far the observation actually used may sit from the requested window before the
# change is refused rather than reported. Half the window is generous enough not to
# fire on ordinary weekends and holidays (a `1w` change measured over 10 days is
# fine), and tight enough to catch a monthly series being asked for a weekly change.
_SPAN_TOLERANCE = 0.5

# Beyond this many days of gap between the span actually measured and the requested
# window, a change that IS reported (inside the refusal tolerance) carries
# `span_mismatch: true`, so a reader sees that a "1y" number spans e.g. 395 days.
# A display constant, not a measurement parameter: it flags, never refuses, and changes no
# number. Frozen as of 0.1.2 in docs/REGISTER.md, "Serveur MCP 0.1.2 - constantes d'affichage".
_SPAN_MISMATCH_DAYS = 7

# How old the latest observation may be before it is suspicious, BY FREQUENCY.
#
# These allowances have to cover TWO lags stacked on top of each other, and missing
# the first is what made the first cut of this table wrong:
#
#   1. **FRED dates a period observation to the period's START.** Core PCE for the
#      month of May is dated 2026-05-01, not 2026-05-31. So a monthly series is
#      already ~30 days "old" the instant its period ends.
#   2. **Then the release lag.** CPI publishes ~2 weeks after the month ends; core
#      PCE ~4 weeks; some series longer.
#
# Stacked, a perfectly current monthly series routinely reads 85+ days old — which
# the original 60-day allowance flagged as STALE on the very first live run
# (PCEPILFE, 2026-05-01, published end of June, 85 days, entirely healthy). That is
# the cry-wolf failure AUTOMATION_PLAN §5d catalogues, and a guard that fires on
# healthy data gets switched off, taking the real alarms with it.
#
# So these are deliberately loose. This check exists to catch a series that has
# STOPPED PUBLISHING — a discontinued series quietly returning the same numbers
# forever — not to police release schedules.
_MAX_AGE_BY_FREQUENCY: dict[str, int] = {
    "daily": 7,          # weekend + a holiday
    "business daily": 7,
    "weekly": 14,        # dated to the week ending; released within days
    "biweekly": 30,
    "monthly": 95,       # ~30 (period-start dating) + up to ~60 (release lag)
    # Quarterly stacks a THIRD term the other rows do not. An observation dated to
    # quarter Q's start stays the latest until Q+1's data publishes, which is ~30
    # days after Q+1 ENDS: 90 (Q) + 90 (Q+1) + 30 = ~210 days at the worst point in
    # the cycle. Observed live: GDPC1 dated 2026-01-01 was still the latest on
    # 2026-07-25 — 205 days — and a 200-day allowance called it STALE. Same
    # period-start bug as the monthly row, one frequency over, caught the same way.
    "quarterly": 230,
    "semiannual": 500,
    "annual": 800,
}

_DEFAULT_PERCENTILE_YEARS = 5.0


def _today() -> date:
    return datetime.now(UTC).date()


def _parse_date(raw: str | None) -> date | None:
    if not raw:
        return None
    try:
        return datetime.strptime(raw[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _validate_series_id(series_id: str) -> str:
    sid = (series_id or "").strip().upper()
    if not sid:
        raise FredError(ErrorCode.INVALID_PARAMS, "series_id must be a non-empty string.")
    # FRED ids are alphanumeric with occasional underscores. Rejecting anything else
    # here keeps a path separator or a query character out of a URL the provider
    # builds, on top of the provider's fixed-host rule.
    if not all(c.isalnum() or c == "_" for c in sid):
        raise FredError(
            ErrorCode.INVALID_PARAMS,
            f"{series_id!r} is not a valid FRED series id (letters, digits and "
            "underscores only). Use fred_search to find one.",
        )
    return sid


# ---------------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------------

async def _observations(
    series_id: str, start: date | None, end: date | None
) -> list[dict[str, Any]]:
    """Fetch observations on whichever path the CONFIGURATION selects.

    Not whichever path happens to work — see provider.py's docstring. A failure on
    the configured path propagates rather than quietly becoming a thinner answer.
    """
    if provider.has_api_key():
        params: dict[str, Any] = {"series_id": series_id, "sort_order": "asc"}
        if start:
            params["observation_start"] = start.isoformat()
        if end:
            params["observation_end"] = end.isoformat()
        payload = await provider.get_provider().fetch(
            "fred/series/observations", host="api", params=params,
            fresh_ttl=provider.TTL_OBSERVATIONS,
        )
        return parsers.parse_observations_json(payload)

    params = {"id": series_id}
    if start:
        params["cosd"] = start.isoformat()
    if end:
        params["coed"] = end.isoformat()
    payload = await provider.get_provider().fetch(
        "graph/fredgraph.csv", host="graph", params=params,
        fresh_ttl=provider.TTL_OBSERVATIONS,
    )
    return parsers.parse_observations_csv(payload)


async def _metadata(series_id: str) -> dict[str, Any] | None:
    """Series metadata, or None when no key is configured.

    None means UNKNOWN, and every caller must treat it that way — the whole point of
    returning None rather than a dict of empty strings is that a downstream `.get`
    cannot mistake "not asked" for "asked and empty".
    """
    if not provider.has_api_key():
        return None
    payload = await provider.get_provider().fetch(
        "fred/series", host="api", params={"series_id": series_id},
        fresh_ttl=provider.TTL_METADATA,
    )
    return parsers.parse_series_metadata(payload)


# ---------------------------------------------------------------------------------
# Computation
# ---------------------------------------------------------------------------------

def _observed(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rows that carry a real observation. Nulls are excluded from ARITHMETIC but
    remain in the returned series, so a caller can still see the gaps."""
    return [r for r in rows if r.get("value") is not None]


def _nearest_observation(
    rows: list[dict[str, Any]], target: date
) -> dict[str, Any] | None:
    """The real observation whose date is NEAREST ``target``, on either side.

    Nearest rather than "most recent at or before", and the difference is not
    cosmetic. With observations at 2026-05-01 and 2026-06-20 and a target of
    2026-06-15, at-or-before picks 05-01 — measuring a **75-day** change and labelling
    it `1m`, because the closer observation happens to sit five days on the wrong
    side. Nearest picks 06-20 and measures 25 days.

    Neither is exact, which is why the caller reports the span it actually got. But
    at-or-before degrades WORSE the sparser the series, and a monthly series is
    exactly where a `1w` or `1m` window lands between observations — so the rule that
    looks more conservative is the one that silently produces the wronger number.

    (This is not point-in-time reconstruction: a change "over the last month" may
    legitimately reference an observation slightly after the target. Anything needing
    true vintages must read `realtime_start`, which the API path carries.)
    """
    best: dict[str, Any] | None = None
    best_distance: int | None = None
    for row in rows:
        row_date = _parse_date(row.get("date"))
        if row_date is None:
            continue
        distance = abs((row_date - target).days)
        if best_distance is None or distance < best_distance:
            best, best_distance = row, distance
    return best


def _changes(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Change over each standard window, reporting the date actually compared against.

    `as_of_date` is not decoration. A 1-month change measured against an observation
    six weeks old — because the series had a gap, or is monthly and the window is
    shorter than its period — is a wrong number that reads as right. Surfacing the
    date is what lets a reader notice.
    """
    observed = _observed(rows)
    if not observed:
        return {}
    latest = observed[-1]
    latest_date = _parse_date(latest["date"])
    if latest_date is None:
        return {}

    out: dict[str, Any] = {}
    for label, days in _CHANGE_WINDOWS.items():
        target = latest_date - timedelta(days=days)
        prior = _nearest_observation(observed[:-1], target)
        if prior is None:
            out[label] = {
                "status": "UNAVAILABLE",
                "reason": f"no other observation to compare against for {label}",
            }
            continue
        prior_date = _parse_date(prior["date"])
        actual_span = (latest_date - prior_date).days if prior_date else None
        # Beyond this tolerance the number would be mislabelled, so it is REFUSED
        # rather than warned about. A `1y` row showing a change that is really a
        # 1-day move is wrong in the one direction that matters on a dashboard: it
        # reads as "the year was quiet". The nearest available span is reported so
        # nothing is hidden — the caller can ask for a window the series can answer.
        # Fail-closed, the same rule the money path uses for an unverifiable
        # condition: refuse, never "probably fine".
        if actual_span is None or abs(actual_span - days) > days * _SPAN_TOLERANCE:
            out[label] = {
                "status": "UNAVAILABLE",
                "reason": (
                    f"the nearest observation is {actual_span} days from the latest, "
                    f"not the requested {days} — this series cannot answer a {label} "
                    "change (it is lower frequency than the window, or has a gap "
                    "there). Reporting it anyway would mislabel the number."
                ),
                "nearest_span_days": actual_span,
                "nearest_date": prior["date"],
            }
            continue
        prior_value = prior["value"]
        change = latest["value"] - prior_value
        entry: dict[str, Any] = {
            # In the SERIES' OWN units. For a series already expressed in percent
            # (every rate and every OAS here) this is percentage POINTS, which is the
            # number a "spread widened by X" statement means. Naming it `_abs` rather
            # than `_pct` is what keeps those two from being confused.
            "change_abs": round(change, 6),
            "change_pct_relative": (
                round(change / prior_value * 100, 4) if prior_value else None
            ),
            "from_value": prior_value,
            "from_date": prior["date"],
            "requested_date": target.isoformat(),
            # The window actually measured. A `1m` change computed over 75 days
            # because the series is monthly is a wrong number that reads as right,
            # and this field is the only thing that reveals it.
            "actual_span_days": actual_span,
            "span_mismatch": abs(actual_span - days) > _SPAN_MISMATCH_DAYS,
        }
        out[label] = entry
    return out


def _percentile(rows: list[dict[str, Any]], years: float) -> dict[str, Any]:
    """Where the latest value sits in its own recent history.

    Reports `n`, always. A percentile over 11 observations is not a percentile in any
    useful sense, and without the count it is indistinguishable from one over 1,300.
    """
    observed = _observed(rows)
    if not observed:
        return {"status": "UNAVAILABLE", "reason": "no observations"}
    latest = observed[-1]
    latest_date = _parse_date(latest["date"])
    if latest_date is None:
        return {"status": "UNAVAILABLE", "reason": "unparseable latest date"}

    cutoff = latest_date - timedelta(days=int(years * 365.25))
    window = [
        r for r in observed
        if (d := _parse_date(r["date"])) is not None and d >= cutoff
    ]
    if len(window) < 2:
        return {
            "status": "UNAVAILABLE",
            "reason": f"only {len(window)} observation(s) in the {years}y window",
            "n": len(window),
        }
    values = sorted(r["value"] for r in window)
    below = sum(1 for v in values if v < latest["value"])
    return {
        "percentile": round(below / len(values) * 100, 1),
        "n": len(values),
        "window_years": years,
        "min": values[0],
        "max": values[-1],
        "median": values[len(values) // 2],
    }


def _staleness(
    latest_date: date | None, metadata: dict[str, Any] | None
) -> dict[str, Any]:
    """Is the latest observation as recent as this series' schedule implies?

    UNKNOWN without metadata, deliberately. A daily series 40 days stale has stopped
    publishing; a monthly one 40 days stale is simply current, because CPI for month
    M is released in the middle of M+1. Guessing between those two produces either a
    missed outage or a weekly false alarm, and a guard that cries wolf gets switched
    off — AUTOMATION_PLAN §5d's lesson, applied before it can happen.
    """
    if latest_date is None:
        return {"status": "UNAVAILABLE", "reason": "no observations"}
    age = (_today() - latest_date).days
    if metadata is None or not metadata.get("frequency"):
        # Two ways to reach here, and they need DIFFERENT advice. Keyless is permanent
        # and the fix is a key; a metadata fetch that failed on a keyed server is
        # transient and the fix is a retry. Telling the second reader to "Set
        # FRED_API_KEY" sends them to fix a key that is already set — the same mistake
        # the `metadata_status` split in `series()` exists to avoid, and it lived one
        # function away, unfixed, until a review caught it.
        remedy = (
            "Set FRED_API_KEY to resolve this."
            if not provider.has_api_key()
            else "A key IS configured, so this is a transient metadata-fetch failure "
                 "rather than a configuration gap — retry."
        )
        return {
            "status": "UNKNOWN",
            "age_days": age,
            "reason": (
                "the series' publication frequency is unresolved, and age alone cannot "
                "distinguish a discontinued daily series from a perfectly current "
                f"monthly one. {remedy}"
            ),
        }
    frequency = str(metadata["frequency"]).strip().lower()
    allowance = next(
        (v for k, v in _MAX_AGE_BY_FREQUENCY.items() if frequency.startswith(k)), None
    )
    if allowance is None:
        return {"status": "UNKNOWN", "age_days": age, "frequency": metadata["frequency"],
                "reason": f"unrecognized frequency {metadata['frequency']!r}"}
    return {
        "status": "STALE" if age > allowance else "CURRENT",
        "age_days": age,
        "frequency": metadata["frequency"],
        "allowance_days": allowance,
        "note": (
            "STALE here means the series has not published on its own schedule — "
            "possibly discontinued. It does NOT mean the data is wrong."
            if age > allowance else
            "Release lag is normal and already accounted for: a monthly series is "
            "expected to be weeks old."
        ),
    }


# ---------------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------------

async def series(
    series_id: str,
    years: float = 1.0,
    percentile_years: float = _DEFAULT_PERCENTILE_YEARS,
    response_format: str = "concise",
) -> dict[str, Any]:
    """One series: observations, metadata where available, changes and percentile."""
    sid = _validate_series_id(series_id)
    if years <= 0:
        raise FredError(ErrorCode.INVALID_PARAMS, "years must be greater than 0.")

    # Fetch enough history to compute the percentile, not merely the display window.
    fetch_years = max(years, percentile_years)
    start = _today() - timedelta(days=int(fetch_years * 365.25))
    # `return_exceptions=True` is load-bearing, not defensive habit. These two hit DIFFERENT
    # endpoints, and only the observations are essential: metadata is Optional everywhere
    # downstream (`(metadata or {}).get(...)`, `_staleness` returns UNKNOWN on None), which is
    # exactly the keyless path's normal state. Without this, a transient 429/5xx on /fred/series
    # discards observations that fetched perfectly — and because `snapshot()` turns any raised
    # error into an error ROW, one metadata hiccup can blank a whole 16-series macro board.
    # Degrade the optional half; never lose the essential one.
    rows_r, meta_r = await asyncio.gather(
        _observations(sid, start, None), _metadata(sid), return_exceptions=True
    )
    if isinstance(rows_r, BaseException):
        raise rows_r  # observations are the payload; nothing to degrade to
    rows = rows_r
    metadata: dict[str, Any] | None
    metadata_error: str | None = None
    if isinstance(meta_r, BaseException):
        metadata = None
        metadata_error = (
            f"series metadata was unavailable this call ({type(meta_r).__name__}); units, "
            "frequency and seasonal adjustment are UNRESOLVED rather than absent, and staleness "
            "reads UNKNOWN. The observations below are unaffected."
        )
    else:
        metadata = meta_r
    observed = _observed(rows)
    if not observed:
        raise FredError(
            ErrorCode.NO_RESULTS,
            f"{sid} returned no real observations since {start}. Every row in the "
            "window is a gap, which usually means the series is discontinued or the "
            "window predates its start.",
        )

    latest = observed[-1]
    display_cutoff = _today() - timedelta(days=int(years * 365.25))
    display = [
        r for r in rows
        if (d := _parse_date(r["date"])) is not None and d >= display_cutoff
    ]

    payload: dict[str, Any] = {
        "series_id": sid,
        "source": provider.describe_source(),
        "title": (metadata or {}).get("title"),
        # Explicitly null on the keyless path rather than absent: a consumer sees
        # "unknown", which is the honest answer, instead of a missing key it might
        # treat as a default.
        "units": (metadata or {}).get("units"),
        "frequency": (metadata or {}).get("frequency"),
        "seasonal_adjustment": (metadata or {}).get("seasonal_adjustment"),
        "last_updated": (metadata or {}).get("last_updated"),
        "latest": {"date": latest["date"], "value": latest["value"]},
        "staleness": _staleness(_parse_date(latest["date"]), metadata),
        "changes": _changes(rows),
        "percentile": _percentile(rows, percentile_years),
        "observations_returned": len(display),
        "gaps_in_window": sum(1 for r in display if r["value"] is None),
        "note": _INTERPRETATION_NOTE,
    }
    if metadata is None:
        # Two DIFFERENT states, deliberately not collapsed into one message. Keyless is the
        # expected, permanent condition; a failed fetch on the keyed path is a transient fault the
        # caller may want to retry, and reporting it as "set FRED_API_KEY" would send them to fix
        # a key that is already set.
        payload["metadata_caveat"] = metadata_error or (
            "units / frequency / seasonal_adjustment are UNKNOWN on the keyless path. "
            "Do NOT assume this series is in percent — CPIAUCSL is an index and "
            "PAYEMS is thousands of persons. Set FRED_API_KEY to resolve them."
        )
        payload["metadata_status"] = "FETCH_FAILED" if metadata_error else "NOT_CONFIGURED"
    if response_format == "detailed":
        payload["observations"] = display
    return payload


async def snapshot(
    groups: list[str] | None = None,
    percentile_years: float = _DEFAULT_PERCENTILE_YEARS,
) -> dict[str, Any]:
    """The macro dashboard: level, changes and percentile for each curated series.

    This is the tool a macro reader wants — it answers "did anything
    move" in one call instead of a series-by-series interrogation.
    """
    requested = [g.strip().lower() for g in (groups or list(SERIES_GROUPS)) if g.strip()]
    unknown = [g for g in requested if g not in SERIES_GROUPS]
    if unknown:
        raise FredError(
            ErrorCode.INVALID_PARAMS,
            f"unknown group(s) {unknown}; expected any of {sorted(SERIES_GROUPS)}.",
        )

    async def one(entry: dict[str, str]) -> dict[str, Any]:
        try:
            result = await series(
                entry["id"], years=percentile_years, percentile_years=percentile_years
            )
        except FredError as exc:
            # One dead series must not void the dashboard — but it is reported as an
            # error row, never dropped. A silently missing series in a risk dashboard
            # is a check the reader believes ran.
            return {
                "series_id": entry["id"], "why": entry["why"],
                "error": exc.code.value, "message": exc.message,
            }
        row = {
            "series_id": result["series_id"],
            "why": entry["why"],
            "title": result["title"],
            "units": result["units"],
            "latest": result["latest"],
            "staleness": result["staleness"],
            "changes": result["changes"],
            "percentile": result["percentile"],
        }
        # Carry the degradation signal UP. Projecting a fixed subset dropped
        # `metadata_status`/`metadata_caveat`, so a transient /fred/series failure on a
        # KEYED server produced a row indistinguishable from the keyless path — `units:
        # null`, absent from `series_failed`, `series_failed_count: 0`. A reader takes
        # `units: null` as "no key configured", and `units` is what decides whether
        # change_abs 0.75 is 75bp or 75%. That is a loud failure converted into a silent
        # one on the most-called tool — the provider module's docstring names it: "the caller sees numbers, believes they
        # came from the configured source, and never learns the metadata went missing".
        if result.get("metadata_status") == "FETCH_FAILED":
            row["metadata_status"] = result["metadata_status"]
            row["metadata_caveat"] = result.get("metadata_caveat")
        return row

    sections: dict[str, Any] = {}
    for group in requested:
        sections[group] = await asyncio.gather(
            *(one(entry) for entry in SERIES_GROUPS[group])
        )

    failed = [
        row["series_id"]
        for rows in sections.values() for row in rows if row.get("error")
    ]
    # A roll-up beside `series_failed`, not folded into it: these rows DID return
    # observations, so calling them "failed" would be as wrong as calling them clean.
    # The board is complete in levels and incomplete in units, and a reader checking one
    # field must be able to see that without diffing every row.
    degraded = [
        row["series_id"]
        for rows in sections.values() for row in rows
        if row.get("metadata_status") == "FETCH_FAILED"
    ]
    payload = {
        "source": provider.describe_source(),
        "as_of": _today().isoformat(),
        "groups": sections,
        "series_failed": failed,
        "series_failed_count": len(failed),
        "note": _INTERPRETATION_NOTE,
        "reading_guide": (
            "`change_abs` is in the series' OWN units — for every rate and OAS here "
            "that is percentage POINTS, so a HY OAS `change_abs` of 0.75 is a 75bp "
            "widening. `percentile` is where the latest level sits in its own recent "
            "history; check `n` before trusting it. An inverted curve is T10Y2Y or "
            "T10Y3M below zero."
        ),
    }
    if degraded:
        payload["metadata_degraded"] = degraded
        payload["metadata_degraded_note"] = (
            "These series returned OBSERVATIONS but their metadata fetch failed this "
            "call, so their `units` are null despite a key being configured. Do NOT "
            "read that null as 'no API key' and do NOT compare their `change_abs` "
            "across series until units are resolved — retry, or read the per-row "
            "`metadata_caveat`."
        )
    return payload


async def search(text: str, limit: int = 10) -> dict[str, Any]:
    """Find a series id by text. Requires an API key — there is no keyless search."""
    query = (text or "").strip()
    if not query:
        raise FredError(ErrorCode.INVALID_PARAMS, "text must be a non-empty string.")
    if not provider.has_api_key():
        raise FredError(
            ErrorCode.MISSING_CREDENTIALS,
            "Series search is only available through the official FRED API, which "
            "needs FRED_API_KEY. The keyless endpoint serves observations for a "
            "series you can already name, but cannot look one up. Free key: "
            "fredaccount.stlouisfed.org.",
        )
    payload = await provider.get_provider().fetch(
        "fred/series/search", host="api",
        params={"search_text": query, "limit": max(1, min(int(limit), 50)),
                "order_by": "popularity", "sort_order": "desc"},
        fresh_ttl=provider.TTL_SEARCH,
    )
    results = parsers.parse_series_search(payload, limit=limit)
    if not results:
        raise FredError(ErrorCode.NO_RESULTS, f"FRED found no series matching {query!r}.")
    return {"query": query, "source": provider.describe_source(), "results": results}


async def selftest() -> dict[str, Any]:
    """Exercise the ACTIVE path with a real request and a known-answer check."""
    started = datetime.now(UTC)
    source = provider.describe_source()
    rows = await _observations("DGS10", _today() - timedelta(days=45), None)
    observed = _observed(rows)
    if not observed:
        raise FredError(
            ErrorCode.PARSE_FAILED,
            "DGS10 fetched and parsed but produced no real observations in the last "
            "45 days. The 10y Treasury publishes every business day, so this is a "
            "format change rather than a quiet market.",
        )
    latest = observed[-1]
    # A known-answer check, not merely "it parsed". The 10y yield has spent its
    # entire modern history inside this range; a value outside it means the column
    # being read is not the one intended.
    if not (0.0 < latest["value"] < 25.0):
        raise FredError(
            ErrorCode.PARSE_FAILED,
            f"DGS10 parsed to {latest['value']}, which is outside any plausible range "
            "for a 10y Treasury yield. The value column is probably not the one being "
            "read.",
        )
    return {
        "status": "ok",
        "source": source,
        "probed": (
            f"GET {'fred/series/observations' if source['path'] == 'fred-api' else 'fredgraph.csv'}"
            " for DGS10 -> parse -> range-check the latest value"
        ),
        "latest": {"date": latest["date"], "value": latest["value"]},
        "observations_in_45d": len(observed),
        "gaps_in_45d": len(rows) - len(observed),
        "elapsed_seconds": round((datetime.now(UTC) - started).total_seconds(), 3),
        "means": (
            "The configured path answered and parsed just now. Note this probes the "
            "path CONFIGURATION selects — with no key it proves the keyless endpoint "
            "only, and says nothing about whether a key would work."
        ),
    }


_INTERPRETATION_NOTE = (
    "This server reports the series; it does not call the regime. Two standing "
    "caveats: (1) macro data is RELEASED LATE by construction — CPI for a month "
    "publishes mid-way through the next one — so the latest observation being weeks "
    "old is normal, not stale. (2) Several of these series are REVISED after first "
    "publication (payrolls for two further months), and FRED returns the current "
    "vintage, so reading today's values as what was known at the time is look-ahead "
    "bias."
)


# ---------------------------------------------------------------------------------
# Point-in-Time (value-machine, valorisation)
# ---------------------------------------------------------------------------------

POINT_IN_TIME_LOOKBACK_DAYS = 30


def last_observation_before(rows: list[dict[str, Any]], t: date) -> tuple[float, date] | None:
    """Derniere observation REELLE de date strictement anterieure a ``t``.

    Strictement : FRED publie DGS10 du jour D le soir de D+1 ; la valeur du jour T n'est
    pas connue a T. Contrairement a `_nearest_observation`, jamais une valeur posterieure.
    Plus vieille que POINT_IN_TIME_LOOKBACK_DAYS -> None (serie interrompue)."""
    best: tuple[float, date] | None = None
    for row in _observed(rows):
        d = _parse_date(row.get("date"))
        if d is None or d >= t or (t - d).days > POINT_IN_TIME_LOOKBACK_DAYS:
            continue
        if best is None or d > best[1]:
            best = (float(row["value"]), d)
    return best


async def observation_before(series_id: str, t: date) -> tuple[float, date] | None:
    """(valeur, date) de ``series_id`` connue a ``t`` (voir last_observation_before)."""
    sid = _validate_series_id(series_id)
    rows = await _observations(sid, t - timedelta(days=POINT_IN_TIME_LOOKBACK_DAYS), t)
    return last_observation_before(rows, t)
