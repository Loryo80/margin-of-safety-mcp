"""Fichiers d'un depot lus pour les regles de dette (REGISTER S44.1, S44 bis), et lignes de dette de son bilan.

``DebtFiling`` porte les fichiers deja lus. Un calcul qui a besoin d'un fichier non lu leve ``Unread(kind)`` :
l'appelant (``pipeline.apply_debt_rules``) le lit et rejoue. Un fichier que rien ne demande n'est donc jamais lu.
``None`` = lu, illisible ou absent. ``cf`` peut etre la vue d'un 10-Q : rien ici ne depend du formulaire.
"""
from __future__ import annotations

import dataclasses
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import Any

from value_machine.quant import normalizer as nz
from value_machine.quant import parser_xbrl as px

SAME_AMOUNT = 0.001                # "egal" : a 0,1 % pres (S44.1)
NOT_A_DEBT_LINE = re.compile(r"Equity|Capitalization")                          # totaux de capitaux
LEASE_NAME = re.compile(r"(?:Finance|Capital)(?:ized)?Leases?", re.IGNORECASE)
DEBT_WORD = re.compile(r"Debt|Borrow|Notes|Loans", re.IGNORECASE)

# ------------------------------------------------------------------ constantes gelees (S44bis.1)
NOTE_REFERENCE = re.compile(r"\((?:see )?notes?\b[^)]*\)", re.IGNORECASE)
LABEL_IN = re.compile(
    r"\bdebt\b|\bborrowings?\b|\bloans?\b|\bnotes?\b(?=.*\bpayable\b)"
    r"|\b(?:senior|convertible|subordinated|promissory|secured|unsecured|term|demand|exchangeable) notes?\b"
    r"|\bdebentures?\b|\bcredit facilit|\blines? of credit\b|\bcommercial paper\b|\bmortgages?\b|\bindebtedness\b",
    re.IGNORECASE)
LABEL_OUT = re.compile(
    r"issuance cost|\binterest payable\b|^accrued\b|\baccounts? payable\b|\btrade\b|\bleases?\b|\bequity\b"
    r"|\bwarrants?\b|\bderivative|\breceivable|\bservicing\b|\bguarant|\bdeposits?\b|\bconversion\b|\bembedded\b"
    r"|\bother liabilities\b|^other\b|\bobligations?\b", re.IGNORECASE)
NAME_OUT = re.compile(r"Equity|Capitalization|Lease|RedeemableNoncontrolling|Derivative|Warrant|Receivable|Deposit",
                      re.IGNORECASE)


# ------------------------------------------------------------------ fichiers du depot
class Unread(Exception):
    """Un calcul a besoin du fichier ``kind``, pas encore lu."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


UNREAD: Any = object()


@dataclass(frozen=True)
class DebtFiling:
    """Fichiers du depot de la dette, a la cloture ``end`` ; un champ ``UNREAD`` leve ``Unread`` des qu'il sert."""
    cf: px.CompanyFacts
    end: date
    roles: Any = UNREAD                  # structure de calcul
    presentation: Any = UNREAD           # role -> noms presentes
    facts: Any = UNREAD                  # faits de l'instance
    locations: Any = UNREAD              # listes d'emplacement de la location-financement
    labels: Any = UNREAD                 # role de bilan -> nom -> libelles imprimes
    notes: Any = UNREAD                  # textes des notes qui parlent de location
    annual: bool = True                  # 10-K (S44ter.1 ne s'applique pas a un 10-Q)

    def read(self, kind: str) -> Any:
        value = getattr(self, kind)
        if value is UNREAD:
            raise Unread(kind)
        return value

    def amount(self, tag: str, accession: str) -> float | None:
        """Valeur us-gaap de ``tag`` dans le depot ; absente ou en conflit : None."""
        return nz._in_filing(self.cf, tag, self.end, accession)[0]

    def sheet_labels(self) -> dict[str, tuple[str, ...]] | None:
        """Libelles imprimes du bilan ; None : illisibles, ou bilan non unique dans la presentation."""
        labels = self.read("labels")
        return next(iter(labels.values())) if labels and len(labels) == 1 else None


