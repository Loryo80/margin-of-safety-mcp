"""Libelles IMPRIMES des lignes du tableau de flux d'un depot (REGISTER, serveur MCP 0.1.18, S23).

Le nom d'une balise ne dit pas toujours ce que la ligne contient ; son libelle imprime, si. La presentation
(``*_pre.xml``) donne, pour chaque ligne du tableau, le role du libelle affiche ; ``*_lab.xml`` donne son texte.
Sans ces fichiers, l'unique ``*.xsd`` s'il les porte. Fichier absent, multiple ou illisible -> None (jamais devine).
Erreur de reseau : EdgarError, comme pour la structure de calcul. Depot immuable -> cache disque permanent.
"""
from __future__ import annotations

import gzip
import json
import re
from pathlib import Path
from xml.etree import ElementTree

from value_machine import disk_cache
from value_machine.providers.sec_edgar import (
    calculation,
    instance,
    off_loop,
    provider,
    raw_files,
)
from value_machine.providers.sec_edgar.filing_lock import one_reader

# A INCREMENTER a toute modification de la lecture ou du format du cache.
LABELS_VERSION = 1
INVESTING = tuple(f"{calculation.US_GAAP}:NetCashProvidedByUsedInInvestingActivities{s}" for s in ("", "ContinuingOperations"))
STANDARD = "http://www.xbrl.org/2003/role/label"
_LINK, _XLINK = calculation._LINK, calculation._XLINK
_LANG = "{http://www.w3.org/XML/1998/namespace}lang"

Labels = dict[str, tuple[str, ...]]                   # nom qualifie -> libelles imprimes, tries
Texts = dict[tuple[str, str], set[str]]               # (nom, role du libelle) -> textes


def _root(xml: bytes):
    try:
        root = ElementTree.fromstring(xml)
    except (ElementTree.ParseError, LookupError, ValueError) as exc:
        raise calculation._Unreadable(str(exc)) from exc
    if root.tag not in calculation._ROOTS:
        raise calculation._Unreadable(root.tag)
    return root


def _locs(link) -> dict[str | None, str]:
    return {e.get(f"{_XLINK}label"): calculation._qualified(e.get(f"{_XLINK}href")) for e in link.iter(f"{_LINK}loc")}


def _texts(root) -> Texts:
    """(nom, role du libelle) -> textes anglais ou sans langue."""
    out: dict[tuple[str, str], set[str]] = {}
    for link in root.iter(f"{_LINK}labelLink"):
        names, res = _locs(link), {}
        for e in link.iter(f"{_LINK}label"):
            if (e.get(_LANG) or "en").lower().startswith("en"):
                text = re.sub(r"\s+", " ", "".join(e.itertext())).strip()
                res.setdefault(e.get(f"{_XLINK}label"), []).append((e.get(f"{_XLINK}role") or STANDARD, text))
        for a in link.iter(f"{_LINK}labelArc"):
            name = names.get(a.get(f"{_XLINK}from"))
            for role, text in res.get(a.get(f"{_XLINK}to"), []) if name and a.get("use") != "prohibited" else []:
                if text:
                    out.setdefault((name, role), set()).add(text)
    return out


def parse_files(presentation: bytes, labels: bytes) -> tuple[ElementTree.Element, Texts] | None:
    """(racine de la presentation, textes des libelles), chaque fichier analyse une fois ; None : un des deux illisible."""
    try:
        labels_root = _root(labels)
        return (labels_root if presentation == labels else _root(presentation)), _texts(labels_root)
    except calculation._Unreadable:
        return None


def parse_labels(presentation: bytes, labels: bytes) -> Labels | None:
    """Libelles imprimes dans les tableaux qui portent un total d'investissement ; None : aucun ou illisible."""
    parsed = parse_files(presentation, labels)
    return None if parsed is None else labels_of(*parsed)


