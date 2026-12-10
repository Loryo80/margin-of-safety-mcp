"""Conversion des rapports (dataclasses) en JSON strict pour les reponses d'outils.

Types connus seulement : tout autre objet leve ``TypeError`` (jamais de repr silencieux).
Donnee non finie (nan, inf) -> ``None`` : le JSON strict n'a pas de NaN.

``fit`` borne la taille d'une reponse : au-dela de ``MAX_RESPONSE_CHARS``, forme concise
marquee ``truncated: true`` ; si elle depasse encore, erreur ``INVALID_PARAMS`` qui nomme
le parametre a reduire (``hint``).

``compact_json`` rend le texte de la reponse sans espaces de mise en forme : le SDK indente par
defaut, ce qui ajoutait environ 40 % de caracteres sans information (0.1.14).
"""
from __future__ import annotations

import functools
import json
import math
from collections.abc import Awaitable, Callable
from dataclasses import fields, is_dataclass
from datetime import date
from enum import Enum
from typing import Any, ParamSpec

from mcp import types

from value_machine.mcp.errors import envelope, to_tool_error
from value_machine.quant import parser_xbrl as px

MAX_RESPONSE_CHARS = 150_000
P = ParamSpec("P")
DEFAULT_HINT = "ask for fewer years or the concise format."


def json_text(payload: Any) -> str:
    """Texte exact d'une reponse : JSON sans espaces ni retours a la ligne."""
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def compact_json(fn: Callable[P, Awaitable[dict[str, Any]]]) -> Callable[P, Awaitable[dict[str, Any]]]:
    """Decorateur d'outil, sous ``tool_errors`` : meme contenu en sortie structuree et en texte
    compact. L'annotation ``dict`` de l'outil est conservee : le SDK en tire le schema de sortie."""
    @functools.wraps(fn)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> Any:
        payload = to_jsonable(await fn(*args, **kwargs))
        return types.CallToolResult(content=[types.TextContent(type="text", text=json_text(payload))],
                                    structured_content=payload)
    return wrapper


def fit(payload: dict[str, Any], *, concise: Callable[[], dict[str, Any]] | None = None,
        limit: int = MAX_RESPONSE_CHARS, hint: str = DEFAULT_HINT) -> dict[str, Any]:
    """``payload`` s'il tient dans ``limit`` caracteres JSON ; sinon ``concise()`` marque
    ``truncated: true`` ; sinon ``ToolError`` ``INVALID_PARAMS`` (l'appelant peut demander
    moins) dont le message finit par ``hint``, le levier propre a l'outil."""
    if len(json_text(payload)) <= limit:
        return payload
    if concise is not None:
        short = {**concise(), "truncated": True}
        if len(json_text(short)) <= limit:
            return short
    raise to_tool_error(envelope(
        "INVALID_PARAMS",
        f"Response exceeds {limit} characters even in its concise form; {hint}",
    ))


def to_jsonable(obj: Any) -> Any:
    if obj is None or isinstance(obj, (bool, int, str)):
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, Enum):
        return to_jsonable(obj.value)
    if isinstance(obj, date):
        return obj.isoformat()
    if isinstance(obj, px.Fact):
        return {"value": to_jsonable(obj.value), "filed": to_jsonable(obj.filed),
                "form": obj.form, "accession": obj.accession}
    if is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: to_jsonable(getattr(obj, f.name)) for f in fields(obj)}
    if isinstance(obj, (list, tuple)):
        return [to_jsonable(x) for x in obj]
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    raise TypeError(f"type non convertible en JSON : {type(obj).__name__}")
