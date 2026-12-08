"""Cache disque des reponses HTTP des fournisseurs (SEC, FRED), entre deux executions,
et primitives communes a tous les caches disque (HTTP, instances XBRL, prix).

Le cache memoire des providers disparait a la fin de chaque commande `vm` : sans disque,
chaque execution re-telecharge companyfacts (plusieurs Mo), la table des tickers, les
submissions. Ici : meme duree de fraicheur (``fresh_ttl`` de l'appelant), age mesure
sur l'horloge murale (mtime du fichier) et RENDU a l'appelant (le cache memoire repart
de cet age, pas de zero), ecriture atomique, contenu gzip.

Regle commune : un cache ne fait JAMAIS echouer une analyse. Fichier absent, tronque,
corrompu (y compris `zlib.error` au-dela de l'en-tete gzip) -> on refait le travail ;
ecriture impossible (disque plein, lecture seule) -> ignoree.

Jamais de secret dans une cle : l'appelant construit la cle AVANT d'injecter une cle
d'API (comme pour le cache memoire). ``VALUE_MACHINE_DISK_CACHE=0`` desactive (tests).
"""
from __future__ import annotations

import gzip
import hashlib
import os
import time
import zlib
from pathlib import Path

ENV_DISABLE = "VALUE_MACHINE_DISK_CACHE"

# Tout ce qu'une lecture de fichier de cache peut lever sans que ce soit un bug du code.
READ_ERRORS: tuple[type[BaseException], ...] = (
    OSError, EOFError, zlib.error, gzip.BadGzipFile, UnicodeDecodeError, ValueError, KeyError, TypeError,
)


def enabled() -> bool:
    return os.environ.get(ENV_DISABLE, "1") != "0"


def write_atomic(path: Path, data: bytes) -> bool:
    """Ecrit ``data`` (deja compresse si voulu) de facon atomique. Fichier temporaire
    propre au processus : deux executions simultanees ne s'ecrasent pas. Echec -> False."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(data)
        tmp.replace(path)
        return True
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def _path(namespace: str, key: str) -> Path:
    from value_machine.providers.sec_edgar.instance import cache_dir
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return cache_dir() / "http" / namespace / f"{digest}.gz"


def get(namespace: str, key: str, max_age_s: float) -> tuple[str, float] | None:
    """(texte, age en secondes) si une copie plus jeune que ``max_age_s`` existe."""
    if not enabled() or max_age_s <= 0:
        return None
    p = _path(namespace, key)
    try:
        age = max(0.0, time.time() - p.stat().st_mtime)
        if age > max_age_s:
            return None
        return gzip.decompress(p.read_bytes()).decode("utf-8"), age
    except READ_ERRORS:
        return None                       # absent ou corrompu : refetch, jamais une erreur


def put(namespace: str, key: str, text: str) -> None:
    if enabled():
        write_atomic(_path(namespace, key), gzip.compress(text.encode("utf-8"), mtime=0))
