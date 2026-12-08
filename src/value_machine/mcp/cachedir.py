"""Repertoire cache du serveur MCP.

``VALUE_MACHINE_CACHE`` defini -> inchange. Sinon, et seulement au demarrage du serveur
(``server.main``), le repertoire cache utilisateur du systeme. La CLI ``vm`` n'appelle jamais
ce module : elle garde son defaut ``data/cache``.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

CACHE_ENV = "VALUE_MACHINE_CACHE"
APP_NAME = "margin-of-safety-mcp"


def user_cache_dir() -> Path:
    """Repertoire cache utilisateur de l'application, selon le systeme (non cree)."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        root = Path(base) if base else Path.home() / "AppData" / "Local"
        return root / APP_NAME / "Cache"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / APP_NAME
    xdg = os.environ.get("XDG_CACHE_HOME")
    return (Path(xdg) if xdg else Path.home() / ".cache") / APP_NAME


def apply_default() -> Path:
    """Pose ``VALUE_MACHINE_CACHE`` s'il est absent (repertoire cree) ; rend le repertoire actif."""
    current = os.environ.get(CACHE_ENV)
    if current:
        return Path(current)
    path = user_cache_dir()
    path.mkdir(parents=True, exist_ok=True)
    os.environ[CACHE_ENV] = str(path)
    return path
