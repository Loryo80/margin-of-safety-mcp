"""Elements PRESENTES dans chaque role d'un depot (REGISTER, serveur MCP 0.1.31, S42.3 bis.2).

Lue dans l'unique ``*_pre.xml`` du depot, sinon dans son unique ``*.xsd`` s'il porte des ``presentationLink`` (meme
recherche que ``cash_flow_labels``). Sert a dire si un element de dette figure au bilan (role de bilan) ou seulement
dans une note. Fichier absent, multiple ou illisible -> None (jamais devine). Erreur de reseau : EdgarError.
Depot immuable -> cache disque permanent, absence comprise ; un fichier illisible n'est jamais garde en cache
(REGISTER S12).
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path

from value_machine import disk_cache
from value_machine.providers.sec_edgar import (
    calculation,
    cash_flow_labels,
    instance,
    provider,
    raw_files,
)
from value_machine.providers.sec_edgar.filing_lock import one_reader

# A INCREMENTER a toute modification de la lecture ou du format du cache.
PRESENTATION_VERSION = 1
_LINK, _XLINK = calculation._LINK, calculation._XLINK

Presentation = dict[str, tuple[str, ...]]             # role -> noms qualifies presentes, tries


def parse_presentation(xml: bytes) -> Presentation | None:
    """Noms qualifies presentes (arcs non interdits, parents et enfants) par role ; None : aucun ou illisible."""
    try:
        roles: dict[str, set[str]] = {}
        for link in cash_flow_labels._root(xml).iter(f"{_LINK}presentationLink"):
            names = cash_flow_labels._locs(link)
            shown = roles.setdefault(link.get(f"{_XLINK}role") or "", set())
            for a in link.iter(f"{_LINK}presentationArc"):
                if a.get("use") == "prohibited":
                    continue
                shown.update(n for n in (names.get(a.get(f"{_XLINK}from")), names.get(a.get(f"{_XLINK}to"))) if n)
    except calculation._Unreadable:
        return None
    return {uri: tuple(sorted(n)) for uri, n in sorted(roles.items()) if n} or None


# ------------------------------------------------------------------ cache
def _cache_path(cik: int, accession: str) -> Path:
    return instance.cache_dir() / "sec_instances" / str(cik) / f"{accession}.pre.json.gz"


def _load(path: Path) -> tuple[bool, Presentation | None]:
    """(lu, presentation). Absent, corrompu ou d'une autre version -> (False, None)."""
    try:
        payload = json.loads(gzip.decompress(path.read_bytes()))
        if not isinstance(payload, dict) or payload.get("version") != PRESENTATION_VERSION:
            return False, None
        rows = payload["roles"]
        return True, None if rows is None else {uri: tuple(n) for uri, n in rows.items()}
    except (*disk_cache.READ_ERRORS, AttributeError):
        return False, None


@one_reader
async def fetch_presentation(cik: int, accession: str) -> Presentation | None:
    """Elements presentes par role dans le depot ``accession``, ou None s'ils ne sont pas lisibles."""
    path = _cache_path(cik, accession)
    read, roles = _load(path)
    if read:
        return roles
    p = provider.get_provider()
    folder = f"Archives/edgar/data/{cik}/{accession.replace('-', '')}"
    try:
        listing = json.loads(await p.fetch(f"{folder}/index.json", host="www", fresh_ttl=provider.TTL_ARCHIVE_DOC))
        names = [i["name"] for i in listing["directory"]["item"]]
    except (json.JSONDecodeError, KeyError, TypeError):
        return None                                   # index illisible : inconnu, rien en cache
    name = cash_flow_labels.locate(names, "_pre.xml")
    roles = None
    if name is not None:
        raw = await raw_files.fetch(folder, name)
        roles = parse_presentation(raw.encode("utf-8"))
        if roles is None:
            return None                               # illisible : inconnu, jamais garde en cache (REGISTER S12)
    disk_cache.write_atomic(path, disk_cache.pack(        # absence comprise (fichier absent ou multiple)
        json.dumps({"version": PRESENTATION_VERSION, "roles": roles}).encode("utf-8")))
    return roles
