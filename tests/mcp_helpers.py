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


async def full_spec(tool: str) -> str:
    """Specification complete d'un outil (0.1.27, REGISTER S36) : le texte du guide d'abord (c'est la
    description 0.1.26, mot pour mot, donc ``index`` y garde l'ordre d'origine), puis la description
    courte ; blancs normalises. Un outil sans sujet de guide : sa description seule."""
    from value_machine.mcp import guide
    async with Client(build_server()) as c:
        desc = guide.normalize(next(t.description for t in (await c.list_tools()).tools if t.name == tool))
    return f"{guide.chain_text(tool)} {desc}" if tool in guide.CHAINS else desc
