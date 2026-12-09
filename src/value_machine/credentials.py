"""Point unique de lecture des identifiants.

Une surcouche par contexte (contextvar, donc propre a chaque tache asyncio) l'emporte sur
``os.environ``, lu a chaque appel. Aucune fonction n'expose une valeur hors de ``lookup`` et
``secret_values`` (ce dernier sert au masquage).
"""
from __future__ import annotations

import os
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar

ENV_NAMES: tuple[str, ...] = ("SEC_USER_AGENT", "FRED_API_KEY", "ALPACA_API_KEY", "ALPACA_SECRET_KEY")

_overlay: ContextVar[Mapping[str, str] | None] = ContextVar("vm_credentials_overlay", default=None)


_PLACEHOLDER = re.compile(r"\$\{[^}]*\}")


def clean(raw: str | None) -> str:
    """Valeur sans espaces ; vide si absente ou si placeholder ``${...}`` non remplace par l'hote
    (extension Claude Desktop .mcpb : champ facultatif laisse vide). Seule la forme COMPLETE
    (toute la valeur) est un placeholder : ``${abc`` ou ``${x}suffix`` restent des valeurs."""
    value = (raw or "").strip()
    return "" if _PLACEHOLDER.fullmatch(value) else value


def lookup(name: str) -> str | None:
    """Valeur de ``name`` (surcouche puis environnement), sans espaces ; vide ou ``${...}`` -> None."""
    if name not in ENV_NAMES:
        raise KeyError(name)
    overlay = _overlay.get()
    raw = overlay[name] if overlay is not None and name in overlay else os.environ.get(name)
    return clean(raw) or None


@contextmanager
def use(values: Mapping[str, str]) -> Iterator[None]:
    """Pose une surcouche pour le contexte courant ; la retire a la sortie."""
    token = _overlay.set(dict(values))
    try:
        yield
    finally:
        _overlay.reset(token)


def configured() -> dict[str, bool]:
    """Quels identifiants sont presents ; jamais une valeur."""
    return {name: lookup(name) is not None for name in ENV_NAMES}


def secret_values() -> list[str]:
    """Valeurs non vides connues (surcouche et environnement), pour le masquage."""
    found: list[str] = []
    overlay = _overlay.get() or {}
    for name in ENV_NAMES:
        for raw in (overlay.get(name), os.environ.get(name)):
            value = clean(raw)
            if value and value not in found:
                found.append(value)
    return found