# ------------------------------------------------------------------ lignes de dette du bilan
def lease_only(name: str) -> bool:
    """Ligne de location-financement pure : aucun mot de dette dans le nom."""
    return bool(LEASE_NAME.search(name)) and not DEBT_WORD.search(name)


def debt_name(qname: str) -> bool:
    """Nom d'une ligne de dette, sans totaux de capitaux ni lignes de location pures."""
    name = nz._local(qname)
    return nz.is_debt_line_name(name) and not NOT_A_DEBT_LINE.search(name) and not lease_only(name)


def plain(texts: Iterable[str]) -> list[str]:
    """Libelles sans leurs renvois de note."""
    return [NOTE_REFERENCE.sub("", t) for t in texts]


def debt_label(qname: str, texts: Iterable[str]) -> bool:
    """S44bis.1 : tous les libelles imprimes disent une dette, et le nom ne dit pas autre chose."""
    shown = plain(texts)
    return (bool(shown) and not NAME_OUT.search(nz._local(qname))
            and all(LABEL_IN.search(t) and not LABEL_OUT.search(t) for t in shown))


def sheet_line_names(f: DebtFiling) -> set[str]:
    """Lignes de dette du bilan unique, directement sous un total de passif : au nom (S42.3 C), sinon au libelle."""
    under = {a.child for a in nz._balance_sheet_arcs(f.read("roles")) if a.parent in nz.LIABILITY_TOTALS}
    named = {q for q in under if debt_name(q)}
    labels = f.sheet_labels() if under - named else None
    return named | {q for q in under - named if debt_label(q, (labels or {}).get(q, ()))}


# ------------------------------------------------------------------ outils communs aux regles
def q_name(tag: str) -> str:
    return f"us-gaap:{tag}"


def close(a: float | None, b: float | None, tolerance: float) -> bool:
    return a is not None and b is not None and abs(a - b) <= tolerance * max(abs(a), abs(b))


def same(a: float | None, b: float | None) -> bool:
    """"Egal" : deux montants non nuls a 0,1 % pres."""
    return bool(a) and bool(b) and close(a, b, SAME_AMOUNT)


def printed(f: DebtFiling, tag: str) -> bool | None:
    """Ligne du bilan unique : enfant dans la structure de calcul, ou element de la presentation. None : illisible."""
    if any(a.child == q_name(tag) for a in nz._balance_sheet_arcs(f.read("roles"))):
        return True
    presentation = f.read("presentation")
    if not nz.single_balance_sheet_presentation(presentation):
        return None
    return nz.on_balance_sheet(presentation, q_name(tag))


def null(debt: nz.DebtResult, reason: str) -> nz.DebtResult:
    return nz.DebtResult(None, reason, debt.accession, debt.filed)


def with_components(debt: nz.DebtResult, components: Iterable[tuple[str, float]], **changes) -> nz.DebtResult:
    comps = tuple(components)
    return dataclasses.replace(debt, value=sum(v for _, v in comps), components=comps, **changes)


def value_key(qname: str) -> tuple[bool, str]:
    """L'instance ne garde pas le prefixe d'une balise propre a la societe."""
    return qname.startswith("us-gaap:"), nz._local(qname)


def sheet_values(f: DebtFiling) -> dict[tuple[bool, str], set[float]] | None:
    """Valeurs non dimensionnees, USD, a la cloture, par (us-gaap ?, nom) ; None : instance illisible."""
    facts = f.read("facts")
    if facts is None:
        return None
    out: dict[tuple[bool, str], set[float]] = {}
    for x in facts:
        if x.end == f.end and x.start is None and not x.dims and x.unit == "USD":
            out.setdefault((x.taxonomy == "us-gaap", x.name), set()).add(x.value)
    return out
