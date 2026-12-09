"""Regressions for the 2026-07-25 `/code-review` findings on the FRED provider."""
from __future__ import annotations

from datetime import date

import pytest

from value_machine.providers.fred import provider, service
from value_machine.providers.fred.errors import ErrorCode, FredError

_ROWS = [{"date": f"2026-07-{d:02d}", "value": 4.70 + d / 100} for d in range(1, 24)]


@pytest.fixture()
def frozen(monkeypatch):
    monkeypatch.setattr(service, "_today", lambda: date(2026, 7, 25))


async def _fake_obs(*_a, **_k):
    return list(_ROWS)


async def _boom_metadata(*_a, **_k):
    raise FredError(ErrorCode.RATE_LIMITED, "429 from /fred/series")


async def _ok_metadata(*_a, **_k):
    return {"title": "T", "units": "Percent", "frequency": "Daily",
            "seasonal_adjustment": "NSA", "last_updated": "2026-07-24"}


async def test_a_metadata_failure_does_not_discard_good_observations(frozen, monkeypatch):
    """The two halves hit DIFFERENT endpoints and only one is essential.

    Before the fix `asyncio.gather` had no `return_exceptions=True`, so a transient
    429/5xx on `/fred/series` discarded observations that had fetched perfectly. Via
    `snapshot()`'s per-series error rows, one metadata hiccup could blank an entire
    16-series macro board.
    """
    monkeypatch.setattr(service, "_observations", _fake_obs)
    monkeypatch.setattr(service, "_metadata", _boom_metadata)

    payload = await service.series("DGS10", years=1)

    assert payload["latest"]["value"] == pytest.approx(_ROWS[-1]["value"])
    assert payload["observations_returned"] > 0
    # Metadata degrades to null — already the keyless path's normal, modelled state.
    assert payload["units"] is None
    assert payload["frequency"] is None


async def test_a_failed_metadata_fetch_is_distinguishable_from_no_key(frozen, monkeypatch):
    """Two different states that must not collapse into one message.

    Keyless is expected and permanent; a failed fetch on the KEYED path is transient
    and retryable. Telling the second one to "set FRED_API_KEY" sends the reader to
    fix a key that is already set.
    """
    monkeypatch.setattr(service, "_observations", _fake_obs)
    monkeypatch.setattr(service, "_metadata", _boom_metadata)

    payload = await service.series("DGS10", years=1)

    assert payload["metadata_status"] == "FETCH_FAILED"
    assert "unavailable this call" in payload["metadata_caveat"]
    assert "FRED_API_KEY" not in payload["metadata_caveat"]


async def test_an_observations_failure_still_raises(frozen, monkeypatch):
    """The fix must degrade the OPTIONAL half only.

    Observations are the payload; there is nothing to degrade to, and swallowing that
    failure would be the quiet-fallback this package's docstring forbids.
    """
    async def _boom_obs(*_a, **_k):
        raise FredError(ErrorCode.UPSTREAM_ERROR, "observations endpoint down")

    monkeypatch.setattr(service, "_observations", _boom_obs)
    monkeypatch.setattr(service, "_metadata", _ok_metadata)

    with pytest.raises(FredError) as exc:
        await service.series("DGS10", years=1)
    assert exc.value.code is ErrorCode.UPSTREAM_ERROR


async def test_healthy_metadata_carries_no_caveat(frozen, monkeypatch):
    """Non-vacuity: the caveat must appear only when something actually degraded."""
    monkeypatch.setattr(service, "_observations", _fake_obs)
    monkeypatch.setattr(service, "_metadata", _ok_metadata)

    payload = await service.series("DGS10", years=1)

    assert payload["units"] == "Percent"
    assert "metadata_caveat" not in payload
    assert "metadata_status" not in payload


# ------------------------------------------------------------------ provider hygiene

