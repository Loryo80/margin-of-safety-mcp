"""The ONLY place in this package that talks to the network.

Same chokepoint rule as sec_edgar's provider. What is specific to FRED
is the **dual path**, and the single most important decision in this file is how the
path gets chosen.

**The path is chosen by CONFIGURATION, never by failure.**

    FRED_API_KEY set   -> the official API. An API failure is an ERROR.
    FRED_API_KEY unset -> the keyless fredgraph CSV endpoint, declared in the payload.

The tempting alternative — "try the API, fall back to CSV if it fails" — is the exact
failure to avoid. A quiet fallback means a revoked key, a
rate-limit block, or an outage all present as a *successful, thinner* answer: the
caller sees numbers, believes they came from the configured source, and never learns
the units and seasonal-adjustment metadata went missing: a degraded read passing as
authoritative. It is the same reasoning that allow-lists
sec-edgar's stale-while-error to transport failures only.

So a failure on a configured path stays a failure. The only thing that selects the
keyless path is the absence of a key, which is a *static* fact a caller can see in
every payload's ``source`` block rather than a dynamic one that changes under them.

The key itself is loaded from the repo-root ``.env`` by this module, not read from
``os.environ`` alone. An MCP server is spawned directly by its client with no shell
in front of it, so nothing runs ``set -a; . ./.env`` — a bare environ read starts
credential-less in the only deployment that matters. ``override=False`` keeps a
genuinely-set variable authoritative.
"""
from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv

from value_machine import credentials, disk_cache

from .errors import ErrorCode, FredError


def _find_dotenv() -> Path | None:
    """`.env` of the source checkout this file lives in, else None.

    The walk upwards stops at the first directory holding a `pyproject.toml` (the root of
    a source checkout) and never goes beyond it. With no `pyproject.toml` before the disk
    root (installed package, e.g. under `uvx`), there is no `.env` to load: a foreign
    `.env` found in a parent of the tool cache must not be read.

    Searching, not counting. This was `parents[4] / ".env"` — correct today and the exact
    pattern that breaks silently as soon as the package is moved one level deeper:
    `load_dotenv` returns False for a missing path without raising, so the whole
    server ran keyless with a valid key on disk and nothing anywhere said so. A hardcoded
    depth encodes a layout, and layouts move.
    """
    here = Path(__file__).resolve().parent
    for directory in (here, *here.parents):
        if (directory / "pyproject.toml").is_file():
            candidate = directory / ".env"
            return candidate if candidate.is_file() else None
    return None


# Memoised only ONCE A KEY IS ACTUALLY FOUND. `api_key()` is called from `has_api_key()`,
# `describe_source()`, `_observations`, `_metadata` and `fetch()` — a single default-group
# `fred_snapshot` reached it 50+ times, each stat-ing and re-parsing the file synchronously on
# the event loop, which is the waste this cache removes.
#
# It deliberately does NOT memoise the negative result, and that asymmetry is the point. An
# import-time resolve was the first cut, and it reintroduced the very failure `_find_dotenv`
# exists to prevent by another route: an MCP server is long-lived and is often started BEFORE
# the operator writes the `.env`, so a one-shot lookup leaves it keyless forever with a valid
# key on disk — silent, and indistinguishable from "no key configured".
#
# "A KEY IS FOUND" means the KEY, not the FILE. Latching on the file existing is the same
# bug wearing the fix's clothes: nearly every checkout that runs this server already has a
# `.env` for other credentials (Alpaca, in this repo), so the first call finds one, latches,
# and an operator who then adds `FRED_API_KEY` to that existing file stays keyless until the
# process restarts — with `units: null` reading to the caller as "no key configured". Re-parsing
# a small `.env` while the key is absent is cheap and idempotent, and it is only paid on the
# keyless path, which by construction is not doing anything else with that file.
_DOTENV_RESOLVED: Path | None = None
_DOTENV_LOADED = False

_HOSTS: dict[str, str] = {
    # The official JSON API. Needs a key; carries the metadata.
    "api": "https://api.stlouisfed.org/",
    # The keyless CSV download behind every FRED graph. Observations only.
    "graph": "https://fred.stlouisfed.org/",
}

