"""Derniers fichiers bruts d'un depot lus dans ce processus (``_pre.xml``, ``_lab.xml``, ``.xsd``).

Plusieurs lecteurs (structure de calcul dans un schema, etiquettes du cash-flow, presentation et etiquettes du bilan) lisent les memes fichiers
d'un meme depot l'un apres l'autre ; ils ne sont pas gardes sur disque (``store=False``). Cette memoire courte, en
processus seulement, evite de les telecharger deux ou trois fois. Un echec n'y est jamais garde.

Chaque appel (``scope``) a sa memoire, videe a sa fin : des appels paralleles ne se chassent pas leurs fichiers (0.1.32, REGISTER
S45.1). Un fichier absent de la sienne est d'abord cherche dans celles des autres appels ouverts (deux appels sur la meme societe
lisent les memes depots) ; il est alors garde dans la sienne, rien n'est retire chez l'autre. Hors de toute portee, une memoire
commune au processus.

Archive (0.1.36, REGISTER S51.3) : SEC sert aussi les fichiers XBRL d'un depot en un seul ``<accession>-xbrl.zip`` (schema, calcul,
presentation, libelles ; l'instance aussi, sauf pour un depot Inline XBRL). Elle est demandee d'abord ; absente ou illisible, les fichiers sont
lus un par un, comme avant. Une panne n'est pas une absence : elle remonte.
"""
from __future__ import annotations

import contextlib
import io
import json
import logging
import zipfile
from collections import OrderedDict
from collections.abc import Iterator
from contextvars import ContextVar

from value_machine.providers.sec_edgar import provider
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode

log = logging.getLogger(__name__)
KEEP = 12                       # archives et fichiers gardes : 3 societes lues a la fois (``vm_screen``), quatre exercices chacune (``pipeline.ROWS_AT_ONCE``)
MAX_MEMBER = 400_000_000         # octets decompresses d'un fichier de l'archive ; au-dela, il est lu seul
Entry = str | zipfile.ZipFile | None
Files = OrderedDict[tuple[str, str], Entry]     # (dossier, nom) -> texte ; (dossier, ARCHIVE) -> archive, None si absente
ARCHIVE = "-xbrl.zip"
EXPECTED = (".xsd", "_cal.xml", "_pre.xml", "_lab.xml")
_recent: Files = OrderedDict()
_scoped: ContextVar[Files | None] = ContextVar("sec_raw_files", default=None)
_open: dict[int, Files] = {}    # memoires des appels en cours, par identite (deux memoires egales restent distinctes)


@contextlib.contextmanager
def scope() -> Iterator[Files]:
    """Memoire propre a un appel (ses taches filles en heritent) ; une portee deja ouverte est reprise telle quelle."""
    current = _scoped.get()
    if current is not None:
        yield current
        return
    files: Files = OrderedDict()
    token = _scoped.set(files)
    _open[id(files)] = files
    try:
        yield files
    finally:
        _scoped.reset(token)
        del _open[id(files)]
        files.clear()


def _held(key: tuple[str, str]) -> tuple[Files, bool, Entry]:
    """(memoire de l'appel, trouve, valeur), cherche aussi dans la memoire des autres appels ouverts."""
    scoped = _scoped.get()
    files = _recent if scoped is None else scoped
    for other in (files, *(_open.values() if scoped is not None else ())):
        if key in other:
            return files, True, other[key]
    return files, False, None


def _keep(files: Files, key: tuple[str, str], entry: Entry) -> None:
    files[key] = entry
    files.move_to_end(key)
    held = [k for k, v in files.items() if v is not None]    # une archive absente (None) ne pese rien : jamais oubliee pendant l'appel
    for old in held[:max(0, len(held) - KEEP)]:
        del files[old]


async def _download(folder: str) -> zipfile.ZipFile | None:
    digits = folder.rsplit("/", 1)[1]
    name = f"{digits[:10]}-{digits[10:12]}-{digits[12:]}{ARCHIVE}"
    try:
        return zipfile.ZipFile(io.BytesIO(await provider.get_provider().fetch_bytes(f"{folder}/{name}", host="www")))
    except EdgarError as exc:
        if exc.code is not ErrorCode.NO_RESULTS:
            raise
    except Exception as exc:  # noqa: BLE001 - archive abimee : zipfile leve bien plus que BadZipFile ; les fichiers seuls restent lisibles
        log.warning("unreadable archive %s: %s", name, type(exc).__name__)
    return None


async def _archive(folder: str) -> zipfile.ZipFile | None:
    key = (folder, ARCHIVE)
    files, found, archive = _held(key)
    if not found:
        archive = await _download(folder)
    _keep(files, key, archive)
    return archive


def _member(archive: zipfile.ZipFile | None, name: str) -> str | None:
    """Texte d'un fichier de l'archive, comme SEC le sert seul (UTF-8, fins de ligne simples) ; absent ou illisible : None."""
    try:
        if archive is None or archive.getinfo(name).file_size > MAX_MEMBER:
            return None
        return archive.read(name).decode("utf-8", "replace").replace("\r\n", "\n")
    except Exception:  # noqa: BLE001 - absent ou abime : lu seul
        return None


async def listing(folder: str) -> list[str]:
    """Noms de tous les fichiers du depot, lus dans son index. Index illisible : ``JSONDecodeError``, ``KeyError`` ou ``TypeError``."""
    body = await provider.get_provider().fetch(f"{folder}/index.json", host="www", fresh_ttl=provider.TTL_ARCHIVE_DOC)
    return [i["name"] for i in json.loads(body)["directory"]["item"]]


async def names(folder: str) -> list[str]:
    """Noms des fichiers XBRL du depot : ceux de l'archive, sinon ceux de l'index (``listing``). Une archive sans l'un des fichiers attendus
    ne prouve pas son absence du depot : l'index tranche (une absence est gardee sur disque par les lecteurs)."""
    archive = await _archive(folder)
    inside = archive.namelist() if archive is not None else []
    return inside if all(any(n.lower().endswith(end) for n in inside) for end in EXPECTED) else await listing(folder)


async def archived_names(folder: str, *, ask: bool) -> list[str]:
    """Noms dans l'archive ; pas encore lue et ``ask`` faux : aucun, sans la demander."""
    if not ask and not _held((folder, ARCHIVE))[1]:
        return []
    archive = await _archive(folder)
    return archive.namelist() if archive is not None else []


async def fetch(folder: str, name: str, *, keep: bool = True) -> str:
    """Fichier ``name`` du dossier ``folder`` : archive deja lue, derniers fichiers lus, sinon une requete (gardee si ``keep``)."""
    files, _, archive = _held((folder, ARCHIVE))
    if (text := _member(archive, name)) is not None:
        return text
    key = (folder, name)
    files, found, text = _held(key)
    if not found:
        text = await provider.get_provider().fetch(f"{folder}/{name}", host="www", fresh_ttl=0, store=False)
    if keep:
        _keep(files, key, text)
    return text


def clear() -> None:
    _recent.clear()
