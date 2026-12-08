"""Conversion des rapports (dataclasses) en JSON strict pour les reponses d'outils.

Types connus seulement : tout autre objet leve ``TypeError`` (jamais de repr silencieux).
Donnee non finie (nan, inf) -> ``None`` : le JSON strict n'a pas de NaN.

``fit`` borne la taille d'une reponse : au-dela de ``MAX_RESPONSE_CHARS``, forme concise
marquee ``truncated: true`` ; si elle depasse encore, erreur ``INVALID_PARAMS`` qui nomme
le parametre a reduire (``hint``).
"""
from __future__ import annotations

import json
import math
from collections.abc import Callable
from dataclasses import fields, is_dataclass
from datetime import date
from enum import Enum
from typing import Any

from value_machine.mcp.errors import envelope, to_tool_error
from value_machine.quant import parser_xbrl as px

MAX_RESPONSE_CHARS = 150_000
DEFAULT_HINT = "ask for fewer years or the concise format."


def fit(payload: dict[str, Any], *, concise: Callable[[], dict[str, Any]] | None = None,
        limit: int = MAX_RESPONSE_CHARS, hint: str = DEFAULT_HINT) -> dict[str, Any]:
    """``payload`` s'il tient dans ``limit`` caracteres JSON ; sinon ``concise()`` marque
    ``truncated: true`` ; sinon ``ToolError`` ``INVALID_PARAMS`` (l'appelant peut demander
    moins) dont le message finit par ``hint``, le levier propre a l'outil."""
    if len(json.dumps(payload)) <= limit:
        return payload
    if concise is not None:
        short = {**concise(), "truncated": True}
        if len(json.dumps(short)) <= limit:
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