# The contact in parentheses is NOT decoration — it is load-bearing on the keyless
# host, and this was found on the wire rather than reasoned about.
#
# `api.stlouisfed.org` accepts anything. `fred.stlouisfed.org` (the graph/CSV host)
# sits behind a WAF that resets or times out a bare `name/version` User-Agent (3/3
# failures) and a bare `Mozilla/5.0` likewise, while `curl/8.4.0` and `python-httpx/0.28.1` (known clients) and this
# string with its contact appended passed 6/6. The failure is a TRANSPORT error with
# an empty message, which points nowhere near the cause — so if the keyless path ever
# starts erroring with `ReadError('')` or `ReadTimeout`, suspect this line before
# anything else.
#
# Not fully characterised, and deliberately not chased further: the exact WAF rule is
# unknowable from outside, the behaviour was inconsistent enough between runs to
# resist a clean theory, and the fix (identify ourselves honestly, which SEC requires
# anyway) is the right thing on its own merits. Recorded rather than explained.
#
# value-machine: no hardcoded contact. FRED_USER_AGENT, else httpx's own default (a
# "known client" that passed). SEC_USER_AGENT is never used here: it carries the user's
# e-mail, which must not go to a third party. Resolved at call time so a `.env` loaded
# after import is honoured.
def _user_agent() -> str:
    # value-machine : SEC_USER_AGENT n'est PLUS repris (il porte l'e-mail de l'utilisateur,
    # qui ne doit pas partir chez un tiers) ; httpx par defaut passe le WAF (voir plus haut).
    ua = os.environ.get("FRED_USER_AGENT", "").strip()
    return ua or f"python-httpx/{httpx.__version__}"

# FRED documents 120 requests/minute per key. A snapshot over the default groups is
# ~16 series, so the default pacing keeps a full snapshot well inside one minute
# while staying clearly under the ceiling.
_MIN_INTERVAL = float(os.environ.get("FRED_MIN_INTERVAL", "0.1"))
_MAX_CONCURRENCY = int(os.environ.get("FRED_MAX_CONCURRENCY", "4"))
_TIMEOUT = float(os.environ.get("FRED_TIMEOUT", "20"))
_STALE_TTL = float(os.environ.get("FRED_STALE_TTL", str(6 * 3600)))
# Clamped to >=1 for the same reason as sec-edgar: a 0 skips the loop body entirely and the
# trailing `assert last_exc is not None` fires as a bare AssertionError with no message.
_MAX_RETRIES = max(1, int(os.environ.get("FRED_MAX_RETRIES", "3")))
_MAX_CACHE_ENTRIES = int(os.environ.get("FRED_MAX_CACHE_ENTRIES", "256"))

# Per-surface freshness. Macro series are released on a schedule and revised on a
# slower one; nothing here changes minute to minute, so these are generous on
# purpose. Series METADATA (units, frequency) changes essentially never.
TTL_OBSERVATIONS = 1800.0
TTL_METADATA = 24 * 3600.0
TTL_SEARCH = 3600.0

# Only transport failures may be answered from a stale cache. Same allow-list
# discipline as sec-edgar: an authoritative refusal must not be papered over.
_STALE_FALLBACK_CODES = frozenset(
    {ErrorCode.TIMEOUT, ErrorCode.UPSTREAM_ERROR, ErrorCode.RATE_LIMITED}
)


def api_key() -> str | None:
    """The configured FRED API key, or None.

    Loaded from the repo-root .env if the environment does not already carry it —
    see this module's docstring for why an environ-only read is wrong here. Returns
    None rather than raising: the absence of a key is a legitimate configuration
    that selects the keyless path, not an error.
    """
    global _DOTENV_LOADED, _DOTENV_RESOLVED
    if not _DOTENV_LOADED:
        found = _find_dotenv()
        if found is not None:
            # A raw host placeholder ("${user_config.fred_api_key}", Claude Desktop with an
            # empty field) is not a value, and load_dotenv(override=False) would keep it:
            # drop it for EVERY credential name (SEC, Alpaca too) so the `.env` value wins.
            # Names only, never a value, are touched here; nothing is logged.
            for name in credentials.ENV_NAMES:
                if name in os.environ and not credentials.clean(os.environ[name]):
                    os.environ.pop(name, None)
            load_dotenv(found, override=False)
            _DOTENV_RESOLVED = found
        # Latch only on SUCCESS, and success is THE KEY RESOLVING — not a `.env` being
        # found. A file that exists without the key leaves this unlatched, so a key
        # appended to it later is still picked up. See the constant's comment above for
        # why the file test is the failure it looks like the fix for.
        # The latch reads the process environment, not the per-context overlay: a key
        # supplied by one caller's overlay must not stop the `.env` from loading for others.
        _DOTENV_LOADED = bool(credentials.clean(os.environ.get("FRED_API_KEY")))
    return credentials.lookup("FRED_API_KEY")


