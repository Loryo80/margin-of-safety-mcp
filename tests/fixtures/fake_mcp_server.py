"""Faux serveur MCP stdio pour tests/test_desk_servers.py (aucune donnee reelle)."""
from __future__ import annotations

import sys
import time

from mcp.server import MCPServer

server = MCPServer("fake")


@server.tool()
def fake_version() -> dict:
    return {"version": "9.9.9"}


if __name__ == "__main__":
    if len(sys.argv) > 1:          # argument : secondes d'attente avant de repondre (test du delai de demarrage)
        time.sleep(float(sys.argv[1]))
    server.run("stdio")