def _executable_source(path: str) -> str:
    """Module source with comments AND docstrings removed.

    Checking raw text does not work here, and the reason is worth stating because it
    has now bitten three separate guards in this project: the prose explaining a
    forbidden pattern NAMES that pattern, so a text search matches the fix's own
    documentation and reports the bug it just fixed. Stripping `#` lines is not enough
    either — the explanation lives in a docstring. Round-tripping through the AST
    leaves only what actually executes.
    """
    import ast

    tree = ast.parse(open(path, encoding="utf-8").read())
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", [])
            if (body and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                node.body = body[1:] or [ast.Pass()]
    return ast.unparse(tree)


def test_dotenv_is_resolved_by_SEARCH_not_by_a_hardcoded_depth():
    """The `parents[4]` pattern breaks as soon as the package moves one level deeper.

    Correct until the package moves, then silently wrong — `load_dotenv` returns False
    for a missing path without raising, so the server runs keyless with a valid key on
    disk and nothing says so.
    """
    code = _executable_source(provider.__file__)
    assert "parents[4]" not in code, "hardcoded .env depth is back in executable code"
    assert "_find_dotenv" in code


def test_the_source_check_above_is_not_fooled_by_prose():
    """Non-vacuity for the helper itself.

    If `_executable_source` failed to strip docstrings, the test above would go red on
    the very comment describing the fix — which is exactly how its first cut failed.
    """
    assert "parents[4]" in open(provider.__file__, encoding="utf-8").read(), (
        "the explanatory prose naming the forbidden pattern is gone, so the test above "
        "can no longer prove it is reading code rather than comments"
    )
    assert "parents[4]" not in _executable_source(provider.__file__)


@pytest.mark.parametrize("module_name, env_var", [
    ("value_machine.providers.fred.provider", "FRED_MAX_RETRIES"),
    ("value_machine.providers.sec_edgar.provider", "SEC_EDGAR_MAX_RETRIES"),
])
def test_max_retries_cannot_be_configured_to_zero(monkeypatch, module_name, env_var):
    """A 0 skipped the retry loop entirely, so the trailing `assert last_exc is not
    None` fired as a bare AssertionError — which the tool boundary renders as a
    message-less "Unexpected error:". A config typo must not present as an
    unexplained fault.

    THIS TEST'S FIRST CUT WAS VACUOUS and is worth describing, because the failure is
    subtle and the test still passed. It asserted `provider._MAX_RETRIES >= 1` — a
    module constant computed AT IMPORT TIME from the default "3", so it read 3 both
    before and after the fix — and then re-implemented `max(1, ...)` inside the test
    and asserted on its own arithmetic, never touching the production module at all.
    It passed against the unfixed code.

    The constant is import-time, so exercising it requires setting the environment and
    RELOADING. Both packages are covered here rather than only fred: the identical
    clamp exists in sec-edgar and had no test whatsoever.
    """
    import importlib

    module = importlib.import_module(module_name)
    monkeypatch.setenv(env_var, "0")
    try:
        reloaded = importlib.reload(module)
        assert reloaded._MAX_RETRIES == 1, (
            f"{module_name}._MAX_RETRIES is {reloaded._MAX_RETRIES} with {env_var}=0 — "
            "the retry loop body never executes and the trailing assert fires as a bare "
            "AssertionError with no message"
        )
    finally:
        # Restore the module to its default-env state for every later test in the run.
        monkeypatch.delenv(env_var, raising=False)
        importlib.reload(module)


@pytest.mark.parametrize("module_name, env_var", [
    ("value_machine.providers.fred.provider", "FRED_MAX_RETRIES"),
    ("value_machine.providers.sec_edgar.provider", "SEC_EDGAR_MAX_RETRIES"),
])
def test_a_configured_retry_count_is_still_honoured(monkeypatch, module_name, env_var):
    """Non-vacuity for the clamp: it must floor at 1, not overwrite the setting."""
    import importlib

    module = importlib.import_module(module_name)
    monkeypatch.setenv(env_var, "7")
    try:
        assert importlib.reload(module)._MAX_RETRIES == 7
    finally:
        monkeypatch.delenv(env_var, raising=False)
        importlib.reload(module)


# ------------------------------------- the degradation signal must reach snapshot()

async def test_a_metadata_failure_is_VISIBLE_on_the_snapshot_board(frozen, monkeypatch):
    """REGRESSION — the signal was computed in `series()` and dropped by `snapshot()`.

    `snapshot()` projects a fixed subset of each row, so `metadata_status` and
    `metadata_caveat` never survived. On a KEYED server a transient /fred/series
    failure produced a row indistinguishable from the keyless path: `units: null`,
    absent from `series_failed`, `series_failed_count: 0`.

    That matters because a reader takes `units: null` as
    "no API key configured", and `units` is the field deciding whether a `change_abs`
    of 0.75 is 75bp or 75%. A loud failure silently converted into a documented-benign
    state, on the most-called tool — the provider module's docstring
    names that shape.
    """
    monkeypatch.setattr(service, "_observations", _fake_obs)
    monkeypatch.setattr(service, "_metadata", _boom_metadata)
    monkeypatch.setattr(service.provider, "has_api_key", lambda: True)

    board = await service.snapshot(groups=["rates"])

    rows = board["groups"]["rates"]
    assert rows, "the board returned no rows at all"
    assert all(r.get("metadata_status") == "FETCH_FAILED" for r in rows)
    # It must not be laundered into `series_failed` either — these rows DID return
    # observations, so calling them failed is as wrong as calling them clean.
    assert board["series_failed"] == []
    assert board["metadata_degraded"], "the roll-up must name the degraded series"
    note = board["metadata_degraded_note"]
    assert "no API key" in note, "the note must warn against the exact misreading"
    assert "units" in note


async def test_a_healthy_board_carries_no_degradation_roll_up(frozen, monkeypatch):
    """CONTROL. The roll-up must appear only when something actually degraded."""
    monkeypatch.setattr(service, "_observations", _fake_obs)
    monkeypatch.setattr(service, "_metadata", _ok_metadata)

    board = await service.snapshot(groups=["rates"])

    assert "metadata_degraded" not in board
    assert board["series_failed"] == []
    assert all("metadata_status" not in r for r in board["groups"]["rates"])


def test_staleness_does_not_blame_a_missing_key_when_one_is_configured(monkeypatch):
    """REGRESSION — `_staleness`'s UNKNOWN branch said "Set FRED_API_KEY" always.

    After the degradation fix that branch is reachable WITH a working key, so it sent
    the reader to fix a key that is already set — the exact mistake the
    `metadata_status` split was written to avoid, sitting one function away.
    """
    from datetime import date

    monkeypatch.setattr(service, "_today", lambda: date(2026, 7, 25))
    monkeypatch.setattr(service.provider, "has_api_key", lambda: True)
    keyed = service._staleness(date(2026, 7, 20), None)
    assert keyed["status"] == "UNKNOWN"
    assert "Set FRED_API_KEY" not in keyed["reason"]
    assert "transient" in keyed["reason"]

    monkeypatch.setattr(service.provider, "has_api_key", lambda: False)
    keyless = service._staleness(date(2026, 7, 20), None)
    assert "Set FRED_API_KEY" in keyless["reason"], "the keyless advice must survive"


# The REAL `api_key`, captured at import — the autouse `no_ambient_key` fixture
# replaces the module attribute, so by the time a test body runs it is gone.
_REAL_API_KEY = provider.api_key


def _reset_latch(monkeypatch, *, env_key=None):
    monkeypatch.setattr(provider, "_DOTENV_LOADED", False)
    monkeypatch.setattr(provider, "_DOTENV_RESOLVED", None)
    monkeypatch.delenv("FRED_API_KEY", raising=False)
    if env_key is not None:
        monkeypatch.setenv("FRED_API_KEY", env_key)


def test_the_dotenv_latch_keys_on_the_KEY_not_on_the_FILE(monkeypatch, tmp_path):
    """REGRESSION — the latch fired on a `.env` being FOUND, so it did not fix its own bug.

    Every checkout that runs this server already has a `.env` for other credentials
    (Alpaca, in this repo), so the first `api_key()` call found one and latched
    immediately. An operator who then added `FRED_API_KEY` to that existing file got
    nothing until the process restarted — the server stayed silently on the keyless
    path with `units: null`, which a reader takes as "no key configured".
    That is verbatim the failure the constant's own comment claims to have fixed, and
    the spawn-time-credential shape that cost a full session on 2026-07-25.
    """
    dotenv = tmp_path / ".env"
    dotenv.write_text("ALPACA_API_KEY=irrelevant\n", encoding="utf-8")
    monkeypatch.setattr(provider, "_find_dotenv", lambda: dotenv)
    _reset_latch(monkeypatch)

    assert _REAL_API_KEY() is None, "the file has no FRED key"
    assert provider._DOTENV_LOADED is False, (
        "a `.env` WITHOUT the key must leave the latch open — latching here is what "
        "makes a key added later invisible until restart"
    )

    # The operator appends the key to the file the server already found.
    dotenv.write_text("ALPACA_API_KEY=irrelevant\nFRED_API_KEY=abc123\n", encoding="utf-8")
    assert _REAL_API_KEY() == "abc123", "the key added after startup must be picked up"
    assert provider._DOTENV_LOADED is True, "now it may latch — the key resolved"


def test_the_latch_closes_once_the_key_resolves(monkeypatch, tmp_path):
    """The memoisation must still WORK: a snapshot reaches `api_key()` 50+ times."""
    dotenv = tmp_path / ".env"
    dotenv.write_text("FRED_API_KEY=abc123\n", encoding="utf-8")
    calls = []

    def counted():
        calls.append(1)
        return dotenv

    monkeypatch.setattr(provider, "_find_dotenv", counted)
    _reset_latch(monkeypatch)

    assert _REAL_API_KEY() == "abc123"
    for _ in range(5):
        assert _REAL_API_KEY() == "abc123"
    assert len(calls) == 1, "resolved once, then memoised — this is why the latch exists"


def test_a_key_already_in_the_environment_latches_without_needing_a_file(monkeypatch):
    """The MCP client may pass the key in the spawn environment; no `.env` involved."""
    monkeypatch.setattr(provider, "_find_dotenv", lambda: None)
    _reset_latch(monkeypatch, env_key="from-the-environment")

    assert _REAL_API_KEY() == "from-the-environment"
    assert provider._DOTENV_LOADED is True


def test_a_raw_placeholder_in_the_environment_does_not_latch_the_dotenv(monkeypatch, tmp_path):
    """Claude Desktop passes "${user_config.fred_api_key}" when the field is empty: that is
    not a key, so the repo-root `.env` must still be read and the key resolve from it."""
    dotenv = tmp_path / ".env"
    dotenv.write_text("FRED_API_KEY=dummy-key-for-test\n", encoding="utf-8")
    monkeypatch.setattr(provider, "_find_dotenv", lambda: dotenv)
    _reset_latch(monkeypatch, env_key="${user_config.fred_api_key}")
    # load_dotenv(override=False) keeps any env value, so the placeholder must be dropped
    # by the resolver for the key to come from the file.
    assert _REAL_API_KEY() == "dummy-key-for-test"
    assert provider._DOTENV_LOADED is True


def test_a_raw_placeholder_alone_leaves_the_latch_open(monkeypatch):
    monkeypatch.setattr(provider, "_find_dotenv", lambda: None)
    _reset_latch(monkeypatch, env_key="${user_config.fred_api_key}")
    assert _REAL_API_KEY() is None
    assert provider._DOTENV_LOADED is False


def test_raw_placeholders_of_every_credential_give_way_to_the_dotenv(monkeypatch, tmp_path):
    """Revue : un placeholder brut dans SEC_USER_AGENT ou les cles Alpaca bloquait aussi la
    valeur du `.env` (load_dotenv(override=False)). Tous les ENV_NAMES sont concernes ; une
    vraie valeur de l'environnement reste prioritaire. Valeurs factices uniquement."""
    from value_machine import credentials

    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "FRED_API_KEY=dummy-fred\nSEC_USER_AGENT=ValueMachineTests research (tests@value-machine.invalid)\n"
        "ALPACA_API_KEY=dummy-alpaca-key\nALPACA_SECRET_KEY=dummy-alpaca-secret\n",
        encoding="utf-8")
    monkeypatch.setattr(provider, "_find_dotenv", lambda: dotenv)
    _reset_latch(monkeypatch, env_key="${user_config.fred_api_key}")
    monkeypatch.setenv("SEC_USER_AGENT", "${user_config.sec_user_agent}")
    monkeypatch.setenv("ALPACA_API_KEY", "  ${user_config.alpaca_api_key}  ")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "real-env-secret")       # vraie valeur : gardee

    assert _REAL_API_KEY() == "dummy-fred"
    assert credentials.lookup("SEC_USER_AGENT") == "ValueMachineTests research (tests@value-machine.invalid)"
    assert credentials.lookup("ALPACA_API_KEY") == "dummy-alpaca-key"
    assert credentials.lookup("ALPACA_SECRET_KEY") == "real-env-secret"
