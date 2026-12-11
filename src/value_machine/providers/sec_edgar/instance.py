"""Instance XBRL d'un depot (value-machine) : faits AVEC leurs dimensions.

L'API companyfacts retire les faits dimensionnels (ex. Microsoft : location-financement
ventilee entre "autres passifs courants" et "non courants"). L'instance du depot les
garde. Elle est lue seulement quand une mesure en a besoin.

Efficacite : un depot est immuable (accession) -> cache disque permanent, compresse.
Robustesse : un depot sans instance localisable -> None (jamais une instance devinee) ;
un XML illisible -> EdgarError PARSE_FAILED.
"""
from __future__ import annotations

import gzip
import io
import json
import os
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from xml.etree import ElementTree

from value_machine import disk_cache
from value_machine.providers.sec_edgar import provider
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode

CACHE_ENV = "VALUE_MACHINE_CACHE"
# Version de l'extraction (parse_instance + format du cache de faits). A INCREMENTER a
# toute modification de parse_instance/_qualify/_taxonomy : les faits deja extraits par
# une version anterieure sont alors ignores et re-extraits du XML (resultats
# reproductibles a partir du code et des donnees, pas de l'historique du cache).
FACTS_VERSION = 1
XBRLI = "http://www.xbrl.org/2003/instance"
XBRLDI = "http://xbrl.org/2006/xbrldi"


@dataclass(frozen=True)
class InstanceFact:
    name: str                        # nom local, ex. "FinanceLeaseLiability"
    taxonomy: str                    # "us-gaap", "dei"... ou l'URI pour une extension
    value: float
    unit: str | None                 # "USD", "USD/shares", "shares"...
    start: date | None
    end: date
    dims: tuple[tuple[str, str], ...] = ()   # ((axe, membre), ...) noms qualifies "us-gaap:X"


def _taxonomy(uri: str) -> str:
    for marker, name in (("fasb.org/us-gaap", "us-gaap"), ("fasb.org/srt", "srt"), ("xbrl.sec.gov/dei", "dei")):
        if marker in uri:
            return name
    return uri


def _qualify(qname: str, prefixes: dict[str, str]) -> str:
    prefix, _, local = qname.strip().rpartition(":")
    return f"{_taxonomy(prefixes.get(prefix, prefix))}:{local}"


def parse_instance(xml: bytes) -> list[InstanceFact]:
    """Faits numeriques (contexte + unite) d'une instance XBRL. Les faits nil ou non
    numeriques sont ignores ; un contexte ou une unite manquants -> erreur."""
    prefixes: dict[str, str] = {}
    try:
        events = list(ElementTree.iterparse(io.BytesIO(xml), events=("start-ns", "end")))
    except ElementTree.ParseError as exc:
        raise EdgarError(ErrorCode.PARSE_FAILED, f"instance XBRL illisible : {exc}") from exc
    contexts: dict[str, tuple[date | None, date, tuple]] = {}
    units: dict[str, str] = {}
    candidates = []
    for kind, item in events:
        if kind == "start-ns":
            prefixes.setdefault(item[0], item[1])
            continue
        el = item
        if el.tag == f"{{{XBRLI}}}context":
            inst, start, end = (el.find(f".//{{{XBRLI}}}{t}") for t in ("instant", "startDate", "endDate"))
            dims = tuple(sorted(
                (_qualify(m.get("dimension", ""), prefixes), _qualify(m.text or "", prefixes))
                for m in el.iter(f"{{{XBRLDI}}}explicitMember")
            ))
            try:
                if inst is not None:
                    contexts[el.get("id")] = (None, date.fromisoformat(inst.text.strip()), dims)
                elif end is not None:
                    contexts[el.get("id")] = (date.fromisoformat(start.text.strip()),
                                              date.fromisoformat(end.text.strip()), dims)
            except (AttributeError, ValueError):
                continue                      # periode "forever" ou malformee : pas un fait date
        elif el.tag == f"{{{XBRLI}}}unit":
            measures = [m.text.strip().rpartition(":")[2] for m in el.iter(f"{{{XBRLI}}}measure")]
            div = el.find(f"{{{XBRLI}}}divide")
            units[el.get("id")] = "/".join(measures) if div is not None else (measures[0] if measures else "")
        elif el.get("contextRef") is not None and el.tag.startswith("{"):
            candidates.append(el)
    facts = []
    for el in candidates:
        try:                                  # nil, texte : pas un nombre -> ignore
            value = float((el.text or "").strip())
        except ValueError:
            continue
        ctx = contexts.get(el.get("contextRef"))
        if ctx is None:
            continue                          # contexte "forever"/non date (ignore ci-dessus)
        unit_ref = el.get("unitRef")
        if unit_ref is not None and unit_ref not in units:
            raise EdgarError(ErrorCode.PARSE_FAILED, f"instance XBRL : unite {unit_ref!r} absente")
        uri, _, local = el.tag[1:].partition("}")
        facts.append(InstanceFact(local, _taxonomy(uri), value, units.get(unit_ref), ctx[0], ctx[1], ctx[2]))
    return facts


