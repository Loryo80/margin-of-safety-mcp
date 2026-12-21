"""The upstream gateway. Every SEC HTTP read routes through :class:`EdgarProvider`.

One chokepoint, so caching,
pacing and identity exist in exactly one place and cannot be bypassed by a
well-meaning shortcut in ``service.py``.

Three things here are specific to SEC and are load-bearing rather than stylistic.

**1. Identity is mandatory, and its absence fails LOUD rather than degrading.**
SEC's fair-access policy requires a declared User-Agent naming a real contact. An
undeclared or generic one is refused with ``403`` and a plaintext policy body — not
throttled, not partially served. That is genuinely better than the alternative: the
failure is immediate, total and named, so it can never be mistaken for "this issuer
has no filings". :data:`ErrorCode.IDENTITY_REJECTED` exists to keep it that way,
because the fix is a config change and retrying is pointless.

**2. Two hosts, both fixed.** ``www.sec.gov`` serves the ticker map and the Archives
(the actual filing documents); ``data.sec.gov`` serves the submissions and XBRL JSON
APIs. They are named symbolically and resolved from a frozen table — a caller passes
``host="data"``, never a URL — so there is no SSRF surface, as a single
fixed base host gives it none.

**3. The rate limit is a published number, not a guess.** SEC documents 10 requests
per second and blocks IPs that exceed it. The default pacing here is deliberately
slower than the ceiling: a Form 4 sweep is dozens of small document fetches, and the
cost of being throttled mid-sweep (a partial answer that looks complete) is far worse
than the cost of taking two extra seconds.

A note on why this is async: these handlers are natively ``async`` and this client
is ``httpx.AsyncClient``, so nothing here ever needs an ``asyncio.to_thread``
dispatch hop, where a blocked worker thread can wedge the event loop. That whole
failure class is structurally absent rather than bounded.
It is not an accident and should not be "simplified" into a sync client later.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import time
from collections.abc import Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from value_machine import credentials, disk_cache

from .errors import EdgarError, ErrorCode
from .request_queue import RequestQueue, current, waiting_for

_CHUNK = 1 << 20          # taille des morceaux d'un telechargement ecrit sur disque (fetch_to_file)

# The two SEC hosts, resolved symbolically. A caller names a host key and a path;
# it can never supply a URL, so there is no SSRF surface (a fixed-base-host
# property, generalized to two).
_HOSTS: dict[str, str] = {
    # Ticker->CIK map and the Archives (the filing documents themselves).
    "www": "https://www.sec.gov/",
    # The JSON APIs: /submissions/, /api/xbrl/.
    "data": "https://data.sec.gov/",
}

# SEC's fair-access policy REQUIRES a User-Agent that identifies the requester with a
# working contact address; a generic or absent one gets a hard 403 with a policy body.
# value-machine: read from SEC_USER_AGENT only, with NO default. Empty or placeholder
# -> MISSING_IDENTITY before any request (CLI exit 3). Resolved at call time, not at
# import, so a `.env` loaded by the CLI after import is honoured.
USER_AGENT_ENV = "SEC_USER_AGENT"
PLACEHOLDER_MARKERS = ("example.com", "example.org", "contact@example", "changeme", "your project")


def resolve_user_agent() -> str | None:
    """The configured SEC User-Agent, or None if it is empty or a placeholder."""
    ua = credentials.lookup(USER_AGENT_ENV) or ""
    if not ua or any(m in ua.lower() for m in PLACEHOLDER_MARKERS):
        return None
    return ua

# Env-tunable knobs. Defaults are deliberately under SEC's published 10 req/s ceiling:
# a Form 4 sweep is dozens of small fetches, and being throttled halfway through one
# yields a PARTIAL answer that reads like a complete one.
_MIN_INTERVAL = float(os.environ.get("SEC_EDGAR_MIN_INTERVAL", "0.15"))  # ~6.6 req/s
_MAX_CONCURRENCY = int(os.environ.get("SEC_EDGAR_MAX_CONCURRENCY", "4"))
_TIMEOUT = float(os.environ.get("SEC_EDGAR_TIMEOUT", "20"))
_STALE_TTL = float(os.environ.get("SEC_EDGAR_STALE_TTL", str(6 * 3600)))  # 6h fallback
# Clamped to >=1: the retry loop below ends with `assert last_exc is not None`, which is
# unreachable only while the body runs at least once. A 0 here made the loop never execute
# and raised a bare AssertionError, which the _tool boundary turns into a message-less
# "UPSTREAM_ERROR: Unexpected error:" — a config typo presenting as an unexplained fault.
# 5 essais, attentes 2+4+8+16 = 30 s : absorbe un 504 passager de la SEC (0.1.1).
_MAX_RETRIES = max(1, int(os.environ.get("SEC_EDGAR_MAX_RETRIES", "5")))
RATE_THRESHOLD_BACKOFF = float(os.environ.get("SEC_EDGAR_RATE_BACKOFF", "660"))  # SEC : ~10 min

# Per-surface freshness, keyed to how fast the underlying thing actually changes —
# the general rule for TTLs:
# cache the DATA, never the judgment.
#
# The ticker map is regenerated by SEC roughly daily and a CIK never changes once
# assigned, so a long TTL here is free. Filing indexes move when something is filed
# (minutes to weeks). An Archives DOCUMENT is IMMUTABLE once accepted — an accession
# number identifies exactly one set of bytes forever — so its TTL is bounded only by
# memory, which is what _MAX_CACHE_ENTRIES is for.
TTL_TICKER_MAP = 24 * 3600.0
TTL_SUBMISSIONS = 900.0
TTL_XBRL = 3600.0
TTL_ARCHIVE_DOC = 7 * 24 * 3600.0

# Bound on resident cache entries, independent of TTL. A 13F info table can be a few
# hundred KB, and the Archives TTL above is a week — without this, a long-running
# server accumulates every document it has ever read.
# value-machine : 32 (et non 256) - un companyfacts pese plusieurs Mo a des dizaines de Mo ;
# 256 entrees saturaient la memoire d'un passage de 400 titres (le disque garde tout).
_MAX_CACHE_ENTRIES = int(os.environ.get("SEC_EDGAR_MAX_CACHE_ENTRIES", "32"))

# The ONLY codes for which a stale cached copy may stand in for a failed fetch. See
# the comment at the `except` in `fetch` — 403 and 404 are answers, not outages, and
# masking either behind six hours of cache is a silent no-op by construction.
_STALE_FALLBACK_CODES = frozenset(
    {ErrorCode.TIMEOUT, ErrorCode.UPSTREAM_ERROR, ErrorCode.RATE_LIMITED}
)


# Pannes SEC (meme liste que ``pipeline.S43_OUTAGES``) : erreur reseau et HTTP 5xx, delai depasse, refus de debit, identite.
OUTAGE_CODES = frozenset({ErrorCode.UPSTREAM_ERROR, ErrorCode.TIMEOUT, ErrorCode.RATE_LIMITED, ErrorCode.IDENTITY_REJECTED})


@dataclass
class OutageScope:
    """Pannes d'UNE reponse, en memoire seulement (jamais sur disque, jamais au-dela de la reponse).

    ``failed`` : adresses dont la lecture a fini en panne ; jamais redemandes dans la reponse (la meme erreur est rendue).
    ``outage`` : la premiere panne ; ensuite, une tentative qui echoue n'est plus reessayee. ``leader`` : tant qu'une requete
    reessaie apres un premier echec, les autres requetes en echec attendent son verdict au lieu de reessayer chacune."""
    failed: dict[str, EdgarError] = field(default_factory=dict)
    outage: EdgarError | None = None
    leader: asyncio.Event | None = None


_scope: ContextVar[OutageScope | None] = ContextVar("sec_outage_scope", default=None)


@contextlib.contextmanager
def outage_scope() -> Iterator[OutageScope]:
    """Portee des pannes d'une reponse ; une portee deja ouverte (appelant) est reprise telle quelle."""
    current = _scope.get()
    if current is not None:
        yield current
        return
    scope = OutageScope()
    token = _scope.set(scope)
    try:
        yield scope
    finally:
        _scope.reset(token)


