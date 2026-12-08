"""Shared fixtures. Hermetic by construction: nothing here touches the network, and
nothing here reads the real ``FRED_API_KEY``.

That second point is load-bearing. This package's central behaviour — which endpoint
answers — is selected by whether a key is configured, so a suite that inherited the
developer's real key would silently only ever test one of the two paths, and would
pass or fail differently on a machine without one. Every test therefore states the
key state it is testing via the ``api_key_state`` fixture.
"""
from __future__ import annotations

from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> str:
    path = FIXTURES / name
    if not path.is_file():
        raise AssertionError(f"missing fixture {name!r} in {FIXTURES}")
    return path.read_text(encoding="utf-8")


@pytest.fixture
def fixture():
    return load


@pytest.fixture(autouse=True)
def no_ambient_key(monkeypatch):
    """Default every test to the KEYLESS path unless it opts in.

    Autouse and deliberately restrictive: `provider.api_key()` loads the repo-root
    .env itself, so without this the real key leaks into every test and the keyless
    branch would never actually run here.
    """
    from value_machine.providers.fred import provider

    monkeypatch.setattr(provider, "api_key", lambda: None)


@pytest.fixture
def api_key_state(monkeypatch):
    """Explicitly set the configured-key state for one test."""
    from value_machine.providers.fred import provider

    def install(key):
        monkeypatch.setattr(provider, "api_key", lambda: key)
        return key

    return install


@pytest.fixture
def patched_fetch(monkeypatch):
    """Install a routing table over the provider's single network seam.

    Records `(host, path, params)` for every call, so a test can assert on the
    REQUESTS as well as the answers — the difference between "the service returned
    the right shape" and "the service asked FRED for the right thing on the right
    endpoint". For this package that distinction IS the feature under test.
    """
    from value_machine.providers.fred import provider

    def install(routes: dict[str, object], *, calls: list | None = None):
        recorded = calls if calls is not None else []

        async def fake_fetch(self, path, *, host, params=None, fresh_ttl=0.0):
            params = dict(params or {})
            recorded.append((host, path, params))
            # Match against the path AND the param values. On the keyless path the
            # series id travels as `?id=DGS10` rather than in the path, so a
            # path-only matcher silently matches nothing for every keyless route —
            # which is a stub that answers "no route" to a correct request and looks
            # like the code under test is broken.
            haystack = " ".join([path, *(str(v) for v in params.values())])
            for pattern, payload in routes.items():
                if pattern in haystack:
                    if isinstance(payload, Exception):
                        raise payload
                    return payload
            from value_machine.providers.fred.errors import ErrorCode, FredError

            raise FredError(
                ErrorCode.NO_RESULTS, f"no stub route matched {host}:{path}"
            )

        monkeypatch.setattr(provider.FredProvider, "fetch", fake_fetch)
        return recorded

    return install
