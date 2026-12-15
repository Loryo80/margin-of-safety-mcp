"""Tableau des flux lu dans la structure de calcul du depot (REGISTER S43.2 et S44.2, serveur MCP 0.1.31).

S43.2 : remuneration en actions (SBC) lue sur l'element que le tableau des flux place sous les flux d'exploitation,
quand la balise de la liste (``financials_10y.CONCEPTS["sbc"]``) n'est pas dans cette structure (HCKT : la balise us-gaap
est une ligne de la reconciliation de segment, la ligne du tableau porte une balise propre a la societe).
S44.2 (``capex_rules``, remplace S43.4) : lignes d'investissement du meme tableau.

Role reconnu comme tableau des flux (METHODOLOGY 3.4 bis, sur le modele de S42.3ter.2.4) : dernier segment de l'URI du
role, en minuscules, lettres seules ; contient ``cashflow`` ; ne contient aucun de ``CASH_FLOW_EXCLUDED``. Module pur :
aucun reseau ; ``None`` = regle actuelle inchangee.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

US_GAAP = "us-gaap"
CASH_FLOW_ROLE = re.compile(r"cashflow")
CASH_FLOW_EXCLUDED = re.compile(r"parenthetical|detail|polic|table|disclosure|schedule|narrative|supplement|hedg")
OPERATING_TOTALS = tuple(f"{US_GAAP}:NetCashProvidedByUsedInOperatingActivities{s}" for s in ("", "ContinuingOperations"))
INVESTING_TOTALS = tuple(f"{US_GAAP}:NetCashProvidedByUsedInInvestingActivities{s}" for s in ("", "ContinuingOperations"))
# S43.2 : nom local, sans casse, balise propre a la societe comprise
SBC_NAME = re.compile(r"ShareBasedCompensation|StockBasedCompensation|StockCompensation|ShareBasedPayment", re.IGNORECASE)
# S43ter.2 : un nom de SBC qui contient l'un de ces mots n'est pas la charge (impot, retenue, dividende, emission, paiement)
SBC_EXCLUDED = re.compile(r"Tax|Withholding|Dividend|StockIssued|Payments|Excess", re.IGNORECASE)
YEAR_DAYS = (340, 380)                               # exercice de 52/53 semaines (comme capex_structure)
SBC_METHOD = "cash_flow_structure"


@dataclass(frozen=True)
class Sbc:
    value: float
    lines: tuple[tuple[str, float], ...]             # (nom qualifie, valeur de l'instance)


def is_cash_flow_role(uri: str) -> bool:
    """Role du tableau des flux lui-meme, pas une note, un detail, une politique ou un tableau annexe."""
    name = re.sub(r"[^a-z]", "", uri.rstrip("/").rpartition("/")[2].lower())
    return bool(CASH_FLOW_ROLE.search(name)) and not CASH_FLOW_EXCLUDED.search(name)


def _children(roles, *, cash_flow_only: bool) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for r in roles or ():
        if cash_flow_only and not is_cash_flow_role(r.uri):
            continue
        for a in r.arcs:
            if not a.prohibited:
                out.setdefault(a.parent, set()).add(a.child)
    return out


def _below(children: dict[str, set[str]], roots) -> set[str]:
    out: set[str] = set()
    frontier = set(roots)
    while frontier:
        frontier = {c for p in frontier for c in children.get(p, ())} - out
        out |= frontier
    return out


def descendants(roles, roots) -> set[str]:
    """Descendants de ``roots`` dans TOUS les roles du depot (arcs non interdits)."""
    return _below(_children(roles, cash_flow_only=False), roots)


def under(roles, totals) -> set[str]:
    """Elements places sous l'un des ``totals`` dans les roles reconnus comme tableau des flux (arcs non interdits)."""
    return _below(_children(roles, cash_flow_only=True), totals)


def in_cash_flow_structure(roles, qname: str) -> bool:
    """``qname`` figure (parent ou enfant d'un arc non interdit) dans un role reconnu comme tableau des flux."""
    return any(qname in (a.parent, a.child) for r in roles or () if is_cash_flow_role(r.uri) for a in r.arcs
               if not a.prohibited)


def is_sbc_name(local: str) -> bool:
    """S43.2 precise par S43ter.2 : nom de SBC sans aucun mot exclu."""
    return bool(SBC_NAME.search(local)) and not SBC_EXCLUDED.search(local)


def _added(roles, qname: str) -> bool:
    """S43ter.2 : tout arc non interdit qui relie ``qname`` a son parent, dans les roles du tableau des flux, a un poids
    strictement positif."""
    weights = [a.weight for r in roles or () if is_cash_flow_role(r.uri) for a in r.arcs
               if a.child == qname and not a.prohibited]
    return bool(weights) and all(w is not None and w > 0 for w in weights)


def sbc_candidates(roles, list_qname: str) -> tuple[str, ...]:
    """S43.2 et S43ter.2 : elements au nom de SBC (mots exclus ecartes, arc vers le parent de poids positif) sous les
    flux d'exploitation, sauf un element descendant d'un autre retenu (meme sans fait de l'exercice, S43ter.3.1) ;
    () si la balise de la liste (``list_qname``) est dans la structure du tableau des flux (regle actuelle inchangee)."""
    if in_cash_flow_structure(roles, list_qname):
        return ()
    found = sorted(q for q in under(roles, OPERATING_TOTALS) if is_sbc_name(q.rpartition(":")[2]) and _added(roles, q))
    return tuple(q for q in found if q not in descendants(roles, set(found) - {q}))


def _year_value(facts, qname: str, end: date) -> tuple[float | None, bool]:
    """(valeur, lisible) de ``qname`` dans l'instance : contexte sans dimension, USD, exercice clos a ``end``.
    Deux valeurs differentes : illisible."""
    prefix, _, local = qname.partition(":")
    values = {f.value for f in facts if f.name == local and (f.taxonomy == US_GAAP) == (prefix == US_GAAP)
              and f.end == end and f.start is not None and not f.dims and f.unit == "USD"
              and YEAR_DAYS[0] <= (f.end - f.start).days <= YEAR_DAYS[1]}
    if len(values) > 1:
        return None, False
    return (values.pop() if values else None), True


def sbc_from_instance(candidates, facts, end: date) -> Sbc | None:
    """S43.2 : somme des valeurs de l'instance des ``candidates`` ; un element sans fait de l'exercice n'est pas compte.
    Instance absente, deux valeurs pour un element, ou aucun element avec une valeur : None (regle inchangee)."""
    if facts is None or not candidates:
        return None
    lines = []
    for qname in candidates:
        value, readable = _year_value(facts, qname, end)
        if not readable:
            return None
        if value is not None:
            lines.append((qname, value))
    if not lines:
        return None
    return Sbc(sum(v for _, v in lines), tuple(lines))