def recorded_outage() -> EdgarError | None:
    """Premiere panne de la reponse en cours, ou None (hors portee : toujours None)."""
    scope = _scope.get()
    return None if scope is None else scope.outage


def _record(scope: OutageScope | None, url: str, exc: EdgarError) -> None:
    """``exc`` dans la reponse ``scope`` si c'est une panne : adresse jamais redemandee, premiere panne retenue."""
    if scope is not None and exc.code in OUTAGE_CODES:
        scope.failed[url] = exc
        if scope.outage is None:
            scope.outage = exc


@dataclass
class _CacheEntry:
    fetched_at: float
    text: str


@dataclass(eq=False)
class _Flight:
    """Lecture en cours d'une adresse gardee en cache, partagee par tous ceux qui la demandent. ``scope`` : la reponse qui l'a lancee."""
    task: asyncio.Task[str]
    scope: OutageScope | None
    waiting: int = 0


@dataclass
class EdgarProvider:
    """Async gateway; construct once and share (see :func:`get_provider`)."""

    _client: httpx.AsyncClient | None = None
    _cache: dict[str, _CacheEntry] = field(default_factory=dict)
    # One queue for every outbound request: at most _MAX_CONCURRENCY open, at least
    # _MIN_INTERVAL between two departures. Global across hosts on purpose: SEC's rate
    # limit is per requester IP, not per hostname.
    _queue: RequestQueue = field(
        default_factory=lambda: RequestQueue(_MAX_CONCURRENCY, lambda: _MIN_INTERVAL)
    )
    # Cached URLs being read right now: one request each, whoever asks (S45.1).
    _flights: dict[str, _Flight] = field(default_factory=dict)
    # The loop the client, queue and flights belong to. A process that calls asyncio.run() more
    # than once (e.g. one batch job per data source) gets a new loop each time; objects
    # bound to the old one fail ('Event loop is closed', 'bound to a different event loop').
    # The cache and the pacing clock are plain data and are kept across loops.
    _loop: asyncio.AbstractEventLoop | None = None

    def _bind_loop(self) -> None:
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            # No await here, so the rebind is atomic within the loop. The old client
            # is dropped, not closed: its loop is gone, so it cannot be awaited.
            self._loop = loop
            self._client = None
            self._queue = RequestQueue(_MAX_CONCURRENCY, lambda: _MIN_INTERVAL, self._queue.last_at)
            self._flights = {}

    async def _get_client(self) -> httpx.AsyncClient:
        self._bind_loop()
        if self._client is None or self._client.is_closed:
            user_agent = resolve_user_agent()
            if user_agent is None:
                raise EdgarError(
                    ErrorCode.MISSING_IDENTITY,
                    f"{USER_AGENT_ENV} is empty or a placeholder. SEC requires a real "
                    "contact, e.g. 'ValueMachine research (you@yourdomain.org)'.",
                    retryable=False,
                )
            self._client = httpx.AsyncClient(
                headers={
                    "User-Agent": user_agent,
                    # SEC serves gzip and it materially shrinks the XBRL payloads.
                    "Accept-Encoding": "gzip, deflate",
                    "Accept": "application/json,text/html,application/xml,*/*",
                },
                timeout=_TIMEOUT,
                follow_redirects=True,
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()

    def _evict(self, now: float) -> None:
        """Drop entries past the stale window, then bound the total.

        Eviction on WRITE, not only on read: every accession number is a distinct key
        that is typically read once, so a read-triggered policy would never fire for
        the entries that actually accumulate (an unbounded-cache leak otherwise).

        Needs no lock: this provider runs on one event loop and there is no `await`
        anywhere in here, so it cannot interleave with another caller.
        """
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
        self, path: str, *, host: str = "data", fresh_ttl: float, store: bool = True
    ) -> str:
        """Fetch ``path`` from the named SEC host, returning the response body text.

        Serves a cached copy younger than ``fresh_ttl`` seconds without any network
        call. On upstream failure, falls back to a stale cached copy (< 6h) if one
        exists; otherwise raises :class:`EdgarError`.

        ``store=False`` fetches through the same pacing, identity and retry path but
        does not KEEP the body. For whole annual reports (a 20-F is ~10MB): a
        universe build reads ~170 of them, and the Archives TTL is a week, so caching
        them would hold gigabytes for a document read once. The caller caches what it
        extracted instead.

        ``host`` is a KEY into :data:`_HOSTS`, never a URL — an unknown key is a
        programming error and raises rather than falling back to a default, because a
        silent default host is how a request ends up somewhere nobody intended.
        """
        if host not in _HOSTS:
            raise EdgarError(
                ErrorCode.INVALID_PARAMS,
                f"Unknown SEC host key {host!r}; expected one of {sorted(_HOSTS)}.",
            )
        self._bind_loop()
        key = f"{host}:{path}"
        now = time.monotonic()

        cached = self._cache.get(key)
        # `fresh_ttl > 0` is load-bearing, not defensive noise. `time.monotonic()` is
        # coarse on Windows (~15ms ticks), so two calls inside one tick give a delta
        # of exactly 0.0 — and `0.0 <= 0` would serve the cache to a caller that
        # explicitly asked for no caching. Caught by a provider test that stubbed a
        # failing re-fetch and got a cached success instead.
        if cached is not None and fresh_ttl > 0 and (now - cached.fetched_at) <= fresh_ttl:
            return cached.text
        if store and (on_disk := disk_cache.get("sec", key, fresh_ttl)) is not None:
            text, age = on_disk
            self._cache[key] = _CacheEntry(fetched_at=now - age, text=text)
            return text

        scope, url = _scope.get(), _HOSTS[host] + path.lstrip("/")
        if scope is not None and url in scope.failed:
            raise scope.failed[url]               # deja en panne dans cette reponse : pas redemande
        try:
            return await (self._shared(key, url) if store else self._fetch_live(url))
        except EdgarError as exc:
            # stale-while-error: better a slightly old answer than none — but ONLY for
            # the transport class. A 403 (IDENTITY_REJECTED) and a 404 (NO_RESULTS)
            # are AUTHORITATIVE ANSWERS, and serving a cached copy over either is how
            # a misconfiguration or a withdrawn filing gets to look like a healthy
            # read for the next six hours. That is this repo's #1 failure class
            # (silent no-ops) built directly into the cache, so the fallback is
            # allow-listed rather than applied to every EdgarError.
            if exc.code in _STALE_FALLBACK_CODES and cached is not None:
                if (now - cached.fetched_at) <= _STALE_TTL:
                    return cached.text
            raise

    async def fetch_bytes(self, path: str, *, host: str) -> bytes:
        """Corps brut (archive) : meme rythme, memes essais et memes pannes que ``fetch`` ; jamais garde ici."""
        self._bind_loop()
        scope, url = _scope.get(), _HOSTS[host] + path.lstrip("/")
        if scope is not None and url in scope.failed:
            raise scope.failed[url]
        return (await self._live(url)).content

    async def fetch_to_file(self, path: str, *, host: str, dest: Path) -> None:
        """Corps brut ecrit par morceaux dans ``dest`` (jamais entier en memoire) : memes rythme, essais et pannes que
        ``fetch_bytes``. ``dest`` n'existe qu'une fois le corps recu en entier (ecriture dans ``<dest>.part`` puis
        remplacement) ; une panne en cours de route n'en laisse rien."""
        self._bind_loop()
        scope, url = _scope.get(), _HOSTS[host] + path.lstrip("/")
        if scope is not None and url in scope.failed:
            raise scope.failed[url]
        await self._live(url, dest)

    async def _shared(self, key: str, url: str) -> str:
        """Lecture unique de ``url`` pour tous ceux qui la demandent en meme temps.

        Un demandeur annule n'arrete la lecture que s'il etait le seul. Une erreur atteint chacun et n'est pas gardee ; une panne est
        notee dans la reponse de chacun, sauf si elle a ete ecourtee par une panne propre a la reponse qui a lance la
        lecture : les autres redemandent alors avec leurs propres essais."""
        scope = _scope.get()
        while True:
            flight = self._flights.get(key)
            if flight is None:
                flight = self._flights[key] = _Flight(asyncio.create_task(self._load(key, url)), scope)
            flight.waiting += 1
            try:
                with waiting_for(flight):
                    return await asyncio.shield(flight.task)
            except asyncio.CancelledError:
                if flight.task.cancelled() and not asyncio.current_task().cancelling():
                    continue                          # lecture abandonnee par d'autres, pas par ce demandeur
                if flight.waiting == 1 and not flight.task.done():
                    if self._flights.get(key) is flight:
                        del self._flights[key]        # un nouveau demandeur repart de zero
                    flight.task.cancel()
                    await asyncio.wait({flight.task})
                raise
            except EdgarError as exc:
                if scope is not flight.scope:
                    if exc.cut_short:
                        continue
                    _record(scope, url, exc)
                raise
            finally:
                flight.waiting -= 1

    async def _load(self, key: str, url: str) -> str:
        """Corps de la lecture partagee : garde le texte, puis libere l'adresse, sans ``await`` entre les deux."""
        try:
            text = await self._fetch_live(url)
            self._cache[key] = _CacheEntry(fetched_at=time.monotonic(), text=text)
            self._evict(time.monotonic())
            disk_cache.put("sec", key, text)
            return text
        finally:
            flight = self._flights.get(key)
            if flight is not None and flight.task is asyncio.current_task():
                del self._flights[key]

    async def _fetch_live(self, url: str) -> str:
        return (await self._live(url)).text

    async def _live(self, url: str, dest: Path | None = None) -> httpx.Response:
        scope = _scope.get()
        leading = False

        async def may_retry(failed: EdgarError) -> bool:
            """Portee ouverte : une seule requete reessaie a la fois ; apres une panne de la reponse, plus aucune."""
            nonlocal leading
            if scope is None or leading:
                return True
            if scope.outage is not None:
                failed.cut_short = True
                return False
            if scope.leader is None:
                leading, scope.leader = True, asyncio.Event()
                return True
            verdict = scope.leader
            try:
                await verdict.wait()
            except asyncio.CancelledError:
                # abandonnee en attendant : le verdict est attendu quand meme, pour ne pas redemander ce fichier plus tard
                await verdict.wait()
                if scope.outage is not None:
                    scope.failed[url] = failed
                raise
            failed.cut_short = scope.outage is not None
            return not failed.cut_short

        try:
            return await self._attempts(url, may_retry, dest)
        except EdgarError as exc:
            _record(scope, url, exc)              # avant de liberer les requetes qui attendent ce verdict
            raise
        finally:
            if leading:
                done, scope.leader = scope.leader, None
                done.set()

    async def _attempts(self, url: str, may_retry, dest: Path | None = None) -> httpx.Response:
        client = await self._get_client()
        last_exc: EdgarError | None = None
        queue, call = self._queue, current()          # ceux de cette boucle et de cet appel, du depart a la fin

        async with queue.request() as rank:
            for attempt in range(_MAX_RETRIES):
                if attempt:
                    await queue.turn(rank)            # nouvel essai : la place est gardee, le rythme vaut aussi
                try:
                    resp = await _get(client, url, dest)
                except httpx.TimeoutException as exc:
                    last_exc = EdgarError(
                        ErrorCode.TIMEOUT, f"SEC request timed out: {exc}"
                    )
                except httpx.HTTPError as exc:
                    last_exc = EdgarError(
                        ErrorCode.UPSTREAM_ERROR, f"Transport error contacting SEC: {exc}"
                    )
                else:
                    if resp.status_code == 403 and "rate threshold" in resp.text.lower():
                        # value-machine : SEC sert sa limitation de debit en 403 ("Request
                        # Rate Threshold Exceeded", acces coupe ~10 min) : retente, pas
                        # une identite refusee.
                        last_exc = EdgarError(
                            ErrorCode.RATE_LIMITED,
                            "SEC rate threshold exceeded (HTTP 403); backing off.",
                            retry_after=RATE_THRESHOLD_BACKOFF,
                        )
                    elif resp.status_code == 403:
                        # Not retryable and not a data problem: SEC refused the
                        # REQUESTER. Raising immediately (rather than looping) keeps
                        # a misconfigured UA from hammering an endpoint that will
                        # refuse it every time.
                        raise EdgarError(
                            ErrorCode.IDENTITY_REJECTED,
                            "SEC refused the request with HTTP 403. Its fair-access "
                            "policy requires a User-Agent declaring a real contact "
                            "address. Set SEC_USER_AGENT to a real contact. Retrying will not "
                            "help. SEC said: "
                            f"{resp.text.strip()[:200]!r}",
                            retryable=False,
                        )
                    elif resp.status_code == 404:
                        # A missing document is a FACT about the query, not a
                        # transport failure, and it must not be retried three times.
                        raise EdgarError(
                            ErrorCode.NO_RESULTS,
                            f"SEC has no document at {url} (HTTP 404).",
                        )
                    elif resp.status_code == 429:
                        retry_after = _parse_retry_after(resp)
                        last_exc = EdgarError(
                            ErrorCode.RATE_LIMITED,
                            "SEC rate-limited the request (HTTP 429). Back off and "
                            "retry; consider raising SEC_EDGAR_MIN_INTERVAL.",
                            retry_after=retry_after,
                        )
                    elif 500 <= resp.status_code < 600:
                        last_exc = EdgarError(
                            ErrorCode.UPSTREAM_ERROR,
                            f"SEC returned HTTP {resp.status_code}.",
                        )
                    elif resp.status_code != 200:
                        raise EdgarError(
                            ErrorCode.UPSTREAM_ERROR,
                            f"SEC returned unexpected HTTP {resp.status_code} for {url}.",
                        )
                    else:
                        return resp
                finally:
                    if call is not None:
                        call.completed += 1

                if attempt < _MAX_RETRIES - 1:
                    if not await may_retry(last_exc):
                        break
                    await asyncio.sleep(_backoff_delay(attempt, last_exc))

        assert last_exc is not None
        raise last_exc


