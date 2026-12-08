"""Tests lents d'integration du serveur MCP : vrai sous-processus stdio, installation uvx locale.

Les sous-processus recoivent un env sans cle, un cache jetable et cwd=tmp_path.

Garantie "aucun `.env` lu" : seul `test_uvx_local_install` la donne (roue construite dans le
cache d'outils de uv : aucun pyproject.toml parmi les parents du module). `_find_dotenv`
(providers/fred/provider.py) remonte depuis le fichier du module, pas depuis le cwd : sous
`uv run --project ROOT` le paquet est editable depuis ROOT/src et le `.env` du depot est
eligible ; cwd=tmp_path n'y change rien. `test_stdio_launch` n'en depend pas : `vm_version`
lit les identifiants par `credentials.configured()` (environnement seul) et ne passe jamais
par le chargeur FRED, paresseux (appele seulement par `api_key()`) ; `list_tools` non plus.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from test_mcp_contract import EXPECTED_TOOLS

pytestmark = pytest.mark.slow

ROOT = Path(__file__).resolve().parent.parent
KEY_NAMES = ("SEC_USER_AGENT", "FRED_API_KEY", "ALPACA_API_KEY", "ALPACA_SECRET_KEY")
TIMEOUT_S = 300  # le premier uvx construit la roue


def _clean_env(tmp_path: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in KEY_NAMES}
    env["VALUE_MACHINE_CACHE"] = str(tmp_path / "cache")
    return env


async def _check_server(params: StdioServerParameters) -> None:
    async with Client(params, read_timeout_seconds=TIMEOUT_S) as c:
        names = {t.name for t in (await c.list_tools()).tools}
        assert names == EXPECTED_TOOLS
        r = await c.call_tool("vm_version", {})
        assert not r.is_error
        data = r.structured_content
        assert data["version"]
        assert not any(data["sources"].values())  # aucune cle configuree


async def test_stdio_launch(tmp_path):
    params = StdioServerParameters(
        command="uv",
        args=["run", "--no-sync", "--project", str(ROOT), "margin-of-safety-mcp"],
        env=_clean_env(tmp_path),
        cwd=tmp_path,
    )
    await _check_server(params)


def test_no_print_in_mcp_package():
    files = list((ROOT / "src" / "value_machine" / "mcp").rglob("*.py"))
    assert files
    offenders = [str(f.relative_to(ROOT)) for f in files
                 if re.search(r"\bprint\(", f.read_text(encoding="utf-8"))]
    assert not offenders, offenders


async def test_uvx_local_install(tmp_path):
    params = StdioServerParameters(
        command="uvx",
        args=["--from", str(ROOT), "margin-of-safety-mcp"],
        env=_clean_env(tmp_path),
        cwd=tmp_path,
    )
    await _check_server(params)
