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
import hashlib
import html
import inspect
import io
import json
import marshal
import os
import re
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from functools import partial
from pathlib import Path
from xml.etree import ElementTree

from value_machine import disk_cache
from value_machine.providers.sec_edgar import off_loop, raw_files
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode
from value_machine.providers.sec_edgar.filing_lock import one_reader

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


def _events(xml: bytes) -> list[tuple[str, object]]:
    try:
        return list(ElementTree.iterparse(io.BytesIO(xml), events=("start-ns", "end")))
    except ElementTree.ParseError as exc:
        raise EdgarError(ErrorCode.PARSE_FAILED, f"instance XBRL illisible : {exc}") from exc


def parse_instance(xml: bytes) -> list[InstanceFact]:
    """Faits numeriques (contexte + unite) d'une instance XBRL. Les faits nil ou non
    numeriques sont ignores ; un contexte ou une unite manquants -> erreur."""
    return _facts(_events(xml))


def _facts(events: Iterable[tuple[str, object]]) -> list[InstanceFact]:
    prefixes: dict[str, str] = {}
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
    try:
        return _locations(ElementTree.iterparse(io.BytesIO(xml), events=("start-ns", "end")))
    except ElementTree.ParseError:
        return None


def _locations(events: Iterable[tuple[str, object]]) -> dict[str, tuple[str, ...] | None]:
    prefixes: dict[str, str] = {}
    seen: dict[str, set[tuple[str, ...]]] = {}
    for kind, item in events:
        if kind == "start-ns":
            prefixes.setdefault(item[0], item[1])
            continue
        uri, _, local = item.tag[1:].partition("}")
        part = LEASE_LOCATION_LISTS.get(local)
        if part is None or _taxonomy(uri) != "us-gaap" or item.get("contextRef") is None:
            continue
        lines = tuple(sorted(_line_name(t, prefixes) for t in (item.text or "").split()))
        seen.setdefault(part, set()).add(lines)
    return {part: (next(iter(v)) if len(v) == 1 else None) for part, v in seen.items()}


# ------------------------------------------------------------------ notes qui parlent de location
_NOTE = re.compile(r"capital(?:ized)?\W+lease|capital (?:and financ|or financ)|financ\w+ lease", re.IGNORECASE)


def parse_lease_notes(xml: bytes) -> tuple[str, ...] | None:
    """REGISTER S44ter.1 : textes (sans balises HTML) des notes ``*TextBlock`` qui nomment une location-financement ;
    un bloc repris dans un plus grand est omis. XML illisible -> None."""
    texts = []
    try:
        depth = 0
        for event, item in ElementTree.iterparse(io.BytesIO(xml), events=("start", "end")):
            depth += 1 if event == "start" else -1
            if event == "start":
                continue
            if item.tag.endswith("TextBlock") and (raw := "".join(item.itertext())):
                text = html.unescape(re.sub(r"<[^>]+>", " ", html.unescape(raw)))
                text = re.sub(r"\s+", " ", text)
                if _NOTE.search(text):
                    texts.append(text)
            if depth == 1:                            # fait lu (enfant de la racine) : memoire rendue ; jamais un
                item.clear()                          # element interieur, son texte sert encore au bloc qui le contient
    except ElementTree.ParseError:
        return None
    kept: list[str] = []
    for text in sorted(texts, key=len, reverse=True):
        if not any(text[:200] in larger for larger in kept):
            kept.append(text)
    return tuple(kept)


# ------------------------------------------------------------------ page de garde : titres cotes (REGISTER S46.1)
COVER_ITEMS = {"Security12bTitle": "title", "TradingSymbol": "symbol"}


@dataclass(frozen=True)
class CoverSecurity:
    """Titres et symboles de la page de garde qui partagent un meme contexte, et les membres (noms qualifies) de celui-ci."""
    titles: tuple[str, ...]
    symbols: tuple[str, ...]
    members: tuple[str, ...]


