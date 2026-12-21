"""Index trimestriel des depots de la SEC (``full-index/<AAAA>/QTR<n>/form.idx``), reduit aux depots annuels.

Le fichier de la SEC (environ 50 Mo par trimestre) passe par le fournisseur (file des requetes, rythme, identite
``SEC_USER_AGENT``) et n'est jamais garde tel quel : on garde seulement ses lignes de depots annuels (``ANNUAL_FORMS``),
octets non modifies, compressees, dans ``<cache>/store/form_idx/`` (donnees traitees, decision de l'utilisateur du
2026-12-18). Une ligne : forme, societe, CIK, date de depot, chemin ``edgar/data/<cik>/<numero de depot>.txt``.

Fraicheur :
- trimestre REGLE (``today`` au moins ``SETTLE_DAYS`` jours apres sa fin) : telecharge une seule fois, fichier ``final`` ;
- trimestre en cours (ou fini depuis moins de ``SETTLE_DAYS`` jours) : fichier ``partial``, retelecharge s'il a plus de
  24 h ; pas encore publie par la SEC (404) -> extrait vide, redemande apres 24 h. Un fichier ``partial`` ne devient
  jamais ``final`` : un trimestre regle est relu une fois de plus, entier.
Un 404 sur un trimestre regle, ou un fichier sans l'en-tete de l'index, est une erreur (jamais un extrait vide).

Financial Statement Data Sets (``FSDS_URL``, lot 1 tache 6) : fichier trimestriel telecharge par le meme fournisseur
(``ensure_fsds``), garde le temps d'en lire les ventes (``store.fsds``), puis efface.
"""
from __future__ import annotations

import asyncio
import gzip
import re
import time
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from value_machine import disk_cache
from value_machine.providers.sec_edgar import off_loop, provider
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode
from value_machine.providers.sec_edgar.instance import cache_dir

ANNUAL_FORMS = ("10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A")
CURRENT_QUARTER_TTL_S = 24 * 3600.0
SETTLE_DAYS = 3             # la SEC reconstruit l'index la nuit : le dernier jour du trimestre y entre le lendemain

_PREFIXES = tuple(f"{form} " for form in ANNUAL_FORMS)
# Meme decoupage que l'index de form.idx du module des gerants (colonnes separees par 2 espaces ou plus), chemin en plus.
_LINE = re.compile(r"^(\S+(?: \S+)*?)\s{2,}(.+?)\s+(\d+)\s+(\d{4}-\d{2}-\d{2})\s+"
                   r"edgar/data/\d+/(\d{10}-\d{2}-\d{6})\.txt\s*$")
_HEADER = re.compile(r"^Form Type\s+Company Name\s+CIK\s+Date Filed\s+File Name\s*$\n^-{20,}\s*$", re.MULTILINE)


@dataclass(frozen=True)
class AnnualFiling:
    cik: int
    form: str
    filed: date
    accession: str


def FORM_INDEX_URL(year: int, quarter: int) -> str:
    return f"https://www.sec.gov/{_index_path(year, quarter)}"


def _index_path(year: int, quarter: int) -> str:
    return f"Archives/edgar/full-index/{year}/QTR{quarter}/form.idx"


def quarter_of(day: date) -> tuple[int, int]:
    return day.year, (day.month - 1) // 3 + 1


def quarter_end(year: int, quarter: int) -> date:
    return (date(year + 1, 1, 1) if quarter == 4 else date(year, 3 * quarter + 1, 1)) - timedelta(days=1)


def settled(year: int, quarter: int, today: date) -> bool:
    return today >= quarter_end(year, quarter) + timedelta(days=SETTLE_DAYS)


def extract_path(year: int, quarter: int, *, final: bool) -> Path:
    return cache_dir() / "store" / "form_idx" / f"{year}QTR{quarter}.{'final' if final else 'partial'}.idx.gz"


