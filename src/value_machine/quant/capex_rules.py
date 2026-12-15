"""REGISTER S44.2 : CapEx relue sur les lignes d'investissement du tableau des flux du depot de la valeur (remplace S43.4 et
S43bis.2), apres la relecture S22/S23 (``capex_structure``).

1. Lignes d'investissement : feuilles du total d'investissement dans la structure de calcul d'un role reconnu comme
   tableau des flux, valeurs de l'instance, libelles imprimes. Le tableau "boucle" si la somme des lignes egale le total a
   0,01 % + 0,5 $ pres.
2. Ligne de CapEx : ``capex_structure.line_class`` dit ``capex``, sauf nom ``NAME_EXCLUDED`` ou libelle ``ADVANCE`` ou
   ``NOT_CAPEX_LABEL`` ; ces deux filtres de libelle retirent aussi une ligne douteuse.
3. Balise principale sous les flux d'investissement : une ligne douteuse, mixte ou en conflit, au nom ``CAPEX_LINES`` et
   plus grande que la valeur servie : null ; sinon principale + autres lignes de CapEx (principale exclue si son libelle
   est une acquisition).
4. Balise principale absente des flux d'investissement : somme des lignes de CapEx si le tableau boucle et sans ligne
   douteuse du point 3, sinon null ; aucune ligne de CapEx : inchange.
5. Changement sur un tableau qui ne boucle pas : null. Fichier illisible ou total absent : inchange.

Module pur : aucune lecture ici ; ``decide`` rend None quand la valeur servie ne change pas.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date

from value_machine.quant import capex_structure as cs
from value_machine.quant import cash_flow_structure as cfs

NAME_EXCLUDED = re.compile(r"Intangible|Business|Securit|Investment|Acquisition", re.IGNORECASE)
ADVANCE = re.compile(r"deposit|advance|prepa(id|y)", re.IGNORECASE)
NOT_CAPEX_LABEL = re.compile(
    r"\bleases?\b|\brental|insurance|\bpayables?\b|\baccru|\binterest\b|held for (lease|sale)|unpaid|non-?cash",
    re.IGNORECASE)
UNCLEAR_KINDS = ("doubtful", "mixed", "conflict")
CAPEX_LINE_UNCLEAR = "capex_line_unclear"
METHOD_TAGGED_PLUS = "tagged_plus_cash_flow_lines"       # principale + autres lignes de CapEx du tableau
METHOD_LINES = "cash_flow_lines"                         # lignes de CapEx du tableau, sans la principale
METHODS = (METHOD_TAGGED_PLUS, METHOD_LINES)

Labels = Mapping[str, tuple[str, ...]]


@dataclass(frozen=True)
class Statement:
    lines: tuple[tuple[str, float], ...]      # feuilles du total d'investissement (nom qualifie, valeur ponderee)
    tied: bool                                # somme des lignes = total (S44.2.1)
    under: frozenset[str]                     # elements places sous le total d'investissement


@dataclass(frozen=True)
class Decision:
    value: float | None                       # None : null ``CAPEX_LINE_UNCLEAR``
    method: str | None = None
    lines: tuple[tuple[str, float], ...] = ()  # lignes comptees (nom qualifie, montant paye)


def investing(roles, facts, end: date) -> Statement | None:
    """Lignes d'investissement de l'exercice clos a ``end`` ; None : aucun role du tableau des flux avec un total
    d'investissement publie et des lignes lisibles (fichier illisible ou total absent : regle inchangee).
    Plusieurs roles lisibles : le premier qui boucle, sinon le premier."""
    year = cs._year_facts(facts, end)
    found: list[Statement] = []
    under = frozenset(cfs.under(roles, cfs.INVESTING_TOTALS))
    for role in roles or ():
        if not cfs.is_cash_flow_role(role.uri):
            continue
        for total_name in cs.TOTALS:
            if not any(a.parent == total_name for a in role.arcs):
                continue
            try:
                total = cs.bs.fact_value(year, total_name)
                lines = tuple((n, w * (cs.bs.fact_value(year, n) or 0.0)) for n, w in cs.bs.leaves(role, total_name))
            except cs.bs.Unknown:
                continue
            if total is None:
                continue
            tied = abs(sum(v for _, v in lines) - total) <= cs.TOLERANCE * abs(total) + cs.EXACT
            found.append(Statement(lines, tied, under))
    if not found:
        return None
    return next((s for s in found if s.tied), found[0])


def kind(qname: str, labels: Labels, *, drilling: bool = False) -> str:
    """Classe S44.2.2 d'une sortie d'argent : celle de ``line_class``, sauf ``excluded`` (nom ou libelle filtre)."""
    k = cs.line_class(qname, labels, drilling=drilling)
    if k == "capex" and NAME_EXCLUDED.search(qname.rpartition(":")[2]):
        return "excluded"
    if k in ("capex", "doubtful"):
        texts = labels.get(qname) or ()
        if any(ADVANCE.search(t) or NOT_CAPEX_LABEL.search(t) for t in texts):
            return "excluded"
    return k


def _is_capex_line_name(qname: str) -> bool:
    prefix, _, local = qname.partition(":")
    return prefix == cfs.US_GAAP and local in cs.CAPEX_LINES


def decide(main: str, served: float, roles, facts, end: date, labels: Labels) -> Decision | None:
    """S44.2 pour une CapEx de balise ``main`` (nom qualifie) valant ``served``. None : inchangee."""
    st = investing(roles, facts, end)
    if st is None:
        return None
    paid = {}
    for name, value in st.lines:
        if value < 0:
            paid[name] = paid.get(name, 0.0) - value
    drilling = cs.DRILLING in paid
    kinds = {name: kind(name, labels, drilling=drilling) for name in paid}
    related = {main} | cfs.descendants(roles, {main}) | {q for q in paid if main in cfs.descendants(roles, {q})}
    others = [(q, a) for q, a in paid.items() if q not in related and kinds[q] == "capex"]
    unclear = any(q not in related and kinds[q] in UNCLEAR_KINDS and _is_capex_line_name(q) and a > served
                  for q, a in paid.items())
    if main in st.under:                                                     # point 3
        if unclear:
            return Decision(None)
        kept = cs.label_class(labels.get(main)) != "acquisition"
        lines = ((main, served),) if kept else ()
        lines = (*lines, *others)
        if not others:
            return None                         # rien a ajouter ; principale seule exclue : inchangee (comme le point 4)
        method = METHOD_TAGGED_PLUS if kept else METHOD_LINES
    else:                                                                    # point 4
        if not others:
            return None
        if unclear or not st.tied:
            return Decision(None)
        lines, method = tuple(others), METHOD_LINES
    value = sum(a for _, a in lines)
    if abs(value - served) <= cs.EXACT:
        return None
    if not st.tied:                                                          # point 5
        return Decision(None)
    return Decision(value, method, lines)
