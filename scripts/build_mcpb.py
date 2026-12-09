"""Construit l'extension Claude Desktop `margin-of-safety-mcp-<version>.mcpb` (type uv).

Assemble un dossier de preparation par LISTE BLANCHE de fichiers suivis par git (le code du
paquet, pyproject.toml, uv.lock, README, LICENSE, NOTICE, la grille gelee pour la wheel), place
`mcpb/manifest.json` a la racine, renomme le projet en `margin-of-safety-mcp` comme l'export
public (pyproject.toml et uv.lock ensemble, sinon `uv run --frozen` echoue), verifie que la
version du manifest est celle de pyproject.toml et server.json, puis appelle la CLI officielle :
`npx -y @anthropic-ai/mcpb@2.1.2 pack` (CLI epinglee, `MCPB_CLI`). Aucune commande git qui ecrit, aucun push, aucune Release.

Lancer depuis la racine : `uv run --no-sync python scripts/build_mcpb.py [--out DIR]`
(defaut `dist/`, ignore par git). Le dossier prepare passe la garde publique (public_guard.py).
Codes de sortie (CLAUDE.md regle 6) : 0 paquet ecrit, 1 violation de la garde publique,
2 erreur git, npx/mcpb ou ecriture, 3 arbre modifie, fichier attendu absent ou version discordante.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location("export_public", Path(__file__).with_name("export_public.py"))
export_public = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(export_public)

PUBLIC_NAME = export_public.PUBLIC_NAME
MANIFEST = Path("mcpb") / "manifest.json"
BUNDLE_FILES: tuple[str, ...] = (
    "pyproject.toml", "uv.lock", "README.md", "LICENSE", "NOTICE", "reference/buffett_grid.md",
)
BUNDLE_PREFIXES: tuple[str, ...] = ("src/value_machine/",)
# CLI officielle epinglee (version exacte, trouvee par `npm view @anthropic-ai/mcpb version`) :
# un build reproductible ne suit pas la derniere version publiee.
MCPB_CLI = "@anthropic-ai/mcpb@2.1.2"


def pack_command(npx: str, staging: Path, target: Path) -> list[str]:
    """Commande npx de `mcpb pack`, avec la CLI epinglee."""
    return [npx, "-y", MCPB_CLI, "pack", str(staging), str(target)]


class BuildError(Exception):
    """Refus de construire (code 3)."""


class GuardViolation(Exception):
    """La garde publique refuse le contenu du paquet (code 1)."""


def _ascii(text: str) -> str:
    return text.encode("ascii", "replace").decode("ascii")


def select_bundle(tracked: list[str]) -> list[str]:
    """Fichiers suivis gardes : exactement BUNDLE_FILES et ceux sous BUNDLE_PREFIXES (sans cache)."""
    keep = [
        f for f in tracked
        if (f in BUNDLE_FILES or f.startswith(BUNDLE_PREFIXES))
        and "__pycache__/" not in f and not f.endswith(".pyc")
    ]
    return sorted(keep)


def _git(root: Path, *args: str) -> str:
    """Commande git en lecture seule."""
    return subprocess.run(["git", "--no-optional-locks", *args], cwd=root, capture_output=True,
                          text=True, encoding="utf-8", check=True).stdout


def _rename(rel: str, text: str) -> str:
    """Renomme le projet comme l'export public ; un depot deja exporte est laisse tel quel."""
    if rel == "pyproject.toml":
        if f'name = "{PUBLIC_NAME}"' in text:
            return text
        return export_public.rewrite_pyproject(text)
    if rel == "uv.lock":
        if f'name = "{export_public.OLD_NAME}"' not in text:
            return text
        return export_public.rewrite_lock(text)
    return text


