"""Extension Claude Desktop (.mcpb) : manifest coherent avec le paquet et le serveur."""
from __future__ import annotations

import asyncio
import json
import tomllib
from pathlib import Path

from value_machine import credentials
from value_machine.mcp import server

ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = ROOT / "mcpb" / "manifest.json"
manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
server_json = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))


def registered_tool_names() -> set[str]:
    return {t.name for t in asyncio.run(server.build_server().list_tools())}


def test_versions_agree():
    assert manifest["version"] == pyproject["project"]["version"] == server_json["version"]


def test_env_maps_every_credential_from_user_config():
    env = manifest["server"]["mcp_config"]["env"]
    assert set(env) == set(credentials.ENV_NAMES)
    for name, value in env.items():
        assert value == "${user_config.%s}" % name.lower()
        assert name.lower() in manifest["user_config"]


def test_only_keys_are_sensitive_and_only_sec_required():
    uc = manifest["user_config"]
    assert set(uc) == {n.lower() for n in credentials.ENV_NAMES}
    assert uc["sec_user_agent"]["required"] is True
    assert not uc["sec_user_agent"].get("sensitive", False)
    for k in ("fred_api_key", "alpaca_api_key", "alpaca_secret_key"):
        assert uc[k]["sensitive"] is True and not uc[k].get("required", False)
    assert all(v["type"] == "string" for v in uc.values())


def test_server_is_uv_and_runs_the_published_script():
    s = manifest["server"]
    assert s["type"] == "uv" and manifest["manifest_version"] == "0.4"
    assert s["mcp_config"]["command"] == "uv"
    assert s["mcp_config"]["args"][-1] == "margin-of-safety-mcp"
    assert "margin-of-safety-mcp" in pyproject["project"]["scripts"]
    assert (ROOT / s["entry_point"]).is_file()
    assert manifest["name"] == "margin-of-safety-mcp"


def test_tools_match_the_server():
    assert {t["name"] for t in manifest["tools"]} == registered_tool_names()


def test_manifest_is_ascii_without_bom():
    raw = MANIFEST_PATH.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf") and raw.isascii()
