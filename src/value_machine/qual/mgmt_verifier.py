"""Verification en code des faits management/risques (REGISTER H2.3, H2.4 ; amendement H2-A3).

Un batch = une partie d'UNE section (1A, 7 ou DEF14A). Un fait est retenu seulement si :
sa section declaree est celle du batch (verrou), cette section est autorisee pour sa
categorie, et sa citation passe ``quotes.check_quote`` dans le texte de CE batch. Sinon :
``UNVERIFIED`` = citation invalide. Python compte les faits retenus par categorie ; aucun
score de "qualite du management".
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from value_machine.qual import quotes

ALLOWED_SECTIONS: dict[str, frozenset[str]] = {
    "regulatory_legal": frozenset({"1A", "7"}),
    "technology_disruption": frozenset({"1A", "7"}),
    "capital_intensity": frozenset({"1A", "7"}),
    "concentration": frozenset({"1A", "7"}),
    "leverage_liquidity": frozenset({"1A", "7"}),
    "accounting_auditor": frozenset({"1A", "7"}),
    "governance_control": frozenset({"1A", "DEF14A"}),
    "compensation_alignment": frozenset({"DEF14A"}),
    "related_party": frozenset({"DEF14A"}),
}

VERIFIED = "VERIFIED"
UNVERIFIED = "UNVERIFIED"
WRONG_SECTION = "section_mismatch"          # section declaree != section du batch
SECTION_NOT_ALLOWED = "section_not_allowed"  # section interdite pour la categorie


@dataclass(frozen=True)
class FactResult:
    category: str
    section: str
    quote: str
    status: str
    reason: str | None


@dataclass(frozen=True)
class MgmtVerdict:
    facts: list[FactResult]
    verified_by_category: dict[str, int]
    invalid: int


def verify_mgmt(facts: list[tuple[str, str, str]], batch_section: str, text: str) -> MgmtVerdict:
    hay = quotes.normalize(text)
    out = []
    for category, section, quote in facts:
        if section != batch_section:
            reason = WRONG_SECTION
        elif section not in ALLOWED_SECTIONS[category]:
            reason = SECTION_NOT_ALLOWED
        else:
            reason = quotes.check_quote(quote, hay)
        out.append(FactResult(category, section, quote,
                              VERIFIED if reason is None else UNVERIFIED, reason))
    counts = Counter(f.category for f in out if f.status == VERIFIED)
    return MgmtVerdict(facts=out, verified_by_category=dict(counts),
                       invalid=sum(f.status == UNVERIFIED for f in out))
