"""Libelles IMPRIMES des lignes du bilan d'un depot (REGISTER, serveur MCP 0.1.31, S44bis.1).

Meme lecture que ``cash_flow_labels`` (``*_pre.xml`` : lignes et role du libelle affiche ; ``*_lab.xml`` : textes), pour
chaque role de bilan. Un role par bilan : c'est l'appelant qui exige un bilan unique. Une ligne sans libelle lisible
garde un libelle vide, jamais devine. Fichier absent, multiple ou illisible -> None. Erreur de reseau : EdgarError.
Depot immuable -> cache disque permanent ; un fichier illisible n'est jamais garde en cache (REGISTER S12).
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
    off_loop,
    provider,
    raw_files,
)
from value_machine.providers.sec_edgar.filing_lock import one_reader
from value_machine.quant.normalizer import is_balance_sheet_role

# A INCREMENTER a toute modification de la lecture ou du format du cache.
LABELS_VERSION = 1
_LINK, _XLINK = calculation._LINK, calculation._XLINK

SheetLabels = dict[str, dict[str, tuple[str, ...]]]   # role de bilan -> nom qualifie -> libelles imprimes, tries


def parse_labels(presentation: bytes, labels: bytes) -> SheetLabels | None:
    """Libelles des lignes presentees dans chaque role de bilan ({} : aucun role de bilan) ; None : illisible."""
    parsed = cash_flow_labels.parse_files(presentation, labels)
    return None if parsed is None else sheets_of(*parsed)


def sheets_of(root, texts: cash_flow_labels.Texts) -> SheetLabels | None:
    """``parse_labels`` sur des fichiers deja lus (``cash_flow_labels.parse_files``)."""
    try:
        sheets: dict[str, dict[str, set[str]]] = {}
        for link in root.iter(f"{_LINK}presentationLink"):
            role = link.get(f"{_XLINK}role") or ""
            if not is_balance_sheet_role(role):
                continue
            names, sheet = cash_flow_labels._locs(link), sheets.setdefault(role, {})
            for a in link.iter(f"{_LINK}presentationArc"):
                name = names.get(a.get(f"{_XLINK}to"))
                if name and a.get("use") != "prohibited":
                    shown = a.get("preferredLabel") or cash_flow_labels.STANDARD
                    found = texts.get((name, shown)) or texts.get((name, cash_flow_labels.STANDARD)) or {""}
                    sheet.setdefault(name, set()).update(found)
    except calculation._Unreadable:
        return None
    return {role: {n: tuple(sorted(t)) for n, t in sorted(sheet.items())} for role, sheet in sorted(sheets.items())}


# ------------------------------------------------------------------ cache
def _cache_path(cik: int, accession: str) -> Path:
    return instance.cache_dir() / "sec_instances" / str(cik) / f"{accession}.bslab.json.gz"


def _load(path: Path) -> tuple[bool, SheetLabels | None]:
    """(lu, libelles). Absent, corrompu ou d'une autre version -> (False, None)."""
    try:
        payload = json.loads(gzip.decompress(path.read_bytes()))
        if not isinstance(payload, dict) or payload.get("version") != LABELS_VERSION:
            return False, None
        rows = payload["sheets"]
        return True, None if rows is None else {r: {n: tuple(t) for n, t in s.items()} for r, s in rows.items()}
    except (*disk_cache.READ_ERRORS, AttributeError):
        return False, None


def store(cik: int, accession: str, sheets: SheetLabels | None) -> None:
    disk_cache.write_atomic(_cache_path(cik, accession), disk_cache.pack(
        json.dumps({"version": LABELS_VERSION, "sheets": sheets}).encode("utf-8")))


@one_reader
async def fetch_labels(cik: int, accession: str) -> SheetLabels | None:
    """Libelles imprimes des bilans du depot, ou None s'ils ne sont pas lisibles."""
    path = _cache_path(cik, accession)
    read, sheets = _load(path)
    if read:
        return sheets
    p = provider.get_provider()
    folder = f"Archives/edgar/data/{cik}/{accession.replace('-', '')}"
    try:
        listing = json.loads(await p.fetch(f"{folder}/index.json", host="www", fresh_ttl=provider.TTL_ARCHIVE_DOC))
        names = [i["name"] for i in listing["directory"]["item"]]
    except (json.JSONDecodeError, KeyError, TypeError):
        return None                                   # index illisible : inconnu, rien en cache
    files = cash_flow_labels.locate(names, "_pre.xml"), cash_flow_labels.locate(names, "_lab.xml")
    if None not in files:
        raw = {n: (await raw_files.fetch(folder, n)).encode("utf-8")
               for n in dict.fromkeys(files)}
        return (await off_loop.run(cash_flow_labels.read_both, cik, accession, raw[files[0]], raw[files[1]]))[1]
    store(cik, accession, None)                       # absence (fichier absent ou multiple)
    return None
