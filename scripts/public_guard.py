"""Garde du depot public : signale chemins personnels, e-mails reels et noms de l'ancien projet.

Lit les fichiers suivis par git (hors EXPORT_EXCLUDE) et rend une ligne par violation,
"<fichier>:<ligne>: <motif>". Utilise par tests/test_public_guard.py et par
scripts/export_public.py avant toute copie vers le depot public.

Lancer depuis la racine : `uv run --no-sync python scripts/public_guard.py`
Code de sortie : 0 aucune violation, 1 violation trouvee (CLAUDE.md regle 6).
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

# Non publies : historique, plans et specs internes, etat de session.
EXPORT_EXCLUDE: tuple[str, ...] = (
    "docs/_archive/",
    "docs/superpowers/",
    "docs/prompts/",
    "docs/NEXT_SESSION.md",
    ".superpowers/",
    # Rapports de recherche gardes prives (decision de l'utilisateur) : chiffres tires des prix.
    "reports/h3/",
    "reports/h4/",
    "reports/preh3/",
    "reports/amend6/",
    # Notes de recherche sur les couts (prix des modeles, budget par dossier, facturation) :
    # privees (decision de l'utilisateur) ; les notes purement techniques restent publiques.
    "docs/research/2026-12-08-annexe-optimisation-ia.md",
    "docs/research/2026-12-08-revue-et-optimisation.md",
    # Citations longues et nombreuses des lettres de Berkshire Hathaway ("reproduction or
    # distribution ... prohibited" sans permission ecrite) : privees (decision du 2026-12-08).
    # La grille reference/buffett_grid.md (citations courtes et sourcees) reste publique.
    "docs/research/2026-12-08-buffett-methode-donnees.md",
    "docs/research/2026-12-08-annexe-lettres-et-13f.md",
)

# Adresses factices deja presentes dans les tests et la doc (aucune n'est une vraie boite).
ALLOWED_EMAILS: frozenset[str] = frozenset({
    "tests@value-machine.invalid",
    "noreply@anthropic.com",
    "jane@real.org",
    "x@y.org",
    "me@real.org",
    "you@yourdomain.org",
    "you@example.com",
    "you@domain.com",
    "jane@example.com",
    "contact@example.com",
    "a@b.org",
    # Ajoutees par les taches 1-7 du plan MCP, apres la redaction de la liste ci-dessus.
    "someone@example.org",
    "probe@example.invalid",
    "ua-SECRET-4711@example.invalid",
    # Exemple du README (refuse par le serveur : marqueur example.org).
    "your-email@example.org",
})

# Une adresse commence apres un caractere qui ne peut pas en faire partie et n'est permise
# que si elle egale exactement une adresse de ALLOWED_EMAILS (pas un prefixe de domaine).
_ALLOWED_ALT = "|".join(re.escape(e) for e in sorted(ALLOWED_EMAILS))
_EMAIL = (
    r"(?<![A-Za-z0-9._%+-])"
    rf"(?!(?:{_ALLOWED_ALT})(?![A-Za-z0-9-]|\.[A-Za-z0-9]))"
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"
)

# Segment utilisateur factice permis : <nom>, %USERNAME%, $env:USERNAME, $USER.
# Les barres obliques inverses restantes sont sautees : sinon "\\<nom>" passerait par un
# separateur d'une seule barre suivi de "\".
_NOT_PLACEHOLDER = r"(?!\\*[<%$])"
# Separateur Windows : une barre oblique inverse, deux (JSON echappe), ou une barre oblique.
_SEP = r"(?:\\{1,2}|/)"

# Chaque motif porte un seul groupe nomme : son nom est celui de la violation.
# Les noms de l'ancien projet sont ecrits avec une classe de caracteres pour que ce
# fichier ne se signale pas lui-meme. "Finviz" (le site) reste permis : ce nom-la est sensible a la casse,
# les autres non.
FORBIDDEN: list[re.Pattern] = [
    re.compile(
        rf"(?P<windows_user_path>(?i:[a-z]:{_SEP}users{_SEP}|(?<![\w.])/[a-z]/users/){_NOT_PLACEHOLDER})"
    ),
    # ":" exclu avant : un chemin a lettre de lecteur et barres obliques est deja signale
    # comme chemin Windows.
    re.compile(r"(?P<unix_home_path>(?<![\w.:])/(?:Users|home)/[A-Za-z])"),
    re.compile(rf"(?P<email>{_EMAIL})"),
    re.compile(r"(?P<old_project_name>Fin[V]iz\b|(?i:\bai[-_ ]?fund|archive[/\\]phase1))"),
]


def _name(pattern: re.Pattern) -> str:
    return next(iter(pattern.groupindex))

# Exceptions justifiees : {fichier: {nom de motif}}. Chaque entree porte sa raison en commentaire.
ALLOWED: dict[str, set[str]] = {}

_SKIP_SUFFIXES = (".gz",)


def _read_text(path: Path) -> str | None:
    """Texte du fichier, ou None s'il est binaire, compresse ou illisible en UTF-8."""
    if path.suffix.lower() in _SKIP_SUFFIXES:
        return None
    data = path.read_bytes()
    if b"\x00" in data[:8192]:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def find_violations(root: Path, files: list[str]) -> list[str]:
    """Une entree "<fichier>:<ligne>: <motif>" par motif trouve sur une ligne."""
    out: list[str] = []
    for rel in files:
        path = root / rel
        if not path.is_file():
            continue
        text = _read_text(path)
        if text is None:
            continue
        allowed = ALLOWED.get(rel, set())
        for lineno, line in enumerate(text.splitlines(), start=1):
            for pattern in FORBIDDEN:
                name = _name(pattern)
                if name not in allowed and pattern.search(line):
                    out.append(f"{rel}:{lineno}: {name}")
    return out


def tracked_public_files(root: Path) -> list[str]:
    """Fichiers suivis par git, sans ceux qui ne partent pas dans le depot public."""
    listed = subprocess.run(["git", "ls-files"], capture_output=True, text=True, check=True,
                            cwd=root).stdout.splitlines()
    return [f for f in listed if not f.startswith(EXPORT_EXCLUDE)]


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    violations = find_violations(root, tracked_public_files(root))
    for v in violations:
        print(v.encode("ascii", "replace").decode("ascii"))
    print(f"{len(violations)} violation(s)")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
