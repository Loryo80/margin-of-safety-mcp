"""Verification d'une citation LLM contre un texte (REGISTER H2.4, points 1-4 ; CLAUDE.md regle 3).

Normalisation identique des deux cotes : NFKC ; guillemets typographiques -> " / ' ;
tirets -> - ; toute suite d'espaces (insecables compris) et de sauts de ligne -> un espace ;
bords retires ; casse ignoree (casefold). Puis : >= 40 caracteres ET >= 6 mots ; aucune
ellipse (``...``, ``[...]``) ; presence exacte et contigue dans le texte normalise.
"""
from __future__ import annotations

import unicodedata

MIN_QUOTE_CHARS = 40
MIN_QUOTE_WORDS = 6

_DOUBLE = "\u201c\u201d\u201e\u201f\u2033\u00ab\u00bb"
_SINGLE = "\u2018\u2019\u201a\u201b\u2032"
_DASHES = "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"
_TRANSLATE = str.maketrans({**{c: '"' for c in _DOUBLE}, **{c: "'" for c in _SINGLE},
                            **{c: "-" for c in _DASHES}})

# Raisons d'echec (statut UNVERIFIED -> citation invalide)
EMPTY = "empty"
TOO_SHORT = "too_short"
TOO_FEW_WORDS = "too_few_words"
ELLIPSIS = "ellipsis"
NOT_FOUND = "not_found"


def normalize(text: str) -> str:
    # Table AVANT NFKC : NFKC ferait du double prime (U+2033) deux primes.
    text = unicodedata.normalize("NFKC", text.translate(_TRANSLATE))
    return " ".join(text.split()).casefold()


def check_quote(quote: str, normalized_haystack: str) -> str | None:
    """None si la citation est valide ; sinon la raison. ``normalized_haystack`` doit
    venir de ``normalize`` (calcule une fois par texte)."""
    q = normalize(quote)
    if not q:
        return EMPTY
    if "..." in q:                    # couvre "[...]" et "\u2026" (NFKC -> "...")
        return ELLIPSIS
    if len(q) < MIN_QUOTE_CHARS:
        return TOO_SHORT
    if len(q.split(" ")) < MIN_QUOTE_WORDS:
        return TOO_FEW_WORDS
    if q not in normalized_haystack:
        return NOT_FOUND
    return None