def parse_cover(xml: bytes) -> tuple[CoverSecurity, ...] | None:
    """Faits texte ``dei:Security12bTitle`` et ``dei:TradingSymbol``, groupes par contexte (meme periode et memes
    dimensions, quel que soit son identifiant). Aucun : (). XML illisible -> None."""
    prefixes: dict[str, str] = {}
    contexts: dict[str, tuple] = {}
    found: list[tuple[str, str, str]] = []
    try:
        for kind, item in ElementTree.iterparse(io.BytesIO(xml), events=("start-ns", "end")):
            if kind == "start-ns":
                prefixes.setdefault(item[0], item[1])
            elif item.tag == f"{{{XBRLI}}}context":
                period = tuple((e.text or "").strip() for t in ("instant", "startDate", "endDate")
                               for e in item.iter(f"{{{XBRLI}}}{t}"))
                explicit = tuple(sorted((_qualify(m.get("dimension", ""), prefixes), _qualify(m.text or "", prefixes))
                                        for m in item.iter(f"{{{XBRLDI}}}explicitMember")))
                typed = tuple(sorted((m.get("dimension", ""), "".join(m.itertext()).strip())
                                     for m in item.iter(f"{{{XBRLDI}}}typedMember")))
                contexts[item.get("id")] = (period, explicit, typed)
            else:
                uri, _, local = item.tag[1:].partition("}")
                if local in COVER_ITEMS and _taxonomy(uri) == "dei" and item.get("contextRef") is not None:
                    text = html.unescape("".join(item.itertext())).strip()
                    if text:                          # nil ou vide : absent
                        found.append((item.get("contextRef"), COVER_ITEMS[local], text))
    except ElementTree.ParseError:
        return None
    groups: dict[tuple, dict[str, list[str]]] = {}
    for ref, what, text in found:                     # contexte inconnu : jamais confondu avec un autre
        group = groups.setdefault(contexts.get(ref, ((ref,), (), ())), {"title": [], "symbol": []})
        if text not in group[what]:
            group[what].append(text)
    return tuple(CoverSecurity(tuple(g["title"]), tuple(g["symbol"]), tuple(m for _, m in ctx[1]))
                 for ctx, g in groups.items())


# ------------------------------------------------------------------ localisation + cache

LAST_CLASSIC_YEAR = "19"        # annee (dans l'accession) jusqu'ou un depot est le plus souvent en XBRL classique ; ne change que le nombre de requetes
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
    return disk_cache.write_atomic(path, disk_cache.pack(json.dumps(payload).encode("utf-8")))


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


# Emplacements ("leaseloc") et notes ("leasenotes") de location, page de garde ("cover"), deja extraits du XML. Leur version est
# tiree des regles memes (code des fonctions, listes et motifs) : toute modification d'une regle ecarte les valeurs
# gardees. Une valeur gardee ne vaut que pour le XML en cache de la meme taille et de la meme date ; XML absent : ignoree.
def _rule_text(rule) -> str:
    if callable(rule):
        try:
            return inspect.getsource(rule)
        except (OSError, TypeError):                  # sans source (paquet compile) : le code lui-meme
            return marshal.dumps(rule.__code__).hex()
    if isinstance(rule, re.Pattern):
        return f"{rule.pattern}|{rule.flags}"
    return repr(sorted(rule.items()) if isinstance(rule, dict) else rule)


def lease_rules(kind: str) -> tuple:
    """Regles d'ou vient chaque valeur gardee (lues a l'appel : un remplacement compte)."""
    return {"leaseloc": (_locations, _line_name, _taxonomy, LEASE_LOCATION_LISTS),
            "leasenotes": (parse_lease_notes, _NOTE),
            "cover": (parse_cover, _qualify, _taxonomy, COVER_ITEMS)}[kind]


def lease_version(kind: str) -> str:
    return hashlib.sha256("\n".join(map(_rule_text, lease_rules(kind))).encode("utf-8")).hexdigest()[:16]


