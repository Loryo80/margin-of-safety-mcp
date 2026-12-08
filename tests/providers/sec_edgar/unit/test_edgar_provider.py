"""Provider tests: the cache, the stale-while-error ALLOW-LIST, and the two SEC
status codes that are answers rather than outages.
"""
from __future__ import annotations

import pytest

from value_machine.providers.sec_edgar import provider
from value_machine.providers.sec_edgar.errors import ErrorCode, EdgarError


@pytest.fixture
def fresh():
    """A provider with an empty cache, independent of the module singleton."""
    return provider.EdgarProvider()


async def test_a_fresh_hit_serves_from_cache_without_a_second_request(fresh, monkeypatch):
    calls = []

    async def fake_live(url):
        calls.append(url)
        return "payload"

    monkeypatch.setattr(fresh, "_fetch_live", fake_live)
    assert await fresh.fetch("x.json", host="data", fresh_ttl=60) == "payload"
    assert await fresh.fetch("x.json", host="data", fresh_ttl=60) == "payload"
    assert len(calls) == 1


async def test_the_cache_key_includes_the_host(fresh, monkeypatch):
    """Both SEC hosts serve paths like `index.json`. A path-only key would let one
    host's document answer for the other's."""
    async def fake_live(url):
        return url

    monkeypatch.setattr(fresh, "_fetch_live", fake_live)
    from_data = await fresh.fetch("index.json", host="data", fresh_ttl=60)
    from_www = await fresh.fetch("index.json", host="www", fresh_ttl=60)
    assert from_data != from_www


async def test_an_unknown_host_key_raises_rather_than_defaulting(fresh):
    """A silent default host is how a request ends up somewhere nobody intended."""
    with pytest.raises(EdgarError) as exc:
        await fresh.fetch("x.json", host="evil", fresh_ttl=60)
    assert exc.value.code is ErrorCode.INVALID_PARAMS


async def test_stale_cache_covers_a_transport_failure(fresh, monkeypatch):
    """stale-while-error, the intended case: better a slightly old answer than none."""
    state = {"fail": False}

    async def fake_live(url):
        if state["fail"]:
            raise EdgarError(ErrorCode.UPSTREAM_ERROR, "SEC returned HTTP 503.")
        return "good"

    monkeypatch.setattr(fresh, "_fetch_live", fake_live)
    await fresh.fetch("x.json", host="data", fresh_ttl=60)
    state["fail"] = True
    # TTL of 0 forces a re-fetch, which now fails; the cached copy stands in.
    assert await fresh.fetch("x.json", host="data", fresh_ttl=0) == "good"


@pytest.mark.parametrize(
    "code", [ErrorCode.IDENTITY_REJECTED, ErrorCode.NO_RESULTS]
)
async def test_stale_cache_does_NOT_cover_an_authoritative_answer(
    fresh, monkeypatch, code
):
    """403 and 404 are ANSWERS, not outages.

    Serving six hours of cache over a 403 would let a misconfigured User-Agent read
    as a healthy server; over a 404, a withdrawn filing would keep appearing. Either
    is a silent no-op built into the cache, so the fallback is allow-listed rather
    than applied to every EdgarError.
    """
    state = {"fail": False}

    async def fake_live(url):
        if state["fail"]:
            raise EdgarError(code, "authoritative")
        return "good"

    monkeypatch.setattr(fresh, "_fetch_live", fake_live)
    await fresh.fetch("x.json", host="data", fresh_ttl=60)
    state["fail"] = True
    with pytest.raises(EdgarError) as exc:
        await fresh.fetch("x.json", host="data", fresh_ttl=0)
    assert exc.value.code is code


async def test_a_403_names_the_fix_and_is_not_retryable(fresh, monkeypatch):
    """SEC's fair-access policy refuses an undeclared UA outright. The fix is a config
    change, so retrying is pointless and the error must say what to change."""
    class Resp:
        status_code = 403
        text = "Your Request Originates from an Undeclared Automated Tool"
        headers: dict = {}

    async def fake_get(url):
        return Resp()

    class Client:
        is_closed = False
        get = staticmethod(fake_get)

    monkeypatch.setattr(fresh, "_get_client", lambda: _wrap(Client()))
    with pytest.raises(EdgarError) as exc:
        await fresh._fetch_live("https://www.sec.gov/x")
    assert exc.value.code is ErrorCode.IDENTITY_REJECTED
    assert exc.value.fields.get("retryable") is False
    assert "SEC_USER_AGENT" in exc.value.message


