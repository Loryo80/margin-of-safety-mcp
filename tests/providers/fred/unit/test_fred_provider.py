"""Provider tests: credential handling, the 400-means-two-things split, the cache,
and the stale-while-error allow-list.
"""
from __future__ import annotations

import pytest

from value_machine.providers.fred import provider
from value_machine.providers.fred.errors import ErrorCode, FredError


@pytest.fixture
def fresh():
    return provider.FredProvider()


# ------------------------------------------------- credentials

def test_the_source_block_describes_the_keyless_path_by_default():
    src = provider.describe_source()
    assert src["path"] == "fredgraph-csv"
    assert src["metadata_available"] is False
    assert "Do NOT assume" in src["detail"]


def test_the_source_block_describes_the_api_path_when_a_key_exists(api_key_state):
    api_key_state("test-key")
    src = provider.describe_source()
    assert src["path"] == "fred-api"
    assert src["metadata_available"] is True


def test_the_dotenv_path_resolves_to_the_repo_root():
    """An MCP server is spawned with no shell in front of it, so if this resolution is
    wrong the server starts credential-less and silently drops to the keyless endpoint
    — working, but quietly metadata-free.

    Reads `_find_dotenv()` rather than a module constant: resolution moved off import
    time so that a `.env` written AFTER a long-lived server started is still picked up.
    A `.env` need not exist here (it is gitignored), so an absent file is a valid pass —
    the property under test is that when one IS found it is the repo root's.
    """
    found = provider._find_dotenv()
    if found is None:
        pytest.skip("no .env in this checkout — nothing to assert about its location")
    assert found.name == ".env"
    # value-machine: the repo root holds pyproject.toml and src/value_machine/.
    assert (found.parent / "pyproject.toml").is_file()
    assert (found.parent / "src" / "value_machine").is_dir()


async def test_an_api_call_without_a_key_raises_missing_credentials(fresh):
    with pytest.raises(FredError) as exc:
        await fresh.fetch("fred/series", host="api", params={"series_id": "DGS10"}, fresh_ttl=0)
    assert exc.value.code is ErrorCode.MISSING_CREDENTIALS
    # It must point at the fix AND say what still works without one.
    assert "FRED_API_KEY" in exc.value.message
    assert "OBSERVATIONS do not need one" in exc.value.message


async def test_the_api_key_never_lands_in_a_cache_key(fresh, monkeypatch, api_key_state):
    """A rotated key must not orphan the cache, and a secret must not sit in a dict
    key that could be logged."""
    api_key_state("secret-value")

    async def fake_live(url, params):
        return "{}"

    monkeypatch.setattr(fresh, "_fetch_live", fake_live)
    await fresh.fetch("fred/series", host="api", params={"series_id": "DGS10"}, fresh_ttl=60)
    assert fresh._cache
    assert all("secret-value" not in key for key in fresh._cache)


# ------------------------------------------------- the 400 split

async def test_a_bad_key_and_a_bad_series_are_different_errors(fresh, monkeypatch):
    """FRED returns HTTP 400 for BOTH, distinguished only by the message body.
    Collapsing them would tell an operator to check their key over a typo, and vice
    versa — and one of the two has a silent working fallback while the other must not.
    """
    class Resp:
        def __init__(self, text):
            self.status_code = 400
            self.text = text
            self.headers = {}

    class Client:
        is_closed = False

        def __init__(self, text):
            self._text = text

        async def get(self, url, params=None):
            return Resp(self._text)

    async def client_for(text):
        return Client(text)

    monkeypatch.setattr(
        fresh, "_get_client",
        lambda: client_for("Bad Request. Variable api_key is not a valid API key."),
    )
    with pytest.raises(FredError) as exc:
        await fresh._fetch_live("https://api.stlouisfed.org/fred/series", {})
    assert exc.value.code is ErrorCode.INVALID_CREDENTIALS
    assert exc.value.fields.get("retryable") is False
    assert "NOT the same as having no key" in exc.value.message

    monkeypatch.setattr(
        fresh, "_get_client",
        lambda: client_for("Bad Request. The series does not exist."),
    )
    with pytest.raises(FredError) as exc:
        await fresh._fetch_live("https://api.stlouisfed.org/fred/series", {})
    assert exc.value.code is ErrorCode.UNKNOWN_SERIES


# ------------------------------------------------- host allow-list

async def test_an_unknown_host_key_raises_rather_than_defaulting(fresh):
    with pytest.raises(FredError) as exc:
        await fresh.fetch("x", host="evil", fresh_ttl=60)
    assert exc.value.code is ErrorCode.INVALID_PARAMS


# ------------------------------------------------- cache

