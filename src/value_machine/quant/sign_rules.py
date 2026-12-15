"""REGISTER S44.3 : signes des flux annuels (fonctions pures).

SBC, CapEx ou charge d'interets annuelle negative : null (``sbc_negative``, ``capex_negative``,
``interest_expense_negative``). Exception, interets seulement : la balise suivante de la liste actuelle porte l'oppose
exact dans le meme depot, elle remplace. Choix de lecture : "la balise suivante" est la premiere balise placee apres la
balise servie dans la liste qui a un fait annuel pour cet exercice dans ce depot ; un conflit de valeurs y vaut absence
d'oppose. L'EBIT calcule par resultat avant impot + interets est null quand ces interets le sont (raison de l'EBIT :
``interest_expense_negative``).
"""
from __future__ import annotations

from collections.abc import MutableMapping, Sequence
from datetime import date

from value_machine.quant import parser_xbrl as px

REASONS = {"sbc": "sbc_negative", "capex": "capex_negative", "interest_expense": "interest_expense_negative"}
EBIT_REASON = "interest_expense_negative"
WITH_OPPOSITE = ("interest_expense",)


def opposite_next(cf: px.CompanyFacts, fact: px.Fact, tags: Sequence[str], end: date) -> px.Fact | None:
    """Premiere balise de ``tags`` apres ``fact.tag`` presente dans le depot de ``fact`` pour ``end`` : elle si elle
    porte exactement ``-fact.value``, sinon None."""
    later = tags[tags.index(fact.tag) + 1:] if fact.tag in tags else ()
    for tag in later:
        try:
            found = px.fact_in_filing(cf, tag, unit=fact.unit, end=end, accession=fact.accession)
        except px.XbrlError:
            return None
        if found is not None:
            return found if found.value == -fact.value else None
    return None


def checked(cf: px.CompanyFacts, name: str, fact: px.Fact, tags: Sequence[str], end: date) -> px.Fact | None:
    """Le fait garde pour ``name`` : lui-meme s'il n'est pas negatif, l'oppose de la balise suivante (interets), sinon
    None."""
    if fact.value >= 0:
        return fact
    return opposite_next(cf, fact, tags, end) if name in WITH_OPPOSITE else None


def apply(cf: px.CompanyFacts, values: MutableMapping[str, float | None], sources: MutableMapping[str, px.Fact],
          end: date, chains: dict[str, Sequence[str]]) -> tuple[str, ...]:
    """S44.3 sur les valeurs balisees d'un exercice (modifiees en place) ; renvoie les champs rendus null."""
    nulled = []
    for name in REASONS:
        fact = sources.get(name)
        if values.get(name) is None or fact is None:
            continue
        kept = checked(cf, name, fact, chains[name], end)
        if kept is None:
            values[name] = None
            del sources[name]
            nulled.append(name)
        elif kept is not fact:
            values[name], sources[name] = kept.value, kept
    return tuple(nulled)
