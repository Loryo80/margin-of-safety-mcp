"""Export de l'instantane public : copie des fichiers suivis vers un dossier neuf, avec garde.

Copie `git ls-files` (moins EXPORT_EXCLUDE de public_guard.py) vers DEST, renomme le projet
en `margin-of-safety-mcp` dans pyproject.toml et uv.lock, retire de CLAUDE.md les lignes de
table qui pointent vers un chemin exclu, lance la garde publique sur DEST puis ecrit
DEST/EXPORTED_FROM (hash du commit source). Ne lance aucune commande git qui ecrit, aucune
commande git dans DEST, aucun push : DEST devient un depot neuf a la main.

Lancer depuis la racine : `uv run --no-sync python scripts/export_public.py DEST`
Codes de sortie (CLAUDE.md regle 6) : 0 exporte, 1 violation de la garde (DEST garde pour
inspection), 2 erreur git ou d'ecriture (export incomplet), 3 argument, DEST non vide ou dans
le depot source, arbre modifie ou fichier attendu absent.
"""
from __future__ import annotations

import importlib.util
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location("public_guard", Path(__file__).with_name("public_guard.py"))
public_guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(public_guard)
EXPORT_EXCLUDE: tuple[str, ...] = public_guard.EXPORT_EXCLUDE
find_violations = public_guard.find_violations

OLD_NAME = "value-machine"
PUBLIC_NAME = "margin-of-safety-mcp"
_PYPROJECT_NAME = re.compile(rf'^name = "{OLD_NAME}"(?=\r?$)', re.MULTILINE)
_LOCK_BLOCK = re.compile(rf'^(\[\[package\]\]\r?\n)name = "{OLD_NAME}"(?=\r?$)', re.MULTILINE)


def _ascii(text: str) -> str:
    return text.encode("ascii", "replace").decode("ascii")


def select_files(tracked: list[str]) -> list[str]:
    """Fichiers suivis moins ceux dont le chemin commence par un prefixe de EXPORT_EXCLUDE."""
    return [f for f in tracked if not f.startswith(EXPORT_EXCLUDE)]


def rewrite_pyproject(text: str) -> str:
    """Renomme le projet ; exactement une ligne `name = "value-machine"`, sinon ValueError."""
    new, count = _PYPROJECT_NAME.subn(f'name = "{PUBLIC_NAME}"', text)
    if count != 1:
        raise ValueError(f'pyproject.toml : {count} ligne(s) name = "{OLD_NAME}", 1 attendue')
    return new


def rewrite_lock(text: str) -> str:
    """Renomme le bloc du projet dans uv.lock ; exactement un bloc, et plus aucune mention apres."""
    new, count = _LOCK_BLOCK.subn(rf'\g<1>name = "{PUBLIC_NAME}"', text)
    if count != 1:
        raise ValueError(f'uv.lock : {count} bloc(s) name = "{OLD_NAME}", 1 attendu')
    if f'"{OLD_NAME}"' in new:
        raise ValueError(f'uv.lock : "{OLD_NAME}" cite hors du bloc du projet')
    return new


def _points_to_excluded(line: str) -> bool:
    if not line.lstrip().startswith("|"):
        return False
    cells = line.strip().strip("|").split("|")
    return any(cell.strip().lstrip("`").startswith(EXPORT_EXCLUDE) for cell in cells)


def strip_claude_md(text: str) -> str:
    """Retire les lignes de table dont une cellule de chemin commence par un prefixe exclu."""
    return "".join(line for line in text.splitlines(keepends=True) if not _points_to_excluded(line))


# Fichiers reecrits apres la copie ; tous doivent etre dans l'export.
REWRITES = {
    "pyproject.toml": rewrite_pyproject,
    "uv.lock": rewrite_lock,
    "CLAUDE.md": strip_claude_md,
}


def _git(root: Path, *args: str) -> str:
    """Commande git en lecture seule (--no-optional-locks : status n'ecrit pas l'index)."""
    return subprocess.run(["git", "--no-optional-locks", *args], cwd=root, capture_output=True,
                          text=True, encoding="utf-8", check=True).stdout


def main(argv: list[str], root: Path = REPO_ROOT) -> int:
    if len(argv) != 1:
        print("usage : export_public.py DEST")
        return 3
    dest = Path(argv[0])
    # Une copie dans le depot source y resterait non suivie et partirait au prochain `git add -A`.
    if dest.resolve().is_relative_to(root.resolve()):
        print(_ascii(f"refus : {dest} est dans le depot source ; choisir un dossier hors de {root}"))
        return 3
    if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
        print(_ascii(f"refus : {dest} existe et n'est pas un dossier vide"))
        return 3
    try:
        if _git(root, "status", "--porcelain", "--untracked-files=no").strip():
            print("refus : l'arbre git a des modifications non commitees")
            return 3
        tracked = [f for f in _git(root, "ls-files", "-z").split("\0") if f]
        head = _git(root, "rev-parse", "HEAD").strip()
    except (OSError, subprocess.CalledProcessError) as exc:
        print(_ascii(f"erreur git : {exc}"))
        return 2

    files = select_files(tracked)
    rewritten: dict[str, str] = {}
    for rel, rewrite in REWRITES.items():
        if rel not in files:
            print(f"refus : {rel} absent des fichiers suivis")
            return 3
        try:
            rewritten[rel] = rewrite((root / rel).read_bytes().decode("utf-8"))
        except ValueError as exc:
            print(_ascii(f"refus : {exc}"))
            return 3

    try:
        for rel in files:
            src = root / rel
            if not src.is_file():
                continue
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if rel in rewritten:
                target.write_bytes(rewritten[rel].encode("utf-8"))
            else:
                shutil.copyfile(src, target)
    except OSError as exc:
        print(_ascii(f"erreur d'ecriture : {exc} ; export incomplet dans {dest}"))
        return 2

    violations = find_violations(dest, files)
    if violations:
        for v in violations:
            print(_ascii(v))
        print(_ascii(f"{len(violations)} violation(s) ; export garde pour inspection : {dest}"))
        return 1

    try:
        (dest / "EXPORTED_FROM").write_bytes(f"{head}\n".encode("ascii"))
    except OSError as exc:
        print(_ascii(f"erreur d'ecriture : {exc} ; export incomplet dans {dest}"))
        return 2
    print(_ascii(f"{len(files)} fichier(s) exporte(s) vers {dest} depuis {head}"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
