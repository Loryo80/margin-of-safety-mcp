"""Documentation d'installation : README, server.json (registre MCP) et .mcp.json.example."""
import importlib.util
import json
import tomllib
from pathlib import Path

from value_machine import credentials

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
PYPROJECT = ROOT / "pyproject.toml"

_spec = importlib.util.spec_from_file_location("public_guard", ROOT / "scripts" / "public_guard.py")
public_guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(public_guard)
find_violations = public_guard.find_violations

UVX = "uvx --from git+https://github.com/Loryo80/margin-of-safety-mcp margin-of-safety-mcp"


def test_readme_install_commands_match_entry_point():
    text = README.read_text(encoding="utf-8")
    scripts = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]["scripts"]
    assert "margin-of-safety-mcp" in scripts and UVX in text
    assert "claude mcp add margin-of-safety" in text
    assert '"mcpServers"' in text and '"margin-of-safety"' in text


def test_server_json_declares_env_without_values():
    s = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    envs = {e["name"]: e for p in s["packages"] for e in p.get("environmentVariables", [])}
    assert set(envs) == set(credentials.ENV_NAMES)
    assert envs["SEC_USER_AGENT"]["isRequired"] is True
    assert all("value" not in e or not e["value"] for e in envs.values())
    assert all(envs[n].get("isSecret") is True for n in ("FRED_API_KEY", "ALPACA_API_KEY", "ALPACA_SECRET_KEY"))
    assert all(not envs[n].get("isRequired") for n in ("FRED_API_KEY", "ALPACA_API_KEY", "ALPACA_SECRET_KEY"))
    # Schema du registre : description <= 100 caracteres ; le README porte le nom du serveur.
    assert len(s["description"]) <= 100
    assert f"mcp-name: {s['name']}" in README.read_text(encoding="utf-8")


def test_server_json_package_matches_project():
    s = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    version = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]["version"]
    spec = importlib.util.spec_from_file_location("export_public", ROOT / "scripts" / "export_public.py")
    export_public = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(export_public)
    pkg = s["packages"][0]
    assert pkg["version"] == version == s["version"]
    assert pkg["identifier"] == export_public.PUBLIC_NAME


def test_mcp_json_example_has_no_secret():
    path = ROOT / ".mcp.json.example"
    assert path.is_file()  # find_violations saute un fichier absent
    assert find_violations(ROOT, [".mcp.json.example"]) == []
    servers = json.loads(path.read_text(encoding="utf-8"))["mcpServers"]
    env = servers["margin-of-safety"]["env"]
    assert set(env) == set(credentials.ENV_NAMES)
    # Variables d'environnement seulement ; une variable absente devient vide (":-"), pas le
    # texte "${...}" que Claude Code passerait tel quel (SEC_USER_AGENT vide -> refus documente).
    assert all(v == "${" + k + ":-}" for k, v in env.items())
