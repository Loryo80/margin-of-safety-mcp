"""Export de l'instantane public : selection, renommage, nettoyage de CLAUDE.md, garde."""
import importlib.util
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location("export_public", ROOT / "scripts" / "export_public.py")
export_public = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(export_public)
select_files = export_public.select_files
rewrite_pyproject = export_public.rewrite_pyproject
rewrite_lock = export_public.rewrite_lock
strip_claude_md = export_public.strip_claude_md
main = export_public.main

# Assemblee pour que ce fichier, suivi par git, ne declenche pas la garde publique.
REAL_EMAIL = "bob" + "@" + "gmail.com"

LOCK = (
    'version = 1\n\n[[package]]\nname = "duckdb"\nversion = "1.0"\n\n'
    '[[package]]\nname = "value-machine"\nversion = "0.1.0"\nsource = { editable = "." }\n'
    'dependencies = [\n    { name = "duckdb" },\n]\n'
)

CLAUDE_MD = (
    "# Titre\n\n| Besoin | Aller a |\n|---|---|\n"
    "| Etat | `docs/NEXT_SESSION.md` |\n"
    "| Plans | `docs/superpowers/plans/` |\n"
    "| Registre | `docs/REGISTER.md` (index) |\n"
    "| Historique | `docs/_archive/` |\n"
    "| Rapports | `reports/` (voir `reports/CONTEXT.md`) |\n"
    "\nTexte libre qui cite docs/_archive/ reste.\n"
)


def test_select_files_excludes_archive():
    assert select_files(["a.py", "docs/_archive/x.md", "docs/superpowers/plans/p.md",
                         "docs/NEXT_SESSION.md"]) == ["a.py"]


def test_select_files_excludes_private_reports_keeps_others():
    files = ["reports/h3/r.md", "reports/amend6/x.json", "reports/CONTEXT.md",
             ".superpowers/sdd/t.md", "reference/buffett_grid.md"]
    assert select_files(files) == ["reports/CONTEXT.md", "reference/buffett_grid.md"]


def test_rewrite_pyproject():
    assert 'name = "margin-of-safety-mcp"' in rewrite_pyproject('[project]\nname = "value-machine"\n')
    with pytest.raises(ValueError):
        rewrite_pyproject('[project]\nname = "other"\n')


def test_rewrite_pyproject_refuses_two_occurrences():
    with pytest.raises(ValueError):
        rewrite_pyproject('name = "value-machine"\nname = "value-machine"\n')


def test_rewrite_pyproject_keeps_crlf():
    out = rewrite_pyproject('[project]\r\nname = "value-machine"\r\nversion = "0.1.0"\r\n')
    assert out == '[project]\r\nname = "margin-of-safety-mcp"\r\nversion = "0.1.0"\r\n'


def test_rewrite_lock():
    out = rewrite_lock(LOCK)
    assert 'name = "margin-of-safety-mcp"\nversion = "0.1.0"' in out
    assert '"value-machine"' not in out
    assert '{ name = "duckdb" }' in out
    with pytest.raises(ValueError):
        rewrite_lock(LOCK.replace("value-machine", "other"))
    with pytest.raises(ValueError):
        rewrite_lock(LOCK + '\n[[package]]\nname = "value-machine"\n')


def test_strip_claude_md():
    out = strip_claude_md(CLAUDE_MD)
    assert "NEXT_SESSION" not in out
    assert "superpowers" not in out
    assert "| Historique |" not in out
    assert "| Registre | `docs/REGISTER.md` (index) |" in out
    assert "| Rapports | `reports/` (voir `reports/CONTEXT.md`) |" in out
    assert "|---|---|" in out and "| Besoin | Aller a |" in out
    assert "Texte libre qui cite docs/_archive/ reste." in out


def test_strip_claude_md_keeps_crlf():
    out = strip_claude_md(CLAUDE_MD.replace("\n", "\r\n"))
    assert "\r\n| Registre |" in out and "NEXT_SESSION" not in out


def test_refuses_non_empty_dest(tmp_path):
    (tmp_path / "x").write_text("x")
    assert main([str(tmp_path)]) == 3


def test_refuses_missing_argument():
    assert main([]) == 3


def _git(repo: Path, *args: str) -> None:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "tests@value-machine.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "tests@value-machine.invalid"}
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, env=env)


def _mini_repo(tmp_path: Path, extra: dict[str, str] | None = None) -> Path:
    repo = tmp_path / "repo"
    files = {
        "pyproject.toml": '[project]\nname = "value-machine"\nversion = "0.1.0"\n',
        "uv.lock": LOCK,
        "CLAUDE.md": CLAUDE_MD,
        "LICENSE": "MIT\n",
        "docs/_archive/old.md": "ancien\n",
        "docs/NEXT_SESSION.md": "etat\n",
        "reports/h3/r.md": "prive\n",
        **(extra or {}),
    }
    for rel, text in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode("utf-8"))
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    (repo / "untracked.txt").write_text("hors git\n")
    (repo / ".env").write_text("FRED_API_KEY=x\n")
    return repo