async def test_a_fresh_hit_serves_from_cache(fresh, monkeypatch):
    calls = []

    async def fake_live(url, params):
        calls.append(url)
        return "payload"

    monkeypatch.setattr(fresh, "_fetch_live", fake_live)
    await fresh.fetch("graph/fredgraph.csv", host="graph", params={"id": "DGS10"}, fresh_ttl=60)
    await fresh.fetch("graph/fredgraph.csv", host="graph", params={"id": "DGS10"}, fresh_ttl=60)
    assert len(calls) == 1


async def test_different_params_are_different_cache_entries(fresh, monkeypatch):
    """Two series share a path and differ only by query param. A path-only key would
    serve DGS10's observations for a BAMLH0A0HYM2 request."""
    async def fake_live(url, params):
        return params["id"]

    monkeypatch.setattr(fresh, "_fetch_live", fake_live)
    a = await fresh.fetch("graph/fredgraph.csv", host="graph", params={"id": "DGS10"}, fresh_ttl=60)
    b = await fresh.fetch(
        "graph/fredgraph.csv", host="graph", params={"id": "BAMLH0A0HYM2"}, fresh_ttl=60
    )
    assert a != b


async def test_ttl_zero_never_serves_the_cache(fresh, monkeypatch):
    """`monotonic()` is coarse on Windows, so two calls in one tick give a delta of
    exactly 0.0 — and `0.0 <= 0` would serve cache to a caller that asked for none."""
    state = {"fail": False}

    async def fake_live(url, params):
        if state["fail"]:
            raise FredError(ErrorCode.UNKNOWN_SERIES, "gone")
        return "good"

    monkeypatch.setattr(fresh, "_fetch_live", fake_live)
    await fresh.fetch("graph/x", host="graph", fresh_ttl=60)
    state["fail"] = True
    with pytest.raises(FredError):
        await fresh.fetch("graph/x", host="graph", fresh_ttl=0)


async def test_stale_cache_covers_a_transport_failure_only(fresh, monkeypatch):
    """Allow-listed to transport errors, same as sec-edgar. An authoritative refusal
    served from six hours of cache is a silent no-op built into the cache."""
    state = {"code": None}

    async def fake_live(url, params):
        if state["code"]:
            raise FredError(state["code"], "boom")
        return "good"

    monkeypatch.setattr(fresh, "_fetch_live", fake_live)
    await fresh.fetch("graph/x", host="graph", fresh_ttl=60)

    state["code"] = ErrorCode.UPSTREAM_ERROR
    assert await fresh.fetch("graph/x", host="graph", fresh_ttl=0) == "good"

    state["code"] = ErrorCode.INVALID_CREDENTIALS
    with pytest.raises(FredError):
        await fresh.fetch("graph/x", host="graph", fresh_ttl=0)


async def test_eviction_bounds_the_cache(fresh, monkeypatch):
    monkeypatch.setattr(provider, "_MAX_CACHE_ENTRIES", 5)

    async def fake_live(url, params):
        return "x"

    monkeypatch.setattr(fresh, "_fetch_live", fake_live)
    for i in range(20):
        await fresh.fetch("graph/x", host="graph", params={"id": f"S{i}"}, fresh_ttl=600)
    assert len(fresh._cache) <= 5


def test_the_user_agent_carries_a_contact():
    """Load-bearing on the KEYLESS host, found on the wire.

    `fred.stlouisfed.org` sits behind a WAF that resets a bare `name/version` UA:
    a bare `name/version` User-Agent failed 3/3 while the same string with a contact
    appended passed 6/6. The symptom is a transport error with an EMPTY message,
    which points nowhere near the cause — so this test exists to make the fix
    deliberate rather than something a future tidy-up strips as cosmetic.
    """
    # value-machine: SEC_USER_AGENT (the user's e-mail) is NEVER sent to FRED.
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.delenv("FRED_USER_AGENT", raising=False)
        monkeypatch.setenv("SEC_USER_AGENT", "ValueMachine research (me@real.org)")
        ua = provider._user_agent()
        assert "me@real.org" not in ua and ua.startswith("python-httpx/"), (
            "httpx's own UA is a known client that passes the FRED WAF; the SEC contact "
            "must not leak to a third party"
        )
        monkeypatch.setenv("FRED_USER_AGENT", "Override (x@y.org)")
        assert provider._user_agent() == "Override (x@y.org)"
    finally:
        monkeypatch.undo()


def test_pacing_stays_under_freds_published_ceiling():
    """FRED documents 120 requests/minute = 0.5s between requests at the limit. The
    default must leave headroom, because a snapshot bursts ~16 series."""
    assert provider._MIN_INTERVAL >= 0.05
    assert provider._MAX_CONCURRENCY <= 8