def stage(root: Path, dest: Path, manifest_path: Path | None = None,
          tracked: list[str] | None = None) -> list[str]:
    """Copie la liste blanche et le manifest dans ``dest`` ; rend les chemins ecrits (tries).

    Leve BuildError si un fichier attendu manque, est illisible ou si les versions different ;
    GuardViolation si la garde publique refuse le contenu prepare.
    """
    manifest_path = manifest_path or (root / MANIFEST)
    if tracked is None:
        tracked = [f for f in _git(root, "ls-files", "-z").split("\0") if f]
    files = select_bundle(tracked)
    missing = [f for f in BUNDLE_FILES if f not in files or not (root / f).is_file()]
    if missing:
        raise BuildError(f"fichier(s) attendu(s) absent(s) : {', '.join(missing)}")
    if not manifest_path.is_file():
        raise BuildError(f"manifest absent : {manifest_path}")

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        version = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
        server_version = json.loads((root / "server.json").read_text(encoding="utf-8"))["version"]
    except (ValueError, KeyError, TypeError) as exc:  # JSONDecodeError et TOMLDecodeError sont des ValueError
        raise BuildError(f"manifest, pyproject.toml ou server.json illisible : {exc!r}") from exc
    if not isinstance(manifest, dict):
        raise BuildError("manifest : objet JSON attendu")
    if not manifest.get("version") == version == server_version:
        raise BuildError(f"versions discordantes : manifest {manifest.get('version')}, "
                         f"pyproject {version}, server.json {server_version}")

    written: list[str] = []
    for rel in files:
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if rel in ("pyproject.toml", "uv.lock"):
            try:
                text = _rename(rel, (root / rel).read_bytes().decode("utf-8"))
            except ValueError as exc:
                raise BuildError(str(exc)) from exc
            target.write_bytes(text.encode("utf-8"))
        else:
            shutil.copyfile(root / rel, target)
        written.append(rel)
    shutil.copyfile(manifest_path, dest / "manifest.json")
    written.append("manifest.json")
    violations = export_public.find_violations(dest, written)
    if violations:
        raise GuardViolation("; ".join(violations))
    return sorted(written)


def main(argv: list[str], root: Path = REPO_ROOT) -> int:
    ap = argparse.ArgumentParser(prog="build_mcpb.py", description="Construit l'extension .mcpb")
    ap.add_argument("--out", default=str(root / "dist"), help="dossier de sortie (defaut dist/)")
    args = ap.parse_args(argv)
    try:
        if _git(root, "status", "--porcelain", "--untracked-files=no").strip():
            print("refus : l'arbre git a des modifications non commitees")
            return 3
    except (OSError, subprocess.CalledProcessError) as exc:
        print(_ascii(f"erreur git : {exc}"))
        return 2

    out = Path(args.out)
    with tempfile.TemporaryDirectory(prefix="mcpb-stage-") as tmp:
        staging = Path(tmp) / PUBLIC_NAME
        try:
            written = stage(root, staging)
        except BuildError as exc:
            print(_ascii(f"refus : {exc}"))
            return 3
        except GuardViolation as exc:
            print(_ascii(f"garde publique : {exc}"))
            return 1
        except OSError as exc:
            print(_ascii(f"erreur d'ecriture : {exc}"))
            return 2
        version = json.loads((staging / "manifest.json").read_text(encoding="utf-8"))["version"]
        try:
            out.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            print(_ascii(f"erreur d'ecriture : {exc}"))
            return 2
        target = out / f"{PUBLIC_NAME}-{version}.mcpb"
        npx = shutil.which("npx")
        if npx is None:
            print("erreur : npx introuvable (Node.js requis pour la CLI @anthropic-ai/mcpb)")
            return 2
        proc = subprocess.run(pack_command(npx, staging, target),
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        if proc.returncode != 0 or not target.is_file():
            print(_ascii(proc.stdout[-2000:] + proc.stderr[-2000:]))
            print("erreur : mcpb pack a echoue")
            return 2
    print(_ascii(f"{len(written)} fichier(s) -> {target}"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