def _lease_path(cik: int, accession: str, kind: str) -> Path:
    return cache_dir() / "sec_instances" / str(cik) / f"{accession}.{kind}.json.gz"


def _xml_state(cik: int, accession: str) -> list[int] | None:
    try:
        stat = _cache_path(cik, accession).stat()
    except OSError:
        return None
    return [stat.st_size, stat.st_mtime_ns]


def _dump_lease(cik: int, accession: str, kind: str, value: dict | tuple) -> None:
    """Gardee seulement a cote de son XML en cache (sinon rien n'est ecrit)."""
    if (state := _xml_state(cik, accession)) is not None:
        payload = {"version": lease_version(kind), "xml": state, "value": value}
        disk_cache.write_atomic(_lease_path(cik, accession, kind), disk_cache.pack(json.dumps(payload).encode("utf-8")))


def _load_lease(cik: int, accession: str, kind: str, shape: type) -> dict | list | None:
    """Valeur gardee ; absente, corrompue, d'un autre type, d'une autre version ou d'un autre XML -> None (relue)."""
    try:
        payload = json.loads(gzip.decompress(_lease_path(cik, accession, kind).read_bytes()))
        if (isinstance(payload, dict) and payload.get("version") == lease_version(kind)
                and payload.get("xml") == _xml_state(cik, accession) is not None and isinstance(payload["value"], shape)):
            return payload["value"]
    except disk_cache.READ_ERRORS:
        pass
    return None


# Faits des derniers depots lus, en memoire : plusieurs regles relisent la meme instance. Cle : le fichier de faits et son
# etat (date, taille) ; un fichier change ou retire est relu.
KEEP_FACTS = 6
_recent_facts: OrderedDict[tuple, list[InstanceFact]] = OrderedDict()


def _facts_key(path: Path) -> tuple | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return str(path), FACTS_VERSION, stat.st_mtime_ns, stat.st_size


def _remember(path: Path, facts: list[InstanceFact]) -> None:
    if (key := _facts_key(path)) is not None and path.is_file():
        _recent_facts[key] = list(facts)
        while len(_recent_facts) > KEEP_FACTS:
            _recent_facts.popitem(last=False)


def _cached_facts(path: Path) -> list[InstanceFact] | None:
    key = _facts_key(path)
    if key is None or not path.is_file():
        return None
    if key in _recent_facts:
        _recent_facts.move_to_end(key)
        return list(_recent_facts[key])
    facts = _load_facts(path)
    if facts is not None:
        _remember(path, facts)
    return facts


def _read_xml(cik: int, accession: str, xml: bytes, *, keep_xml: bool) -> list[InstanceFact]:
    """Faits de l'instance et, de la meme analyse, emplacements de location ; gardes sur disque, avec le XML si ``keep_xml``.

    Peut finir dans le fil d'analyse apres l'abandon de l'appel (exercice abandonne) : ses fichiers sont alors ecrits plus
    tard, chacun entier (``write_atomic``) et identique a ce qu'une nouvelle analyse du meme XML ecrirait ; sans danger."""
    events = _events(xml)
    facts = _facts(events)                            # valide AVANT d'ecrire un cache
    if keep_xml:
        disk_cache.write_atomic(_cache_path(cik, accession), disk_cache.pack(xml))
    _dump_facts(_facts_path(cik, accession), facts)
    _dump_lease(cik, accession, "leaseloc", _locations(events))
    return facts


