"""Aides communes aux tests du serveur MCP (client en memoire, lecture de l'enveloppe d'erreur).

Importable depuis les tests par ``from mcp_helpers import call, err_payload`` : ``tests`` est
dans ``pythonpath`` (pyproject.toml).
"""
from __future__ import annotations

import json
from typing import Any

from mcp import Client

from value_machine.mcp.server import build_server


async def call(name: str, args: dict[str, Any] | None = None) -> Any:
    """Appelle l'outil ``name`` sur un serveur neuf, par un client en memoire."""
    async with Client(build_server()) as c:
        return await c.call_tool(name, args or {})


def err_payload(result: Any) -> dict[str, Any]:
    """Enveloppe JSON d'une erreur d'outil (le SDK prefixe "Error executing tool <nom>: ")."""
    text = result.content[0].text
    return json.loads(text[text.index("{"):])