async def _get(client: httpx.AsyncClient, url: str, dest: Path | None) -> httpx.Response:
    """``client.get`` ; avec ``dest``, un corps 200 est ecrit par morceaux dans ``<dest>.part`` puis place en ``dest`` (le
    corps n'est pas lu dans la reponse rendue) ; un autre statut est lu en entier, comme ``client.get``."""
    if dest is None:
        return await client.get(url)
    part = dest.with_name(dest.name + ".part")
    try:
        async with client.stream("GET", url) as resp:
            if resp.status_code != 200:
                await resp.aread()
                return resp
            dest.parent.mkdir(parents=True, exist_ok=True)
            with part.open("wb") as fh:
                async for chunk in resp.aiter_bytes(_CHUNK):
                    fh.write(chunk)
        os.replace(part, dest)
        return resp
    except BaseException:
        part.unlink(missing_ok=True)
        raise


def declared_identity() -> str:
    """The User-Agent this server presents to SEC.

    Public because ``selftest`` reports it: when SEC refuses a request, the single
    most useful thing to see is what identity was actually sent — reading it off a
    private module attribute is how a diagnostic quietly stops matching the thing it
    diagnoses.
    """
    return resolve_user_agent() or ""


def _parse_retry_after(resp: httpx.Response) -> int | None:
    raw = resp.headers.get("Retry-After")
    if raw and raw.isdigit():
        return int(raw)
    return None


def _backoff_delay(attempt: int, exc: EdgarError | None) -> float:
    if exc is not None and exc.fields.get("retry_after"):
        return float(exc.fields["retry_after"])
    return min(2.0 ** (attempt + 1), 16.0)  # 2, 4, 8, 16 s (cap 16 s)


# Process-wide singleton so cache/pacing are shared across all tool calls.
_provider: EdgarProvider | None = None


def get_provider() -> EdgarProvider:
    global _provider
    if _provider is None:
        _provider = EdgarProvider()
    return _provider


async def close_provider() -> None:
    global _provider
    if _provider is not None:
        await _provider.aclose()
        _provider = None