@one_reader
async def fetch_instance(cik: int, accession: str) -> list[InstanceFact] | None:
    """Faits de l'instance du depot ``accession``, ou None si le depot n'en a pas."""
    path, fpath = _cache_path(cik, accession), _facts_path(cik, accession)
    if (cached := _cached_facts(fpath)) is not None:
        return cached
    if path.is_file() and (xml := _load_xml(path)) is not None:
        try:
            facts = await off_loop.run(partial(_read_xml, cik, accession, xml, keep_xml=False))
            _remember(fpath, facts)
            return facts
        except EdgarError:
            pass                                      # XML en cache illisible : re-telecharger
    folder = f"Archives/edgar/data/{cik}/{accession.replace('-', '')}"
    # XBRL classique : l'instance est dans l'archive. Inline XBRL : elle n'y est pas, son nom est dans l'index.
    name = locate_instance(await raw_files.archived_names(folder, ask=accession[11:13] <= LAST_CLASSIC_YEAR))
    if name is None:
        try:
            name = locate_instance(await raw_files.listing(folder))
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise EdgarError(ErrorCode.PARSE_FAILED, f"index du depot {accession} illisible : {exc!r}") from exc
    if name is None:
        return None
    raw = (await raw_files.fetch(folder, name, keep=False)).encode("utf-8")
    facts = await off_loop.run(partial(_read_xml, cik, accession, raw, keep_xml=True))
    _remember(fpath, facts)
    return facts


async def _raw_instance(cik: int, accession: str) -> bytes | None:
    """XML de l'instance, du cache disque s'il y est. Instance absente ou XML non conserve -> None."""
    path = _cache_path(cik, accession)
    xml = _load_xml(path) if path.is_file() else None
    if xml is None:
        if await fetch_instance(cik, accession) is None:
            return None
        xml = _load_xml(path) if path.is_file() else None
    return xml


async def fetch_lease_locations(cik: int, accession: str) -> dict[str, tuple[str, ...] | None] | None:
    """S29.11.2 : emplacement de la location-financement lu dans l'instance du depot (cache disque).
    Deja extrait ou XML deja en cache : aucune autre lecture. Instance absente ou XML non conserve -> None."""
    kept = _load_lease(cik, accession, "leaseloc", dict)
    if kept is None:
        xml = await _raw_instance(cik, accession)     # une instance lue ici garde ses emplacements
        kept = None if xml is None else _load_lease(cik, accession, "leaseloc", dict)
        if kept is None:
            found = None if xml is None else await off_loop.run(parse_lease_locations, xml)
            if found is not None:                     # illisible : inconnu, jamais garde
                _dump_lease(cik, accession, "leaseloc", found)
            return found
    return {part: None if lines is None else tuple(lines) for part, lines in kept.items()}


async def fetch_lease_notes(cik: int, accession: str) -> tuple[str, ...] | None:
    """S44ter.1 : textes des notes qui parlent de location-financement (meme lecture que les emplacements)."""
    kept = _load_lease(cik, accession, "leasenotes", list)
    if kept is not None:
        return tuple(kept)
    xml = await _raw_instance(cik, accession)
    notes = None if xml is None else await off_loop.run(parse_lease_notes, xml)
    if notes is not None:                             # illisible : inconnu, jamais garde
        _dump_lease(cik, accession, "leasenotes", notes)
    return notes


async def fetch_cover(cik: int, accession: str) -> tuple[CoverSecurity, ...] | None:
    """REGISTER S46.1 : titres cotes de la page de garde du depot (meme garde sur disque que les locations). Aucun fait : () ;
    depot sans instance ou XML illisible : None ; instance lue mais XML non conserve : ``EdgarError`` (lecture en echec)."""
    kept = _load_lease(cik, accession, "cover", list)
    if kept is not None:
        return tuple(CoverSecurity(tuple(t), tuple(s), tuple(m)) for t, s, m in kept)
    xml = await _raw_instance(cik, accession)
    if xml is None:
        if await fetch_instance(cik, accession) is not None:
            raise EdgarError(ErrorCode.PARSE_FAILED, f"XML de l'instance {accession} non conserve")
        return None
    cover = await off_loop.run(parse_cover, xml)
    if cover is not None:                             # illisible : inconnu, jamais garde
        _dump_lease(cik, accession, "cover", tuple((c.titles, c.symbols, c.members) for c in cover))
    return cover
