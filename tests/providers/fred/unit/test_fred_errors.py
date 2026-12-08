"""The wire contract. The fourth first-party server to use this exact shape."""
from __future__ import annotations

from value_machine.providers.fred.errors import (
    ErrorCode,
    FredError,
    is_error,
    make_error,
)


def test_envelope_shape_matches_the_house_contract():
    payload = make_error(ErrorCode.UNKNOWN_SERIES, "nope")
    assert set(payload) == {"error"}
    assert set(payload["error"]) == {"code", "message", "retryable"}
    assert is_error(payload)


def test_retryable_is_derived_from_the_code():
    assert make_error(ErrorCode.TIMEOUT, "x")["error"]["retryable"] is True
    assert make_error(ErrorCode.RATE_LIMITED, "x")["error"]["retryable"] is True
    # A bad series, a missing key and a rejected key do not fix themselves.
    assert make_error(ErrorCode.UNKNOWN_SERIES, "x")["error"]["retryable"] is False
    assert make_error(ErrorCode.MISSING_CREDENTIALS, "x")["error"]["retryable"] is False
    assert make_error(ErrorCode.INVALID_CREDENTIALS, "x")["error"]["retryable"] is False


def test_missing_and_invalid_credentials_are_distinct_codes():
    """One has a working silent fallback (no key -> keyless path); the other must
    never get one. Collapsing them would let a revoked key degrade quietly."""
    assert ErrorCode.MISSING_CREDENTIALS != ErrorCode.INVALID_CREDENTIALS


def test_none_extras_are_dropped_but_false_and_zero_survive():
    payload = make_error(ErrorCode.NO_RESULTS, "x", hint=None, count=0, partial=False)
    assert "hint" not in payload["error"]
    assert payload["error"]["count"] == 0
    assert payload["error"]["partial"] is False


def test_is_error_rejects_a_bare_string_error():
    assert not is_error({"error": "something went wrong"})
    assert not is_error({"data": 1})


def test_fred_error_round_trips_to_the_envelope():
    exc = FredError(ErrorCode.UNKNOWN_SERIES, "no", suggestions=["DGS10"])
    assert exc.to_payload()["error"]["suggestions"] == ["DGS10"]