# ------------------------------------------------------------------ emplacement de la location-financement

# REGISTER 0.1.21, S29.11.2 : lignes du bilan qui contiennent la location-financement.
LEASE_LOCATION_LISTS = {
    "FinanceLeaseLiabilityCurrentStatementOfFinancialPositionExtensibleList": "current",
    "FinanceLeaseLiabilityNoncurrentStatementOfFinancialPositionExtensibleList": "noncurrent",
    "FinanceLeaseLiabilityStatementOfFinancialPositionExtensibleList": "total",
}


def _line_name(token: str, prefixes: dict[str, str]) -> str:
    """``http://fasb.org/us-gaap/2025#DebtCurrent`` ou ``us-gaap:DebtCurrent`` -> ``DebtCurrent`` ;
    un element d'extension -> ``ext:<nom>`` (jamais compte comme une ligne us-gaap)."""
    if "#" in token:
        uri, _, local = token.rpartition("#")
    else:
        prefix, _, local = token.rpartition(":")
        uri = prefixes.get(prefix, prefix)
    return local if _taxonomy(uri) == "us-gaap" else f"ext:{local}"


def parse_lease_locations(xml: bytes) -> dict[str, tuple[str, ...] | None] | None:
    """{"current"|"noncurrent"|"total": lignes nommees} ; une liste dont les contextes divergent -> None.
    XML illisible -> None (aucune correction)."""
    prefixes: dict[str, str] = {}
    seen: dict[str, set[tuple[str, ...]]] = {}
    try:
        for kind, item in ElementTree.iterparse(io.BytesIO(xml), events=("start-ns", "end")):
            if kind == "start-ns":
                prefixes.setdefault(item[0], item[1])
                continue
            uri, _, local = item.tag[1:].partition("}")
            part = LEASE_LOCATION_LISTS.get(local)
            if part is None or _taxonomy(uri) != "us-gaap" or item.get("contextRef") is None:
                continue
            lines = tuple(sorted(_line_name(t, prefixes) for t in (item.text or "").split()))
            seen.setdefault(part, set()).add(lines)
    except ElementTree.ParseError:
        return None
    return {part: (next(iter(v)) if len(v) == 1 else None) for part, v in seen.items()}


# ------------------------------------------------------------------ localisation + cache

_CLASSIC_INSTANCE = re.compile(r"^[a-z0-9][a-z0-9-]*-\d{8}\.xml$", re.IGNORECASE)


def locate_instance(file_names: list[str]) -> str | None:
    """Nom de l'instance dans l'index d'un depot : ``*_htm.xml`` (Inline XBRL, extraite
    par SEC) sinon ``ticker-AAAAMMJJ.xml`` (XBRL classique). Ambigu ou absent -> None."""
    inline = [n for n in file_names if n.lower().endswith("_htm.xml")]
    if len(inline) == 1:
        return inline[0]
    if inline:
        return None
    classic = [n for n in file_names if _CLASSIC_INSTANCE.match(n)]
    return classic[0] if len(classic) == 1 else None


