"""Structured error contract — the same shape as the other providers.

Every tool returns data or a structured error envelope; it never raises across the
MCP boundary::

    {"error": {"code": "<ErrorCode>", "message": "...", "retryable": bool, ...extra}}

Identical to sec_edgar's on purpose. The error contract is "errors are
data" and a client branches on ``payload["error"]["code"]``. A source that returns a
bare ``{"error": "string"}`` instead forces every client into an ``isinstance`` check;
a second envelope shape would earn a second trap and a second guard.
"""
from __future__ import annotations

from enum import Enum
from typing import Any


class ErrorCode(str, Enum):
    """Stable, machine-branchable error codes. Values are the wire strings."""

    INVALID_PARAMS = "INVALID_PARAMS"
    # FRED knows no such series id. Distinct from NO_RESULTS: "FRED has never heard
    # of BAMLH0A0HYM3" is a typo, while "this series exists and returned no
    # observations in your window" is a fact about the window.
    UNKNOWN_SERIES = "UNKNOWN_SERIES"
    # Only raised on the paths that GENUINELY require a key (series search, metadata).
    # Observations never raise this — they fall back to the keyless endpoint, and say
    # so in the payload. See provider._resolve_path.
    MISSING_CREDENTIALS = "MISSING_CREDENTIALS"
    # The configured key was rejected. Deliberately NOT the same as missing: a bad
    # key is a fixable config error that must never be mistaken for "no key present",
    # because the latter has a silent working fallback and this must not.
    INVALID_CREDENTIALS = "INVALID_CREDENTIALS"
    RATE_LIMITED = "RATE_LIMITED"
    UPSTREAM_ERROR = "UPSTREAM_ERROR"
    TIMEOUT = "TIMEOUT"
    PARSE_FAILED = "PARSE_FAILED"
    NO_RESULTS = "NO_RESULTS"


_RETRYABLE = {
    ErrorCode.RATE_LIMITED,
    ErrorCode.UPSTREAM_ERROR,
    ErrorCode.TIMEOUT,
}


def make_error(code: ErrorCode, message: str, **fields: Any) -> dict[str, Any]:
    """Build the structured error envelope. ``retryable`` is derived from the code
    unless explicitly overridden in ``fields``."""
    err: dict[str, Any] = {
        "code": code.value,
        "message": message,
        "retryable": fields.pop("retryable", code in _RETRYABLE),
    }
    for key, value in fields.items():
        if value is not None:
            err[key] = value
    return {"error": err}


def is_error(payload: Any) -> bool:
    """True if ``payload`` is a structured error envelope."""
    return (
        isinstance(payload, dict)
        and isinstance(payload.get("error"), dict)
        and "code" in payload["error"]
    )


class FredError(Exception):
    """Internal signal carrying a structured error, caught at the tool boundary and
    converted to an envelope. Never allowed to propagate to the MCP client."""

    def __init__(self, code: ErrorCode, message: str, **fields: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.fields = fields

    def to_payload(self) -> dict[str, Any]:
        return make_error(self.code, self.message, **self.fields)
