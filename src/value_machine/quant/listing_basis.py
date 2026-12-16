"""Base de cotation (REGISTER S46) : le titre cote sous le ticker est-il un ADS ?

Lu dans les seuls titres de la page de garde du dernier depot annuel (``instance.fetch_cover``). Aucun ratio n'est lu :
un titre ADS relie au ticker laisse la capitalisation inconnue ; une marque sur un autre titre avertit seulement.
Fonctions pures.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from value_machine.providers.sec_edgar.instance import CoverSecurity

ORDINARY, ADS, UNKNOWN = "ordinary", "ads", "unknown"
ADS_LISTING = "ads_listing"                          # raison d'une capitalisation null (S46.2)
POSSIBLE_ADS = "possible_ads_listing"                # avertissement (S46.3)
UNCHECKED = "listing_basis_unchecked"                # avertissement (S46.4)
ADR_MEMBER = "AdrMember"
_ADS_WORDS = re.compile(r"american deposit[ao]ry", re.IGNORECASE)
_ADS_LETTERS = re.compile(r"\b(?:ADS|ADR)s?\b")
_NO_TITLE = frozenset({"", "none", "n/a", "na", "not applicable", "-"})


@dataclass(frozen=True)
class Listing:
    """``basis`` : ``ordinary``, ``ads`` ou ``unknown`` (None : non lu) ; ``possible_ads`` : un titre non relie au ticker
    porte la marque ; ``titled`` : la page de garde a au moins un titre."""
    basis: str | None
    possible_ads: bool = False
    titled: bool = True


def clean(text: str) -> str:
    """Texte simple : NFKC, tirets unifies, caracteres de format retires, blancs reduits."""
    text = re.sub(r"[‐-―−]", "-", unicodedata.normalize("NFKC", text))
    text = "".join(c for c in text if unicodedata.category(c) != "Cf")
    return re.sub(r"\s+", " ", text).strip()


def symbol_key(symbol: str) -> str:
    """Symbole compare sans casse, ``-``, ``.`` ni ``/`` (S46.2)."""
    return re.sub(r"[-./]", "", clean(symbol)).upper()


def judge(cover: Sequence[CoverSecurity] | None, ticker: str) -> Listing:
    """S46.1 a S46.5. Relie au ticker : meme contexte qu'un ``TradingSymbol`` egal au ticker, jamais un titre seulement
    unique. ``ordinary`` : un titre relie et aucune marque sur la page."""
    key = symbol_key(ticker)
    shown = []                                       # (marque, relie) par titre
    for security in cover or ():
        adr = any(m.rpartition(":")[2] == ADR_MEMBER for m in security.members)
        linked = bool(key) and any(symbol_key(s) == key for s in security.symbols)
        for title in map(clean, security.titles):
            if title.lower() not in _NO_TITLE:
                shown.append((adr or bool(_ADS_WORDS.search(title) or _ADS_LETTERS.search(title)), linked))
    if any(marked and linked for marked, linked in shown):
        return Listing(ADS)
    if any(marked for marked, _ in shown):
        return Listing(UNKNOWN, possible_ads=True)
    if any(linked for _, linked in shown):
        return Listing(ORDINARY)
    return Listing(UNKNOWN, titled=bool(shown))