def annual_rows(text: str) -> Iterator[AnnualFiling]:
    """Depots annuels (forme exacte dans ``ANNUAL_FORMS``) des lignes de ``text`` ; numero de depot tire du chemin."""
    for line in text.splitlines():
        if (m := _LINE.match(line)) and m.group(1) in ANNUAL_FORMS:
            yield AnnualFiling(int(m.group(3)), m.group(1), date.fromisoformat(m.group(4)), m.group(5))


def read_extract(path: Path) -> list[AnnualFiling]:
    return list(annual_rows(gzip.decompress(path.read_bytes()).decode("latin-1")))


def _annual_extract(raw: bytes) -> bytes:
    text = raw.decode("latin-1")
    if not _HEADER.search(text):
        raise EdgarError(ErrorCode.PARSE_FAILED, "SEC form.idx without its column header; not an EDGAR index.")
    kept = [line for line in text.splitlines() if line.startswith(_PREFIXES)]
    return disk_cache.pack("".join(f"{line}\n" for line in kept).encode("latin-1"))


_locks: dict[tuple[int, int], asyncio.Lock] = {}
_locks_loop: asyncio.AbstractEventLoop | None = None


def _lock(year: int, quarter: int) -> asyncio.Lock:
    global _locks_loop
    loop = asyncio.get_running_loop()
    if _locks_loop is not loop:               # verrous lies a la boucle : une nouvelle boucle repart de zero
        _locks.clear()
        _locks_loop = loop
    return _locks.setdefault((year, quarter), asyncio.Lock())


def _young(path: Path) -> bool:
    try:
        return time.time() - path.stat().st_mtime <= CURRENT_QUARTER_TTL_S
    except OSError:
        return False


def FSDS_URL(year: int, quarter: int) -> str:
    return f"https://www.sec.gov/{_fsds_path(year, quarter)}"


def _fsds_path(year: int, quarter: int) -> str:
    return f"files/dera/data/financial-statement-data-sets/{year}q{quarter}.zip"


def fsds_path(year: int, quarter: int) -> Path:
    return cache_dir() / "store" / "fsds" / f"{year}q{quarter}.zip"


def _check_fsds(path: Path) -> None:
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
    except zipfile.BadZipFile:
        names = set()
    if not {"sub.txt", "num.txt"} <= names:
        raise EdgarError(ErrorCode.PARSE_FAILED, "SEC Financial Statement Data Set is not a zip with sub.txt and num.txt.")


async def ensure_fsds(year: int, quarter: int) -> Path:
    """Chemin du fichier trimestriel des Financial Statement Data Sets (``FSDS_URL``), telecharge par le fournisseur
    s'il n'est pas deja sur disque (ecrit par morceaux, jamais entier en memoire). Fichier de passage : l'appelant en lit les ventes puis l'efface (donnees traitees
    seulement). Un 404 (trimestre pas encore publie) remonte tel quel (``NO_RESULTS``) ; l'appelant decide."""
    path = fsds_path(year, quarter)
    if path.is_file():
        return path
    await provider.get_provider().fetch_to_file(_fsds_path(year, quarter), host="www", dest=path)   # par morceaux
    try:
        await off_loop.run(_check_fsds, path)
    except BaseException:
        path.unlink(missing_ok=True)              # pas un zip des FSDS : le prochain appel le retelecharge
        raise
    return path


async def ensure_form_index(year: int, quarter: int, *, today: date) -> Path:
    """Chemin de l'extrait annuel du trimestre, telecharge si besoin (regles de fraicheur du module)."""
    final = settled(year, quarter, today)
    path = extract_path(year, quarter, final=final)
    async with _lock(year, quarter):
        if path.is_file() and (final or _young(path)):
            return path
        try:
            raw = await provider.get_provider().fetch_bytes(_index_path(year, quarter), host="www")
            data = await off_loop.run(_annual_extract, raw)
        except EdgarError as exc:
            if final or exc.code != ErrorCode.NO_RESULTS:
                raise
            data = disk_cache.pack(b"")       # trimestre pas encore publie : vide, redemande apres 24 h
        if not disk_cache.write_atomic(path, data):
            raise OSError(f"cannot write {path.name} in the server cache")
        if final:
            extract_path(year, quarter, final=False).unlink(missing_ok=True)
        return path