def dotenv_path() -> Path | None:
    """The `.env` actually loaded, or None. For diagnostics only."""
    return _DOTENV_RESOLVED


def has_api_key() -> bool:
    return api_key() is not None


def describe_source() -> dict[str, Any]:
    """The ``source`` block stamped on every payload this server returns.

    Every tool carries this, always, even on the happy path. A caller must never have
    to infer which endpoint answered — that inference is exactly what goes wrong when
    a key is added or removed and nobody re-reads the docs.
    """
    if has_api_key():
        return {
            "path": "fred-api",
            "metadata_available": True,
            "detail": (
                "Official FRED API (FRED_API_KEY configured). Series metadata — "
                "units, frequency, seasonal adjustment, last-updated — is resolved."
            ),
        }
    return {
        "path": "fredgraph-csv",
        "metadata_available": False,
        "detail": (
            "Keyless fredgraph CSV endpoint (no FRED_API_KEY configured). "
            "Observations are real, but units, frequency and seasonal adjustment are "
            "UNKNOWN on this path and are reported as null rather than guessed. Do "
            "NOT assume a series is in percent. Set FRED_API_KEY in the repo-root "
            ".env to resolve them."
        ),
    }


@dataclass
class _CacheEntry:
    fetched_at: float
    text: str


@dataclass
class FredProvider:
    """Async gateway; construct once and share (see :func:`get_provider`)."""

    _client: httpx.AsyncClient | None = None
    _cache: dict[str, _CacheEntry] = field(default_factory=dict)
    _semaphore: asyncio.Semaphore = field(
        default_factory=lambda: asyncio.Semaphore(_MAX_CONCURRENCY)
    )
    _last_request_at: float = 0.0
    _pace_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                headers={"User-Agent": _user_agent(), "Accept-Encoding": "gzip, deflate"},
                timeout=_TIMEOUT,
                follow_redirects=True,
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()

    async def _pace(self) -> None:
        """Minimum gap between outbound requests. Global across both hosts: FRED's
        limit is per key/IP, so pacing the two endpoints independently would let a
        mixed workload sum to double the intended rate."""
        async with self._pace_lock:
            now = time.monotonic()
            wait = self._last_request_at + _MIN_INTERVAL - now
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_request_at = time.monotonic()

    def _evict(self, now: float) -> None:
        expired = [
            k for k, entry in self._cache.items() if now - entry.fetched_at >= _STALE_TTL
        ]
        for key in expired:
            del self._cache[key]
        if len(self._cache) > _MAX_CACHE_ENTRIES:
            oldest = sorted(self._cache.items(), key=lambda kv: kv[1].fetched_at)
            for key, _ in oldest[: len(self._cache) - _MAX_CACHE_ENTRIES]:
                del self._cache[key]

    async def fetch(
        self,
        path: str,
        *,
        host: str,
        params: dict[str, Any] | None = None,
        fresh_ttl: float,
    ) -> str:
        """Fetch ``path`` from the named host with ``params``, returning body text.

        ``host`` is a KEY into :data:`_HOSTS`, never a URL, so there is no SSRF
        surface. The API key is injected here rather than by callers — one place to
        add it means no call site can forget, and it never appears in a cache key.
        """
        if host not in _HOSTS:
            raise FredError(
                ErrorCode.INVALID_PARAMS,
                f"Unknown FRED host key {host!r}; expected one of {sorted(_HOSTS)}.",
            )
        query = dict(params or {})
        # The cache key is built BEFORE the key is injected, so the secret never
        # lands in a cache key (and a key rotation does not invalidate the cache).
        cache_key = f"{host}:{path}?{sorted(query.items())}"

        if host == "api":
            key = api_key()
            if not key:
                # Name the file only when one was actually found. Interpolating the
                # resolved path unconditionally printed "the repo-root .env (None)"
                # when no file existed — sending the reader to inspect a path that is
                # not a path, in the one message whose whole job is to say where to
                # put the key.
                found = dotenv_path()
                where = (
                    f"the .env this server loaded ({found})" if found is not None
                    else "a .env at or above this package (none was found) "
                )
                raise FredError(
                    ErrorCode.MISSING_CREDENTIALS,
                    "This call requires the official FRED API, which needs "
                    f"FRED_API_KEY. Put a free key (fredaccount.stlouisfed.org) in "
                    f"{where} or the environment. Series "
                    "OBSERVATIONS do not need one — only metadata and search do.",
                )
            query["api_key"] = key
            query.setdefault("file_type", "json")

        now = time.monotonic()
        cached = self._cache.get(cache_key)
        if cached is not None and fresh_ttl > 0 and (now - cached.fetched_at) <= fresh_ttl:
            return cached.text
        if (on_disk := disk_cache.get("fred", cache_key, fresh_ttl)) is not None:
            text, age = on_disk
            self._cache[cache_key] = _CacheEntry(fetched_at=now - age, text=text)
            return text

        try:
            text = await self._fetch_live(_HOSTS[host] + path.lstrip("/"), query)
        except FredError as exc:
            if exc.code in _STALE_FALLBACK_CODES and cached is not None:
                if (now - cached.fetched_at) <= _STALE_TTL:
                    return cached.text
            raise

        self._cache[cache_key] = _CacheEntry(fetched_at=time.monotonic(), text=text)
        self._evict(time.monotonic())
        disk_cache.put("fred", cache_key, text)
        return text

    async def _fetch_live(self, url: str, params: dict[str, Any]) -> str:
        client = await self._get_client()
        last_exc: FredError | None = None

        async with self._semaphore:
            for attempt in range(_MAX_RETRIES):
                await self._pace()
                try:
                    resp = await client.get(url, params=params)
                except httpx.TimeoutException as exc:
                    last_exc = FredError(ErrorCode.TIMEOUT, f"FRED request timed out: {exc}")
                except httpx.HTTPError as exc:
                    last_exc = FredError(
                        ErrorCode.UPSTREAM_ERROR, f"Transport error contacting FRED: {exc}"
                    )
                else:
                    if resp.status_code == 400:
                        # FRED returns 400 for BOTH a bad key and a bad series id,
                        # distinguished only by the message body. Splitting them
                        # matters: one is a config error the operator must fix, the
                        # other is a typo in the request.
                        body = resp.text.strip()
                        lowered = body.lower()
                        if "api_key" in lowered or "api key" in lowered:
                            raise FredError(
                                ErrorCode.INVALID_CREDENTIALS,
                                "FRED rejected the configured API key. This is NOT the "
                                "same as having no key — there is no silent fallback "
                                "here on purpose, because a revoked key would otherwise "
                                f"present as a thinner but successful answer. FRED said: {body[:200]!r}",
                                retryable=False,
                            )
                        raise FredError(
                            ErrorCode.UNKNOWN_SERIES,
                            f"FRED rejected the request as a bad series or parameter: {body[:200]!r}",
                            retryable=False,
                        )
                    if resp.status_code == 404:
                        raise FredError(
                            ErrorCode.NO_RESULTS, f"FRED has nothing at {url} (HTTP 404)."
                        )
                    if resp.status_code == 429:
                        last_exc = FredError(
                            ErrorCode.RATE_LIMITED,
                            "FRED rate-limited the request (HTTP 429; the documented "
                            "ceiling is 120 requests/minute). Back off, or raise "
                            "FRED_MIN_INTERVAL.",
                            retry_after=_parse_retry_after(resp),
                        )
                    elif 500 <= resp.status_code < 600:
                        last_exc = FredError(
                            ErrorCode.UPSTREAM_ERROR, f"FRED returned HTTP {resp.status_code}."
                        )
                    elif resp.status_code != 200:
                        raise FredError(
                            ErrorCode.UPSTREAM_ERROR,
                            f"FRED returned unexpected HTTP {resp.status_code} for {url}.",
                        )
                    else:
                        return resp.text

                if attempt < _MAX_RETRIES - 1:
                    await asyncio.sleep(_backoff_delay(attempt, last_exc))

        assert last_exc is not None
        raise last_exc


def _parse_retry_after(resp: httpx.Response) -> int | None:
    raw = resp.headers.get("Retry-After")
    if raw and raw.isdigit():
        return int(raw)
    return None


def _backoff_delay(attempt: int, exc: FredError | None) -> float:
    if exc is not None and exc.fields.get("retry_after"):
        return float(exc.fields["retry_after"])
    return min(2.0**attempt, 8.0)


_provider: FredProvider | None = None


def get_provider() -> FredProvider:
    global _provider
    if _provider is None:
        _provider = FredProvider()
    return _provider


async def close_provider() -> None:
    global _provider
    if _provider is not None:
        await _provider.aclose()
        _provider = None