def cache_dir() -> Path:
    return Path(os.environ.get(CACHE_ENV) or Path("data") / "cache")


def _cache_path(cik: int, accession: str) -> Path:
    return cache_dir() / "sec_instances" / str(cik) / f"{accession}.xml.gz"


def _facts_path(cik: int, accession: str) -> Path:
    return cache_dir() / "sec_instances" / str(cik) / f"{accession}.facts.json.gz"


def _dump_facts(path: Path, facts: list[InstanceFact]) -> bool:
    """Best-effort : un cache impossible a ecrire n'arrete jamais l'analyse."""
    rows = [[f.name, f.taxonomy, f.value, f.unit, f.start.isoformat() if f.start else None,
             f.end.isoformat(), [list(d) for d in f.dims]] for f in facts]
    payload = {"version": FACTS_VERSION, "facts": rows}
    return disk_cache.write_atomic(path, gzip.compress(json.dumps(payload).encode("utf-8"), mtime=0))


def _load_facts(path: Path) -> list[InstanceFact] | None:
    """Faits deja extraits (10x plus rapide que reparser le XML). Illisible, corrompu ou
    d'une autre version d'extraction -> None (re-extraction)."""
    try:
        payload = json.loads(gzip.decompress(path.read_bytes()))
        if not isinstance(payload, dict) or payload.get("version") != FACTS_VERSION:
            return None
        return [InstanceFact(n, t, float(v), u, date.fromisoformat(s) if s else None,
                             date.fromisoformat(e), tuple(tuple(d) for d in dims))
                for n, t, v, u, s, e, dims in payload["facts"]]
    except disk_cache.READ_ERRORS:
        return None


def _load_xml(path: Path) -> bytes | None:
    """XML brut en cache ; tronque ou corrompu -> None (re-telechargement)."""
    try:
        return gzip.decompress(path.read_bytes())
    except disk_cache.READ_ERRORS:
        return None


async def fetch_instance(cik: int, accession: str) -> list[InstanceFact] | None:
    """Faits de l'instance du depot ``accession``, ou None si le depot n'en a pas."""
    path, fpath = _cache_path(cik, accession), _facts_path(cik, accession)
    if fpath.is_file() and (cached := _load_facts(fpath)) is not None:
        return cached
    if path.is_file() and (xml := _load_xml(path)) is not None:
        try:
            facts = parse_instance(xml)
        except EdgarError:
            facts = None                              # XML en cache illisible : re-telecharger
        if facts is not None:
            _dump_facts(fpath, facts)
            return facts
    p = provider.get_provider()
    folder = f"Archives/edgar/data/{cik}/{accession.replace('-', '')}"
    try:
        listing = json.loads(await p.fetch(f"{folder}/index.json", host="www",
                                           fresh_ttl=provider.TTL_ARCHIVE_DOC))
        names = [i["name"] for i in listing["directory"]["item"]]
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise EdgarError(ErrorCode.PARSE_FAILED, f"index du depot {accession} illisible : {exc!r}") from exc
    name = locate_instance(names)
    if name is None:
        return None
    raw = (await p.fetch(f"{folder}/{name}", host="www", fresh_ttl=0, store=False)).encode("utf-8")
    facts = parse_instance(raw)                       # valide AVANT d'ecrire le cache
    disk_cache.write_atomic(path, gzip.compress(raw, mtime=0))
    _dump_facts(fpath, facts)
    return facts


async def fetch_lease_locations(cik: int, accession: str) -> dict[str, tuple[str, ...] | None] | None:
    """S29.11.2 : emplacement de la location-financement lu dans l'instance du depot (cache disque).
    XML deja en cache : aucune autre lecture. Instance absente ou XML non conserve -> None."""
    path = _cache_path(cik, accession)
    xml = _load_xml(path) if path.is_file() else None
    if xml is None:
        if await fetch_instance(cik, accession) is None:
            return None
        xml = _load_xml(path) if path.is_file() else None
    return None if xml is None else parse_lease_locations(xml)
