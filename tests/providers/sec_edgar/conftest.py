"""Shared fixtures. Hermetic by construction: nothing here touches the network.

Recorded fixtures rather than synthetic ones, for
its reason: this package's risk is PARSING. SEC changes a document format, a parser
must go red, and you re-record the fixture rather than loosening the parser. (A suite
whose risk is arithmetic is better synthetic — you cannot assert a property of a
recorded panel whose right answer you do not know.)

The standing caveat from CLAUDE.md applies here too and is worth restating: a green
run against a recorded fixture proves the parser handles what SEC served WHEN THE
FIXTURE WAS CAPTURED. It cannot prove the parser handles what SEC serves today. When
you touch a parser, spot-check it against a freshly fetched document.
"""
from __future__ import annotations

import gzip
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> str:
    """Read a recorded fixture by filename.

    `*.gz` fixtures are whole SEC documents (a 10-K is ~2MB of HTML, a 20-F ~10MB),
    stored gzipped and decompressed here. They are kept WHOLE on purpose: the
    business-section extractor's main trap is the table of contents, and a trimmed
    excerpt would quietly remove the very thing the tests must prove it skips.
    """
    path = FIXTURES / name
    if not path.is_file():
        raise AssertionError(f"missing fixture {name!r} in {FIXTURES}")
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8", newline="") as fh:
            return fh.read()
    return path.read_text(encoding="utf-8")


@pytest.fixture
def fixture():
    return load


@pytest.fixture
def patched_fetch(monkeypatch):
    """Install a routing table over the provider's single network seam.

    `provider.EdgarProvider.fetch` is the only place this package makes an HTTP
    request, so patching it here makes the whole service layer testable offline —
    the usual provider.fetch patching.

    The installed stub records every path it was asked for, which lets a test assert
    on the REQUESTS as well as the answers — the difference between "the service
    returned the right shape" and "the service asked SEC for the right documents".
    """
    from value_machine.providers.sec_edgar import provider

    def install(routes: dict[str, str], *, calls: list | None = None):
        recorded = calls if calls is not None else []

        async def fake_fetch(self, path, *, host="data", fresh_ttl=0.0, store=True):
            recorded.append((host, path))
            for pattern, payload in routes.items():
                if pattern in path:
                    if isinstance(payload, Exception):
                        raise payload
                    return payload
            from value_machine.providers.sec_edgar.errors import ErrorCode, EdgarError

            raise EdgarError(
                ErrorCode.NO_RESULTS, f"no stub route matched {host}:{path}"
            )

        monkeypatch.setattr(provider.EdgarProvider, "fetch", fake_fetch)
        return recorded

    return install


@pytest.fixture(autouse=True)
def _valid_sec_user_agent(monkeypatch):
    """value-machine: the provider refuses to build a client without a real
    SEC_USER_AGENT. Tests are hermetic, so a syntactically valid test identity is enough."""
    monkeypatch.setenv("SEC_USER_AGENT", "ValueMachineTests research (tests@value-machine.invalid)")