def labels_of(root, texts: Texts) -> Labels | None:
    """``parse_labels`` sur des fichiers deja lus."""
    try:
        tables: dict[str, dict[str, set[str]]] = {}
        for link in root.iter(f"{_LINK}presentationLink"):
            names, shown = _locs(link), tables.setdefault(link.get(f"{_XLINK}role") or "", {})
            for a in link.iter(f"{_LINK}presentationArc"):
                name = names.get(a.get(f"{_XLINK}to"))
                if name and a.get("use") != "prohibited":
                    shown.setdefault(name, set()).add(a.get("preferredLabel") or STANDARD)
    except calculation._Unreadable:
        return None
    out: dict[str, set[str]] = {}
    for shown in tables.values():
        if any(t in shown for t in INVESTING):
            for name, roles in shown.items():
                for role in roles:
                    out.setdefault(name, set()).update(texts.get((name, role)) or texts.get((name, STANDARD), ()))
    return {n: tuple(sorted(t)) for n, t in sorted(out.items()) if t} or None


def locate(file_names: list[str], suffix: str) -> str | None:
    """L'unique fichier ``suffix`` ; sans aucun, l'unique ``*.xsd`` ; sinon None."""
    for end in (suffix, ".xsd"):
        found = [n for n in file_names if n.lower().endswith(end)]
        if found:
            return found[0] if len(found) == 1 else None
    return None


# ------------------------------------------------------------------ cache
def _cache_path(cik: int, accession: str) -> Path:
    return instance.cache_dir() / "sec_instances" / str(cik) / f"{accession}.cflab.json.gz"


def _load(path: Path) -> tuple[bool, Labels | None]:
    """(lu, libelles). Absent, corrompu ou d'une autre version -> (False, None)."""
    try:
        payload = json.loads(gzip.decompress(path.read_bytes()))
        if not isinstance(payload, dict) or payload.get("version") != LABELS_VERSION:
            return False, None
        rows = payload["labels"]
        return True, None if rows is None else {n: tuple(t) for n, t in rows.items()}
    except (*disk_cache.READ_ERRORS, AttributeError):
        return False, None


def read_both(cik: int, accession: str, presentation: bytes, labels: bytes):
    """(libelles du tableau de flux, libelles du bilan) : les deux lecteurs veulent les deux memes fichiers, analyses une
    seule fois ; chaque resultat lisible est garde dans son cache, un illisible (None) jamais (REGISTER S12)."""
    from value_machine.providers.sec_edgar import (
        balance_sheet_labels as sheet,  # importe ce module
    )

    parsed = parse_files(presentation, labels)
    if parsed is None:
        return None, None
    flows, sheets = labels_of(*parsed), sheet.sheets_of(*parsed)
    if flows is not None:
        disk_cache.write_atomic(_cache_path(cik, accession), disk_cache.pack(
            json.dumps({"version": LABELS_VERSION, "labels": flows}).encode("utf-8")))
    if sheets is not None:
        sheet.store(cik, accession, sheets)
    return flows, sheets


@one_reader
async def fetch_labels(cik: int, accession: str) -> Labels | None:
    """Libelles imprimes du tableau de flux du depot, ou None s'ils ne sont pas lisibles."""
    path = _cache_path(cik, accession)
    read, labels = _load(path)
    if read:
        return labels
    p = provider.get_provider()
    folder = f"Archives/edgar/data/{cik}/{accession.replace('-', '')}"
    try:
        listing = json.loads(await p.fetch(f"{folder}/index.json", host="www", fresh_ttl=provider.TTL_ARCHIVE_DOC))
        names = [i["name"] for i in listing["directory"]["item"]]
    except (json.JSONDecodeError, KeyError, TypeError):
        return None                                   # index illisible : inconnu, rien en cache
    files = locate(names, "_pre.xml"), locate(names, "_lab.xml")
    if None in files:
        return None
    raw = {n: (await raw_files.fetch(folder, n)).encode("utf-8") for n in dict.fromkeys(files)}
    return (await off_loop.run(read_both, cik, accession, raw[files[0]], raw[files[1]]))[0]
