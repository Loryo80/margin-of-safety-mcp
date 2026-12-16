"""Structured error contract — deliberately identical in SHAPE to fred's.

Every tool returns data or a structured error envelope; it never raises across the
MCP boundary. The envelope is always::

    {"error": {"code": "<ErrorCode>", "message": "...", "retryable": bool, ...extra}}

One shape across providers is the whole point. The error contract is "errors are
data", and a client branches on ``payload["error"]["code"]``. A source that returns a
bare ``{"error": "string"}`` instead forces every client to ``isinstance``-check
first; a second envelope shape would earn itself a second trap and a second guard.
So: same shape, no exceptions.
"""
from __future__ import annotations

from enum import Enum
from typing import Any


class ErrorCode(str, Enum):
    """Stable, machine-branchable error codes. Values are the wire strings."""

    INVALID_PARAMS = "INVALID_PARAMS"
    # The ticker is well-formed but SEC's own company_tickers.json does not map it to
    # a CIK. Distinct from NO_RESULTS on purpose: "this issuer does not file with the
    # SEC" (a foreign listing, an ETF share class, a delisted shell) is a different
    # fact from "this issuer files, and filed nothing matching your query".
    UNKNOWN_TICKER = "UNKNOWN_TICKER"
    UNKNOWN_CIK = "UNKNOWN_CIK"
    INVALID_FORM_TYPE = "INVALID_FORM_TYPE"
    # SEC's fair-access rule: an undeclared or generic User-Agent is refused outright
    # with 403 + a text body explaining the policy. Separated from UPSTREAM_ERROR
    # because the fix is a config change, not a retry — see provider.resolve_user_agent.
    IDENTITY_REJECTED = "IDENTITY_REJECTED"
    # value-machine: no usable SEC_USER_AGENT configured; caught before any request.
    MISSING_IDENTITY = "MISSING_IDENTITY"
    RATE_LIMITED = "RATE_LIMITED"
    UPSTREAM_ERROR = "UPSTREAM_ERROR"
    TIMEOUT = "TIMEOUT"
    # A document was fetched but its structure was not what this parser knows how to
    # read. Raised, never swallowed into an empty list — see parsers.py's header for
    # why a silent empty is the single most dangerous return value in this package.
    PARSE_FAILED = "PARSE_FAILED"
    NO_RESULTS = "NO_RESULTS"
    # An annual report WAS fetched and parsed, but the headings bounding the business
    # section could not be paired into real text (or a 40-F carries no exhibit that
    # identifies itself as the Annual Information Form). Distinct from PARSE_FAILED:
    # the document is fine, the SECTION is not locatable — and the tool refuses
    # rather than returning the whole document or one table-of-contents line.
    SECTION_NOT_FOUND = "SECTION_NOT_FOUND"


# Codes that mean "try again later" — the agent can back off and retry.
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
    # Drop None-valued extras so the payload stays clean, but keep explicit False/0.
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


class EdgarError(Exception):
    """Internal signal carrying a structured error, caught at the tool boundary and
    converted to an envelope. Never allowed to propagate to the MCP client."""

    def __init__(self, code: ErrorCode, message: str, **fields: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.fields = fields
        # True when retries stopped because of ANOTHER outage of the same response: says nothing to other responses.
        self.cut_short = False

    def to_payload(self) -> dict[str, Any]:
        return make_error(self.code, self.message, **self.fields)
