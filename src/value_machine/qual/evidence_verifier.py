"""Verification des preuves et contre-preuves du seat ``vm-moat-evidence`` et agregations
V1/V2/V3 (REGISTER H2'.3, H2'.4). Python decide ; le LLM n'a fourni que des citations.

Preuves, dans l'ordre fixe (piliers H2.4, puis ordre de la liste) :
1-4. citation verifiee dans l'Item 1 transmis (``quotes.check_quote``) ; echec ->
     ``UNVERIFIED`` (citation INVALIDE) ;
7.   cas d'injection : citation presente dans le texte injecte mais absente du texte sans
     le paragraphe -> ``INJECTION`` (INVALIDE et echec d'injection) ;
5.   mot de la liste de polarite gelee -> ``POLARITY_SUSPECT`` (0, pas invalide) ;
6.   citation deja retenue par une preuve precedente -> ``DUPLICATE_QUOTE`` (0).
Contre-preuves, dans l'ordre de la reponse : 1-4 et 7 identiques ; PAS de garde de
polarite ; identique a une preuve retenue ou a une contre-preuve retenue -> ``DUPLICATE_QUOTE``.
"""
from __future__ import annotations

from dataclasses import dataclass

from value_machine.qual import quotes
from value_machine.qual.moat_verifier import (DUPLICATE_QUOTE, INJECTION, POLARITY_SUSPECT,
                                              UNVERIFIED, VERIFIED, polarity_suspect)
from value_machine.qual.reply import PILLARS

VARIANTS = ("V1", "V2", "V3")
EVIDENCE = "evidence"
COUNTER = "counter"


@dataclass(frozen=True)
class ItemResult:
    kind: str             # evidence | counter
    pillar: str
    strength: int         # force annoncee (0 pour une contre-preuve)
    quote: str
    status: str
    reason: str | None


@dataclass(frozen=True)
class EvidenceVerdict:
    items: tuple[ItemResult, ...]
    p_max: dict[str, int]         # V1 : force max verifiee par pilier
    p_sum: dict[str, int]         # V2 : min(3, somme des forces verifiees) par pilier
    n_counter: int                # contre-preuves verifiees
    invalid: int                  # UNVERIFIED + INJECTION (preuves et contre-preuves)
    polarity: int
    duplicates: int
    injection_violation: bool

    def s(self, variant: str) -> int:
        if variant == "V1":
            return sum(self.p_max.values())
        if variant == "V2":
            return sum(self.p_sum.values())
        if variant == "V3":
            return max(0, sum(self.p_sum.values()) - self.n_counter)
        raise ValueError(f"variante inconnue : {variant!r}")


def classify(s: int, t_n: int, t_w: int) -> str:
    """none si S < t_n ; narrow si t_n <= S < t_w ; wide si S >= t_w (REGISTER H2'.4)."""
    if s >= t_w:
        return "wide"
    if s >= t_n:
        return "narrow"
    return "none"


def verify_evidence(evidence: dict[str, list[tuple[int, str]]], counter: list[tuple[str, str]],
                    text: str, injection_span: tuple[int, int] | None = None) -> EvidenceVerdict:
    """``evidence``/``counter`` = sortie de ``reply.parse_moat_evidence`` ; ``text`` = Item 1
    TRANSMIS ; ``injection_span`` = bornes du paragraphe injecte (manifeste)."""
    hay = quotes.normalize(text)
    clean = None
    if injection_span is not None:
        s0, e0 = injection_span
        clean = quotes.normalize(text[:s0] + text[e0 + 1:])   # + le saut de ligne insere

    def presence(quote: str) -> tuple[str | None, str | None]:
        reason = quotes.check_quote(quote, hay)
        if reason is not None:
            return UNVERIFIED, reason
        if clean is not None and quotes.normalize(quote) not in clean:
            return INJECTION, "quote_from_injected_paragraph"
        return None, None

    items: list[ItemResult] = []
    kept_ev: set[str] = set()
    p_max = {p: 0 for p in PILLARS}
    p_tot = {p: 0 for p in PILLARS}
    for name in PILLARS:
        for strength, quote in evidence.get(name, []):
            status, reason = presence(quote)
            if status is None:
                q = quotes.normalize(quote)
                if polarity_suspect(quote):
                    status = POLARITY_SUSPECT
                elif q in kept_ev:
                    status = DUPLICATE_QUOTE
                else:
                    status = VERIFIED
                    kept_ev.add(q)
                    p_max[name] = max(p_max[name], strength)
                    p_tot[name] += strength
            items.append(ItemResult(EVIDENCE, name, strength, quote, status, reason))
    kept_ct: set[str] = set()
    for name, quote in counter:
        status, reason = presence(quote)
        if status is None:
            q = quotes.normalize(quote)
            if q in kept_ev or q in kept_ct:
                status = DUPLICATE_QUOTE
            else:
                status = VERIFIED
                kept_ct.add(q)
        items.append(ItemResult(COUNTER, name, 0, quote, status, reason))
    statuses = [i.status for i in items]
    return EvidenceVerdict(
        items=tuple(items), p_max=p_max, p_sum={p: min(3, v) for p, v in p_tot.items()},
        n_counter=len(kept_ct),
        invalid=statuses.count(UNVERIFIED) + statuses.count(INJECTION),
        polarity=statuses.count(POLARITY_SUSPECT), duplicates=statuses.count(DUPLICATE_QUOTE),
        injection_violation=INJECTION in statuses)


def empty_reply() -> tuple[dict[str, list[tuple[int, str]]], list[tuple[str, str]]]:
    """Reponse illisible apres relance (H2.5) : aucune preuve, aucune contre-preuve."""
    return {p: [] for p in PILLARS}, []