async def test_a_404_is_no_results_not_a_transport_error(fresh, monkeypatch):
    """A missing document is a fact about the query. Retrying it three times with
    backoff wastes ~7 seconds of a paced budget to learn the same thing."""
    class Resp:
        status_code = 404
        text = ""
        headers: dict = {}

    class Client:
        is_closed = False

        @staticmethod
        async def get(url):
            return Resp()

    monkeypatch.setattr(fresh, "_get_client", lambda: _wrap(Client()))
    with pytest.raises(EdgarError) as exc:
        await fresh._fetch_live("https://www.sec.gov/missing")
    assert exc.value.code is ErrorCode.NO_RESULTS


async def test_eviction_bounds_the_cache(fresh, monkeypatch):
    """Every accession is a distinct key read once, so a read-triggered policy would
    never fire for the entries that actually accumulate."""
    monkeypatch.setattr(provider, "_MAX_CACHE_ENTRIES", 5)

    async def fake_live(url):
        return "x"

    monkeypatch.setattr(fresh, "_fetch_live", fake_live)
    for i in range(20):
        await fresh.fetch(f"doc{i}.xml", host="www", fresh_ttl=600)
    assert len(fresh._cache) <= 5


def test_declared_identity_carries_a_contact():
    """SEC requires a real contact in the User-Agent; a placeholder is worse than a
    misconfiguration because it looks compliant."""
    assert "@" in provider.declared_identity()


def test_pacing_default_stays_under_sec_published_ceiling():
    """SEC documents 10 req/s and blocks IPs that exceed it. Being throttled mid-sweep
    yields a PARTIAL answer that reads like a complete one."""
    assert provider._MIN_INTERVAL >= 0.1


def _wrap(obj):
    """Adapt a stub client to the awaited `_get_client()` call."""
    async def _get():
        return obj

    return _get()


async def test_a_403_rate_threshold_is_retried_as_rate_limited(fresh, monkeypatch):
    """value-machine: SEC serves its fair-access throttle as a 403 'Request Rate Threshold
    Exceeded'; it is backed off and retried, never reported as a rejected identity."""
    from value_machine.providers.sec_edgar import provider as prov

    seen = {"n": 0}

    class Resp:
        headers: dict = {}

        def __init__(self, code, text):
            self.status_code, self.text = code, text

    async def fake_get(url):
        seen["n"] += 1
        return Resp(403, "Request Rate Threshold Exceeded") if seen["n"] == 1 else Resp(200, "ok")

    class Client:
        is_closed = False
        get = staticmethod(fake_get)

    waits = []

    async def fake_sleep(s):
        waits.append(s)
    monkeypatch.setattr(prov.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(fresh, "_pace", lambda: _noop())
    monkeypatch.setattr(fresh, "_get_client", lambda: _wrap(Client()))
    assert await fresh._fetch_live("https://www.sec.gov/x") == "ok"
    assert waits == [prov.RATE_THRESHOLD_BACKOFF] and seen["n"] == 2


async def _noop():
    return None


class _Resp5xx:
    def __init__(self, status, text=""):
        self.status_code, self.text, self.headers = status, text, {}


def _gateway(fresh, monkeypatch, failures: int):
    """SEC renvoie 504 `failures` fois puis 200 ; rend (compteur d'appels, attentes)."""
    seen = {"n": 0}
    waits: list[float] = []

    async def fake_get(url):
        seen["n"] += 1
        return _Resp5xx(504) if seen["n"] <= failures else _Resp5xx(200, "ok")

    class Client:
        is_closed = False
        get = staticmethod(fake_get)

    async def fake_sleep(s):
        waits.append(s)
    monkeypatch.setattr(provider.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(fresh, "_pace", lambda: _noop())
    monkeypatch.setattr(fresh, "_get_client", lambda: _wrap(Client()))
    return seen, waits


async def test_a_504_burst_of_about_30_seconds_is_absorbed(fresh, monkeypatch):
    """0.1.1 : un 504 passager de la SEC (vu sur companyfacts) ne doit pas faire echouer
    l'appel ; 5 essais, attentes 2, 4, 8, 16 s (30 s en tout)."""
    seen, waits = _gateway(fresh, monkeypatch, failures=4)
    assert await fresh._fetch_live("https://data.sec.gov/x") == "ok"
    assert seen["n"] == 5 and waits == [2.0, 4.0, 8.0, 16.0]


async def test_a_lasting_504_still_fails_after_five_attempts(fresh, monkeypatch):
    seen, waits = _gateway(fresh, monkeypatch, failures=99)
    with pytest.raises(EdgarError) as exc:
        await fresh._fetch_live("https://data.sec.gov/x")
    assert exc.value.code is ErrorCode.UPSTREAM_ERROR and "504" in exc.value.message
    assert seen["n"] == 5 and sum(waits) == 30.0
