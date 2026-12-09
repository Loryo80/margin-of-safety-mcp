"""Extension .mcpb : liste blanche, renommage du projet, garde de version."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("build_mcpb", ROOT / "scripts" / "build_mcpb.py")
build_mcpb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_mcpb)
select_bundle = build_mcpb.select_bundle
stage = build_mcpb.stage

needs_git = pytest.mark.skipif(not (ROOT / ".git").exists(), reason="not a git repository (exported copy)")


def test_select_bundle_is_an_allowlist():
    tracked = ["src/value_machine/mcp/server.py", "src/value_machine/__pycache__/x.pyc", ".env",
               "docs/REGISTER.md", "reports/h2/a.json", "tests/test_x.py", "pyproject.toml",
               "uv.lock", "README.md", "LICENSE", "NOTICE", "reference/buffett_grid.md",
               "reference/other.md", "scripts/export_public.py", "mcpb/manifest.json",
               "src/value_machine_extra/a.py"]
    assert select_bundle(tracked) == ["LICENSE", "NOTICE", "README.md", "pyproject.toml",
                                      "reference/buffett_grid.md", "src/value_machine/mcp/server.py",
                                      "uv.lock"]


@needs_git
def test_stage_renames_project_and_places_manifest(tmp_path):
    written = stage(ROOT, tmp_path)
    assert (tmp_path / "manifest.json").is_file() and "manifest.json" in written
    assert 'name = "margin-of-safety-mcp"' in (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    assert '"value-machine"' not in (tmp_path / "uv.lock").read_text(encoding="utf-8")
    assert (tmp_path / "reference" / "buffett_grid.md").is_file()
    assert (tmp_path / "src" / "value_machine" / "mcp" / "server.py").is_file()
    assert not any(p.startswith(("docs/", "reports/", "tests/", "scripts/", ".env", "data/"))
                   for p in written)
    on_disk = {p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()}
    assert on_disk == set(written)


@needs_git
def test_stage_refuses_version_mismatch(tmp_path):
    bad = tmp_path / "manifest.json"
    manifest = json.loads((ROOT / "mcpb" / "manifest.json").read_text(encoding="utf-8"))
    manifest["version"] = "9.9.9"
    bad.write_text(json.dumps(manifest), encoding="utf-8")
    out = tmp_path / "stage"
    with pytest.raises(build_mcpb.BuildError, match="versions discordantes"):
        stage(ROOT, out, manifest_path=bad)
    assert not out.exists()


def test_stage_refuses_missing_required_file(tmp_path):
    tracked = ["pyproject.toml", "uv.lock", "README.md", "LICENSE", "NOTICE",
               "src/value_machine/__init__.py"]  # grille absente : la wheel ne se construirait pas
    with pytest.raises(build_mcpb.BuildError, match="buffett_grid"):
        stage(ROOT, tmp_path / "s", tracked=tracked)


def test_rename_leaves_an_exported_repo_alone():
    text = '[project]\nname = "margin-of-safety-mcp"\nversion = "0.1.0"\n'
    assert build_mcpb._rename("pyproject.toml", text) == text
    lock = '[[package]]\nname = "margin-of-safety-mcp"\nversion = "0.1.0"\n'
    assert build_mcpb._rename("uv.lock", lock) == lock


@needs_git
@pytest.mark.parametrize("content", ["{not json", '{"name": "x"}'])
def test_stage_refuses_malformed_manifest(tmp_path, content):
    """Manifest illisible ou sans version : refus (code 3), pas de trace d'exception."""
    bad = tmp_path / "manifest.json"
    bad.write_text(content, encoding="utf-8")
    with pytest.raises(build_mcpb.BuildError):
        stage(ROOT, tmp_path / "s", manifest_path=bad)


@needs_git
def test_stage_runs_the_public_guard(tmp_path, monkeypatch):
    """Le dossier de preparation passe la garde publique ; une violation refuse le paquet."""
    monkeypatch.setattr(build_mcpb.export_public, "find_violations",
                        lambda root, files: ["README.md:1: email"])
    with pytest.raises(build_mcpb.GuardViolation, match="README.md:1"):
        stage(ROOT, tmp_path / "s")


def test_pack_command_pins_the_mcpb_cli_version():
    """La CLI mcpb est epinglee (pas de `npx -y` sur la derniere version publiee)."""
    cmd = build_mcpb.pack_command("npx", Path("stage"), Path("out.mcpb"))
    assert build_mcpb.MCPB_CLI in cmd
    assert build_mcpb.MCPB_CLI.startswith("@anthropic-ai/mcpb@")
    assert build_mcpb.MCPB_CLI.rsplit("@", 1)[1][0].isdigit()
    assert cmd[cmd.index("pack"):] == ["pack", str(Path("stage")), str(Path("out.mcpb"))]
