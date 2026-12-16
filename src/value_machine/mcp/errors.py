"""Frontiere d'erreur des outils MCP.

Chaque outil est decore par ``tool_errors`` : toute exception devient une ``ToolError`` du SDK
(``isError: true`` cote client) dont le texte est l'enveloppe JSON commune aux fournisseurs ::

    {"error": {"code": "...", "message": "...", "retryable": bool, ...}}

Erreurs fournisseur (``EdgarError``, ``FredError``) : leur ``to_payload()``. Prix : ``PRICE_ERROR``.
XBRL : ``XBRL_ERROR`` (ou son code de perimetre). Tout le reste : ``INTERNAL_ERROR`` avec un
message generique, le detail allant au journal (stderr). Toute valeur d'identifiant connue est remplacee par ``[redacted]``
dans l'enveloppe comme dans le journal.

C'est aussi ici que commence et finit un appel (0.1.32, S45.1) : rang dans la file des requetes SEC, memoire des fichiers bruts,
notifications de progression.
"""
from __future__ import annotations

import functools
import json
import logging
import traceback
from collections.abc import Awaitable, Callable
from typing import Any, ParamSpec, TypeVar

from mcp.server.mcpserver.exceptions import ToolError

from value_machine import credentials
from value_machine.mcp.progress import reporting
from value_machine.providers.fred.errors import FredError
from value_machine.providers.prices.alpaca import PriceAuthError, PriceProviderError
from value_machine.providers.prices.pit import PriceError
from value_machine.providers.sec_edgar import raw_files
from value_machine.providers.sec_edgar.errors import EdgarError
from value_machine.providers.sec_edgar.request_queue import call_scope
from value_machine.quant.parser_xbrl import XbrlError

log = logging.getLogger("value_machine.mcp")

REDACTED = "[redacted]"
# Une valeur plus courte n'est pas masquee : elle remplacerait des sous-chaines banales
# ("abc" dans tout un message) sans proteger un vrai secret (aucune cle reelle n'est si courte).
MIN_SECRET_LEN = 4
INTERNAL_MESSAGE = "Unexpected internal error in the server; details are in the server log."

P = ParamSpec("P")
R = TypeVar("R")


def mask(text: str) -> str:
    """``text`` sans aucune valeur d'identifiant connue (les plus longues d'abord)."""
    secrets = sorted((s for s in credentials.secret_values() if len(s) >= MIN_SECRET_LEN),
                     key=len, reverse=True)
    for secret in secrets:
        text = text.replace(secret, REDACTED)
    return text


def _mask_payload(obj: Any) -> Any:
    if isinstance(obj, str):
        return mask(obj)
    if isinstance(obj, dict):
        return {k: _mask_payload(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_mask_payload(v) for v in obj]
    return obj


def envelope(code: str, message: str, *, retryable: bool = False, **fields: Any) -> dict[str, Any]:
    """Enveloppe d'erreur commune (meme forme que celle des fournisseurs)."""
    return {"error": {"code": code, "message": message, "retryable": retryable, **fields}}


def to_tool_error(payload: dict[str, Any]) -> ToolError:
    """``ToolError`` dont le texte est ``payload`` masque, en JSON."""
    return ToolError(json.dumps(_mask_payload(payload), ensure_ascii=True))


def payload_for(exc: BaseException) -> dict[str, Any]:
    """Enveloppe correspondant a ``exc`` (non masquee ; ``to_tool_error`` masque)."""
    if isinstance(exc, (EdgarError, FredError)):
        return exc.to_payload()
    if isinstance(exc, PriceError):
        retryable = isinstance(exc, PriceProviderError) and not isinstance(exc, PriceAuthError)
        return envelope("PRICE_ERROR", str(exc), retryable=retryable)
    if isinstance(exc, XbrlError):
        return envelope(exc.code or "XBRL_ERROR", str(exc))
    log.error("internal error: %s", mask("".join(traceback.format_exception(exc)).rstrip()))
    return envelope("INTERNAL_ERROR", INTERNAL_MESSAGE)


def tool_errors(fn: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
    """Decorateur d'outil async : toute exception -> ``ToolError`` a enveloppe JSON masquee."""
    @functools.wraps(fn)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            with call_scope() as call, raw_files.scope():
                async with reporting(call):
                    return await fn(*args, **kwargs)
        except ToolError as exc:  # deja une enveloppe : on la masque seulement
            raise ToolError(mask(str(exc))) from None
        except Exception as exc:  # noqa: BLE001 - frontiere : rien ne sort sans enveloppe
            raise to_tool_error(payload_for(exc)) from None
    return wrapper
