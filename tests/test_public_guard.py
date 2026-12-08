"""Garde du depot public : chemins personnels, e-mails reels, noms de l'ancien projet."""
import importlib.util
import subprocess
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# Chaines assemblees pour que ce fichier, suivi par git, ne declenche pas la garde.
REAL_EMAIL = "bob" + "@" + "gmail.com"
OLD_NAME = "Fin" + "Viz"
OLD_NAMES_LOWER = "ai" + "-fund and ai" + "fund and archive" + "/phase1"
BS = "\\"
USERS = "Us" + "ers"
HOME = "ho" + "me"

_spec = importlib.util.spec_from_file_location("public_guard", ROOT / "scripts" / "public_guard.py")
public_guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(public_guard)
find_violations = public_guard.find_violations
EXPORT_EXCLUDE = public_guard.EXPORT_EXCLUDE


def _one(tmp_path, text: str) -> list[str]:
    (tmp_path / "a.md").write_text(text, encoding="utf-8")
    return find_violations(tmp_path, ["a.md"])


def test_guard_flags_windows_path(tmp_path):
    assert _one(tmp_path, f"see C:{BS}{USERS}{BS}bob{BS}x") == ["a.md:1: windows_user_path"]
    (tmp_path / "b.md").write_text(f"ok\nlecture seule de `C:{BS}{USERS}{BS}someone{BS}Desktop{BS}x`\n",
                                   encoding="utf-8")
    assert find_violations(tmp_path, ["b.md"]) == ["b.md:2: windows_user_path"]


@pytest.mark.parametrize("path", [
    f'"C:{BS}{BS}{USERS}{BS}{BS}bob{BS}{BS}x"',      # JSON echappe (config Claude Desktop)
    f"C:/{USERS}/bob/x",                              # barres obliques
    f"c:{BS}{USERS.lower()}{BS}bob",                  # minuscules
    f"/c/{USERS}/bob/x",                              # Git Bash
    f"cd /C/{USERS.lower()}/bob",                     # Git Bash, casse melangee
])
def test_guard_flags_windows_path_forms(tmp_path, path):
    assert _one(tmp_path, path + "\n") == ["a.md:1: windows_user_path"]


@pytest.mark.parametrize("path", [f"/{USERS}/bob/Documents", f"ls /{HOME}/bob/x"])
def test_guard_flags_unix_home_path(tmp_path, path):
    assert _one(tmp_path, path + "\n") == ["a.md:1: unix_home_path"]


@pytest.mark.parametrize("path", [
    f"C:{BS}{BS}{USERS}{BS}{BS}<nom>{BS}{BS}x",
    f"C:{BS}{USERS}{BS}<you>{BS}x",
    f"C:{BS}{USERS}{BS}%USERNAME%{BS}x",
    f"C:{BS}{USERS}{BS}$env:USERNAME{BS}x",
    f"/{HOME}/<user>/x",
    f"/{USERS}/$USER/x",
    "https://example.org/" + HOME + "/bob",           # segment d'URL, pas un chemin local
])
def test_guard_lets_placeholders_pass(tmp_path, path):
    assert _one(tmp_path, path + "\n") == []


def test_guard_flags_email_but_not_examples(tmp_path):
    (tmp_path / "a.md").write_text(f"contact {REAL_EMAIL}\n", encoding="utf-8")
    (tmp_path / "b.md").write_text("UA: Name jane@example.com\n", encoding="utf-8")
    assert find_violations(tmp_path, ["a.md", "b.md"]) == ["a.md:1: email"]


def test_guard_flags_old_project_names(tmp_path):
    (tmp_path / "a.md").write_text(f"from {OLD_NAME} import x\n", encoding="utf-8")
    (tmp_path / "b.md").write_text("Finviz is a website\n", encoding="utf-8")
    (tmp_path / "c.md").write_text(f"see {OLD_NAMES_LOWER}\n", encoding="utf-8")
    assert find_violations(tmp_path, ["a.md", "b.md", "c.md"]) == [
        "a.md:1: old_project_name",
        "c.md:1: old_project_name",
    ]


@pytest.mark.parametrize("text", [
    "AI" + "-Fund project", "Ai" + "Fund", "AI" + "FUND", "ai" + "_fund", "AI" + " Fund",
    "Archive" + "/Phase1", "archive" + BS + "phase1",
])
def test_guard_old_names_any_case(tmp_path, text):
    assert _one(tmp_path, text + "\n") == ["a.md:1: old_project_name"]


def test_guard_old_name_needs_word_start(tmp_path):
    assert _one(tmp_path, "a Thai fund\n") == []


def test_guard_skips_binary_and_gz(tmp_path):
    (tmp_path / "a.gz").write_bytes((f"{REAL_EMAIL} C:{BS}{USERS}{BS}bob").encode())
    (tmp_path / "b.bin").write_bytes(b"\x00\x01" + REAL_EMAIL.encode())
    assert find_violations(tmp_path, ["a.gz", "b.bin"]) == []


def test_guard_allowed_exceptions(tmp_path, monkeypatch):
    (tmp_path / "a.md").write_text(REAL_EMAIL + "\n", encoding="utf-8")
    monkeypatch.setattr(public_guard, "ALLOWED", {"a.md": {"email"}})
    assert find_violations(tmp_path, ["a.md"]) == []


@pytest.mark.skipif(not (ROOT / ".git").exists(), reason="not a git repository (exported copy)")
def test_tracked_tree_is_clean():
    files = subprocess.run(["git", "ls-files"], capture_output=True, text=True, check=True,
                           cwd=ROOT).stdout.splitlines()
    files = [f for f in files if not f.startswith(EXPORT_EXCLUDE)]
    assert find_violations(ROOT, files) == []


def test_license_and_metadata():
    assert (ROOT / "LICENSE").read_text(encoding="utf-8").startswith("MIT License")
    meta = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert meta["license"] == "MIT" and "margin-of-safety-mcp" in meta["urls"]["Repository"]


def test_private_material_is_excluded():
    for path in ("reports/h3/result.json", "reports/h4/result.json", "reports/preh3/holdout.json",
                 "reports/amend6/pe_check.json",
                 "docs/research/2026-12-08-annexe-optimisation-ia.md",
                 "docs/research/2026-12-08-revue-et-optimisation.md",
                 "docs/research/2026-12-08-buffett-methode-donnees.md",
                 "docs/research/2026-12-08-annexe-lettres-et-13f.md"):
        assert path.startswith(EXPORT_EXCLUDE), path
    assert not "reference/buffett_grid.md".startswith(EXPORT_EXCLUDE)
