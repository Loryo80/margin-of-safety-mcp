"""Decoupage des sections d'un 10-K (Item 1, 1A, 7) et texte d'un DEF 14A (REGISTER H2.1).

Pur : texte en entree (``parsers.html_to_text``), bornes en sortie. Le LLM ne decoupe
jamais. Regle gelee : section = du titre de l'item au titre suivant ; parmi plusieurs
debuts (table des matieres, renvois), la plus longue paire debut/fin qui est de la
prose ; < MIN_SECTION_CHARS -> None (``section_too_short``), jamais un decoupage devine.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from value_machine.providers.sec_edgar.parsers import _D, _prose_share

# Toute modification d'un motif ou d'une garde incremente cette version : elle entre
# dans le manifeste et dans la cle du cache disque des sections.
CUTTER_VERSION = 1
MIN_SECTION_CHARS = 2000          # REGISTER H2.1
MIN_PROSE_SHARE = 0.5             # amendement H2-A1 (avant tout run LLM)

_F = re.IGNORECASE | re.MULTILINE

ITEM_SPECS: dict[str, dict] = {
    "1": {
        "label": "Item 1. Business",
        "start": re.compile(
            rf"^items?\s*1\s*(?:and\s*2\s*)?{_D}\s*(?:description\s+of\s+)?business\b", _F),
        "end": re.compile(
            rf"^item\s*(?:1a\s*{_D}\s*risk\s+factors|1b\s*{_D}\s*unresolved"
            rf"|1c\s*{_D}\s*cybersecurity|2\s*{_D}\s*properties)\b", _F),
    },
    "1A": {
        "label": "Item 1A. Risk Factors",
        "start": re.compile(rf"^item\s*1a\s*{_D}\s*risk\s+factors\b", _F),
        "end": re.compile(
            rf"^item\s*(?:1b\s*{_D}\s*unresolved|1c\s*{_D}\s*cybersecurity"
            rf"|2\s*{_D}\s*properties)\b", _F),
    },
    "7": {
        "label": "Item 7. MD&A",
        "start": re.compile(
            rf"^item\s*7\s*{_D}\s*management\W{{0,2}}s?\s+discussion\b", _F),
        "end": re.compile(
            rf"^item\s*(?:7a\s*{_D}\s*quantitative|8\s*{_D}\s*financial\s+statements)\b", _F),
    },
}


@dataclass(frozen=True)
class Cut:
    section: str          # "1", "1A", "7", "DEF14A"
    label: str
    start: int | None     # bornes dans le texte du document (caracteres)
    end: int | None
    text: str | None
    reason: str | None    # None si trouve ; sinon headings_not_found / section_too_short / ...


def cut_item(doc_text: str, item: str) -> Cut:
    spec = ITEM_SPECS[item]
    starts = [m.start() for m in spec["start"].finditer(doc_text)]
    ends = [m.start() for m in spec["end"].finditer(doc_text)]
    pairs = []
    for s in starts:
        e = next((e for e in ends if e > s), None)
        if e is not None:
            pairs.append((s, e))
    pairs.sort(key=lambda p: p[1] - p[0], reverse=True)
    if not pairs:
        return Cut(item, spec["label"], None, None, None, "headings_not_found")
    reason = None
    for s, e in pairs:
        span = doc_text[s:e].strip()
        if len(span) < MIN_SECTION_CHARS:
            reason = reason or "section_too_short"
            continue
        if _prose_share(span) < MIN_PROSE_SHARE:
            reason = "cross_reference_index"
            continue
        return Cut(item, spec["label"], s, e, span, None)
    return Cut(item, spec["label"], None, None, None, reason)


def whole_proxy(doc_text: str) -> Cut:
    """DEF 14A : document principal entier (REGISTER H2.1), garde de longueur seule."""
    text = doc_text.strip()
    if len(text) < MIN_SECTION_CHARS:
        return Cut("DEF14A", "DEF 14A", None, None, None, "section_too_short")
    return Cut("DEF14A", "DEF 14A", 0, len(doc_text), text, None)
