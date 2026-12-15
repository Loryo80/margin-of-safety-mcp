"""Structure de calcul d'un depot (REGISTER, serveur MCP 0.1.15, S2) : quelles lignes s'additionnent.

Lue dans l'unique ``*_cal.xml`` du depot, sinon dans son unique ``*.xsd`` s'il porte des
``calculationLink``. Fichier absent, multiple ou illisible -> None (jamais une structure devinee).
Une erreur de reseau reste une erreur (EdgarError), comme pour l'instance.

Efficacite : un depot est immuable -> cache disque permanent, absence comprise.
"""
from __future__ import annotations

import gzip
import json
import math
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

from value_machine import disk_cache
from value_machine.providers.sec_edgar import instance, provider, raw_files
from value_machine.providers.sec_edgar.filing_lock import one_reader

# A INCREMENTER a toute modification de parse_calculation ou du format du cache.
CALC_VERSION = 2
_LINK = "{http://www.xbrl.org/2003/linkbase}"
_XLINK = "{http://www.w3.org/1999/xlink}"
_FASB = "fasb.org/us-gaap"
_ROOTS = (f"{_LINK}linkbase", "{http://www.w3.org/2001/XMLSchema}schema")
US_GAAP = "us-gaap"


@dataclass(frozen=True)
class Arc:
    parent: str                        # nom qualifie : "us-gaap:X" ou "<prefixe>:X"
    child: str
    weight: float | None               # None : poids illisible
    prohibited: bool


@dataclass(frozen=True)
class Role:
    uri: str
    arcs: tuple[Arc, ...]


class _Unreadable(Exception):
    pass


def _qualified(href: str | None) -> str:
    """``...us-gaap-2025.xsd#us-gaap_AssetsCurrent`` -> ``us-gaap:AssetsCurrent``. us-gaap = le schema
    du FASB, pas un prefixe choisi par le deposant (qui devient ``ext``)."""
    schema, _, fragment = (href or "").partition("#")
    prefix, sep, local = fragment.partition("_")
    if not (sep and prefix and local):
        raise _Unreadable(href)
    if _FASB in schema:
        return f"{US_GAAP}:{local}"
    return f"{'ext' if prefix == US_GAAP else prefix}:{local}"


def _weight(raw: str | None) -> float | None:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _read(xml: bytes) -> list[Role]:
    """Roles et arcs de calcul ([] : fichier lisible sans ``calculationLink``). Illisible -> _Unreadable."""
    try:
        root = ElementTree.fromstring(xml)
    except (ElementTree.ParseError, LookupError, ValueError) as exc:          # LookupError : encodage inconnu
        raise _Unreadable(str(exc)) from exc
    if root.tag not in _ROOTS:                                                # page d'erreur HTML servie en 200
        raise _Unreadable(root.tag)
    roles: dict[str, list[Arc]] = {}
    for link in root.iter(f"{_LINK}calculationLink"):
        names = {e.get(f"{_XLINK}label"): _qualified(e.get(f"{_XLINK}href")) for e in link.iter(f"{_LINK}loc")}
        arcs = roles.setdefault(link.get(f"{_XLINK}role") or "", [])
        for a in link.iter(f"{_LINK}calculationArc"):
            ends = a.get(f"{_XLINK}from"), a.get(f"{_XLINK}to")
            if not all(e in names for e in ends):
                raise _Unreadable(f"etiquette inconnue : {ends}")
            arcs.append(Arc(names[ends[0]], names[ends[1]], _weight(a.get("weight")), a.get("use") == "prohibited"))
    return [Role(uri, tuple(arcs)) for uri, arcs in roles.items()]


def parse_calculation(xml: bytes) -> list[Role] | None:
    """Roles et arcs de calcul, ou None : fichier illisible ou sans ``calculationLink``."""
    try:
        return _read(xml) or None
    except _Unreadable:
        return None


def locate_calculation(file_names: list[str]) -> str | None:
    """L'unique ``*_cal.xml`` ; sans aucun, l'unique ``*.xsd`` ; sinon None."""
    cal = [n for n in file_names if n.lower().endswith("_cal.xml")]
    if cal:
        return cal[0] if len(cal) == 1 else None
    xsd = [n for n in file_names if n.lower().endswith(".xsd")]
    return xsd[0] if len(xsd) == 1 else None


# ------------------------------------------------------------------ cache
def _cache_path(cik: int, accession: str) -> Path:
    return instance.cache_dir() / "sec_instances" / str(cik) / f"{accession}.calc.json.gz"


def _dump(path: Path, roles: list[Role] | None, *, version: int = CALC_VERSION) -> bool:
    rows = None if roles is None else [[r.uri, [[a.parent, a.child, a.weight, a.prohibited] for a in r.arcs]]
                                       for r in roles]
    payload = {"version": version, "roles": rows}
    return disk_cache.write_atomic(path, disk_cache.pack(json.dumps(payload).encode("utf-8")))


def _load(path: Path) -> tuple[bool, list[Role] | None]:
    """(lu, roles). Absent, corrompu ou d'une autre version -> (False, None)."""
    try:
        payload = json.loads(gzip.decompress(path.read_bytes()))
        if not isinstance(payload, dict) or payload.get("version") != CALC_VERSION:
            return False, None
        if payload["roles"] is None:
            return True, None
        return True, [Role(uri, tuple(Arc(p, c, None if w is None else float(w), bool(x)) for p, c, w, x in arcs))
                      for uri, arcs in payload["roles"]]
    except disk_cache.READ_ERRORS:
        return False, None


@one_reader
async def fetch_calculation(cik: int, accession: str) -> list[Role] | None:
    """Structure de calcul du depot ``accession``, ou None s'il n'en a pas de lisible."""
    path = _cache_path(cik, accession)
    read, roles = _load(path)
    if read:
        return roles
    p = provider.get_provider()
    folder = f"Archives/edgar/data/{cik}/{accession.replace('-', '')}"
    try:
        listing = json.loads(await p.fetch(f"{folder}/index.json", host="www",
                                           fresh_ttl=provider.TTL_ARCHIVE_DOC))
        names = [i["name"] for i in listing["directory"]["item"]]
    except (json.JSONDecodeError, KeyError, TypeError):
        return None                                   # index illisible : inconnu, rien en cache
    name = locate_calculation(names)
    roles = None
    if name is not None:
        # un schema porte aussi presentation et libelles : lu une fois pour tous ; un _cal.xml ne sert qu'ici
        raw = (await raw_files.fetch(folder, name) if name.lower().endswith(".xsd")
               else await p.fetch(f"{folder}/{name}", host="www", fresh_ttl=0, store=False))
        try:
            roles = _read(raw.encode("utf-8")) or None
        except _Unreadable:
            return None                               # inconnu, jamais garde en cache (REGISTER S12)
    _dump(path, roles)
    return roles