def _head(repo: Path) -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True,
                          capture_output=True, text=True).stdout.strip()


def test_export_mini_repo(tmp_path):
    repo = _mini_repo(tmp_path)
    dest = tmp_path / "out"
    assert main([str(dest)], root=repo) == 0
    exported = sorted(str(p.relative_to(dest).as_posix()) for p in dest.rglob("*") if p.is_file())
    assert exported == ["CLAUDE.md", "EXPORTED_FROM", "LICENSE", "pyproject.toml", "uv.lock"]
    assert 'name = "margin-of-safety-mcp"' in (dest / "pyproject.toml").read_text(encoding="utf-8")
    assert '"value-machine"' not in (dest / "uv.lock").read_text(encoding="utf-8")
    assert "NEXT_SESSION" not in (dest / "CLAUDE.md").read_text(encoding="utf-8")
    assert (dest / "EXPORTED_FROM").read_text(encoding="utf-8") == _head(repo) + "\n"
    assert not (dest / ".git").exists()


def test_export_refuses_dirty_tree(tmp_path):
    repo = _mini_repo(tmp_path)
    (repo / "LICENSE").write_text("modifie\n")
    dest = tmp_path / "out"
    assert main([str(dest)], root=repo) == 3
    assert not dest.exists() or not any(dest.iterdir())


def test_export_violation_returns_1_and_keeps_dest(tmp_path, capsys):
    repo = _mini_repo(tmp_path, {"docs/contact.md": f"ecrire a {REAL_EMAIL}\n"})
    dest = tmp_path / "out"
    assert main([str(dest)], root=repo) == 1
    assert (dest / "docs" / "contact.md").exists()
    assert not (dest / "EXPORTED_FROM").exists()
    assert "docs/contact.md:1: email" in capsys.readouterr().out


@pytest.mark.parametrize("inside", ["out", "docs/out", "."])
def test_export_refuses_dest_inside_source_repo(tmp_path, inside):
    repo = _mini_repo(tmp_path)
    dest = repo / inside
    assert main([str(dest)], root=repo) == 3
    assert not (repo / "out").exists() and not (repo / "docs" / "out").exists()


def test_export_copy_error_returns_2(tmp_path, monkeypatch, capsys):
    repo = _mini_repo(tmp_path)

    def boom(src, dst):
        raise OSError("disque plein")
    monkeypatch.setattr(export_public.shutil, "copyfile", boom)
    assert main([str(tmp_path / "out")], root=repo) == 2
    assert "incomplet" in capsys.readouterr().out
    assert not (tmp_path / "out" / "EXPORTED_FROM").exists()


def test_export_marker_write_error_returns_2(tmp_path, monkeypatch, capsys):
    repo = _mini_repo(tmp_path)
    real_write = Path.write_bytes

    def write_bytes(self, data):
        if self.name == "EXPORTED_FROM":
            raise OSError("lecture seule")
        return real_write(self, data)
    monkeypatch.setattr(Path, "write_bytes", write_bytes)
    assert main([str(tmp_path / "out")], root=repo) == 2
    assert "incomplet" in capsys.readouterr().out


def test_export_missing_pyproject_returns_3(tmp_path):
    repo = _mini_repo(tmp_path)
    _git(repo, "rm", "-q", "pyproject.toml")
    _git(repo, "commit", "-q", "-m", "rm")
    assert main([str(tmp_path / "out")], root=repo) == 3


_IS_SOURCE_REPO = 'name = "value-machine"' in (ROOT / "pyproject.toml").read_text(encoding="utf-8")


@pytest.mark.slow
@pytest.mark.skipif(not _IS_SOURCE_REPO, reason="depot deja exporte : le projet porte deja le nom public")
def test_export_real_repo(tmp_path):
    dest = tmp_path / "out"
    assert main([str(dest)]) == 0
    assert (dest / "LICENSE").exists() and not (dest / "docs" / "_archive").exists()
    assert not (dest / "docs" / "superpowers").exists()
    assert (dest / "reference" / "buffett_grid.md").exists()
    for private in (".env", "data", ".venv", ".superpowers", "reports/h3", "reports/amend6"):
        assert not (dest / private).exists(), private
    # le verrou reste coherent avec le nom public, et le paquet exporte s'installe et demarre
    lock = subprocess.run(["uv", "lock", "--check"], cwd=dest, capture_output=True, text=True,
                          check=False)
    assert lock.returncode == 0, lock.stderr
    env = {k: v for k, v in os.environ.items() if k not in
           ("SEC_USER_AGENT", "FRED_API_KEY", "ALPACA_API_KEY", "ALPACA_SECRET_KEY")}
    r = subprocess.run(["uvx", "--from", str(dest), "margin-of-safety-mcp", "--version"],
                       cwd=tmp_path, env=env, capture_output=True, text=True, timeout=600,
                       check=False)
    assert r.returncode == 0, r.stderr
    assert "margin-of-safety-mcp" in r.stdout
