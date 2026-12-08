"""The wire contract. Shape-identical to fred's, on purpose —
a second envelope shape would earn a second trap and a second guard.
"""
from __future__ import annotations

from value_machine.providers.sec_edgar.errors import (
    EdgarError,
    ErrorCode,
    is_error,
    make_error,
)


def test_envelope_shape_matches_the_house_contract():
    payload = make_error(ErrorCode.UNKNOWN_TICKER, "nope")
    assert set(payload) == {"error"}
    assert set(payload["error"]) == {"code", "message", "retryable"}
    assert payload["error"]["code"] == "UNKNOWN_TICKER"
    assert is_error(payload)


def test_retryable_is_derived_from_the_code():
    assert make_error(ErrorCode.TIMEOUT, "x")["error"]["retryable"] is True
    assert make_error(ErrorCode.RATE_LIMITED, "x")["error"]["retryable"] is True
    assert make_error(ErrorCode.UPSTREAM_ERROR, "x")["error"]["retryable"] is True
    # A bad ticker, a bad form and a refused identity do not fix themselves.
    assert make_error(ErrorCode.UNKNOWN_TICKER, "x")["error"]["retryable"] is False
    assert make_error(ErrorCode.PARSE_FAILED, "x")["error"]["retryable"] is False
    assert make_error(ErrorCode.IDENTITY_REJECTED, "x")["error"]["retryable"] is False


def test_explicit_retryable_overrides_the_derivation():
    payload = make_error(ErrorCode.UPSTREAM_ERROR, "x", retryable=False)
    assert payload["error"]["retryable"] is False


def test_none_extras_are_dropped_but_false_and_zero_survive():
    payload = make_error(ErrorCode.NO_RESULTS, "x", hint=None, count=0, partial=False)
    assert "hint" not in payload["error"]
    assert payload["error"]["count"] == 0
    assert payload["error"]["partial"] is False


def test_is_error_rejects_a_bare_string_error():
    """A bare {'error': 'string'} forces every client to isinstance-check.
    This provider must never produce that shape."""
    assert not is_error({"error": "something went wrong"})
    assert not is_error({"data": 1})
    assert not is_error(None)


def test_edgar_error_round_trips_to_the_envelope():
    exc = EdgarError(ErrorCode.UNKNOWN_TICKER, "no such ticker", suggestions=["AAPL"])
    payload = exc.to_payload()
    assert payload["error"]["code"] == "UNKNOWN_TICKER"
    assert payload["error"]["suggestions"] == ["AAPL"]
