"""Parametres communs aux outils MCP : validation, types decrits au client, annotations d'outil.

Tout parametre refuse devient une ``ToolError`` ``INVALID_PARAMS`` (enveloppe commune) dont le
message dit la forme attendue ; l'appelant peut corriger et rappeler.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date
from typing import Annotated, Any

from mcp.types import ToolAnnotations
from pydantic import Field

from value_machine.mcp.errors import envelope, to_tool_error

RESPONSE_FORMATS = ("concise", "detailed")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
# Remplacable en test ; lu a chaque appel (jamais capture a l'import).
today: Callable[[], date] = date.today

# Types annonces dans le schema d'entree : le client voit la forme attendue de chaque parametre.
Ticker = Annotated[str, Field(description="US-listed ticker, e.g. MSFT or BRK-B.")]
AsOf = Annotated[str | None, Field(
    description="Date YYYY-MM-DD, not after today: nothing filed after it is read. Default: today.")]
ResponseFormat = Annotated[str, Field(description='"concise" (default) or "detailed".')]
Page = Annotated[int, Field(description="Page number, from 1; the answer gives the number of pages.")]
Section = Annotated[str, Field(
    description='"1" (Business), "1A" (Risk Factors), "7" (MD&A) or "proxy" (DEF 14A).')]


def read_only(title: str, *, network: bool = True) -> dict[str, Any]:
    """Arguments de ``server.tool`` : titre lisible et annonce "lecture seule" au client."""
    return {"title": title, "annotations": ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=network)}


def invalid(message: str) -> Exception:
    """``ToolError`` ``INVALID_PARAMS`` portant ``message``."""
    return to_tool_error(envelope("INVALID_PARAMS", message))


def as_of_date(raw: str | None) -> date | None:
    """``None`` ou la date ISO ``YYYY-MM-DD`` (stricte, pas posterieure a aujourd'hui) ; sinon ``INVALID_PARAMS``."""
    if raw is None:
        return None
    text = raw.strip()
    if _ISO_DATE.fullmatch(text):
        try:
            d = date.fromisoformat(text)
        except ValueError:
            pass
        else:
            now = today()
            if d > now:
                raise invalid(f"as_of must not be after today ({now.isoformat()}), got {raw!r}.")
            return d
    raise invalid(f"as_of must be an ISO date YYYY-MM-DD, got {raw!r}.")


def page_number(page: int) -> int:
    if page < 1:
        raise invalid(f"page must be >= 1, got {page}.")
    return page


def response_format(fmt: str) -> str:
    if fmt not in RESPONSE_FORMATS:
        raise invalid(f"response_format must be one of {', '.join(RESPONSE_FORMATS)}, got {fmt!r}.")
    return fmt
