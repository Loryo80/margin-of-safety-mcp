"""Chiffre d'affaires prouve par l'identite du compte de resultat (REGISTER "Serveur MCP 0.1.13").

Les balises de CA se contredisent (contrats / total reglemente, ventes de biens seules). Un montant V
n'est retenu que si un depot annuel le prouve : E = V - C, avec E le resultat d'exploitation et C les
charges d'exploitation, a 0,5 % pres (B1). Sans preuve, la valeur de la chaine reste. Un conflit sur une
balise nouvelle ne fait jamais echouer l'emetteur : la valeur d'avant reste.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date
from typing import TYPE_CHECKING

from value_machine.quant import parser_xbrl as px

if TYPE_CHECKING:                       # financials_10y importe ce module
    from value_machine.quant.financials_10y import FinancialYear

PROOF_TOLERANCE = 0.005     # B1 : meme tolerance que H1
CHAIN = "chain"
PROVEN_TOTAL = "proven_total"
GOODS_NET = "goods_net_proven"
MIXED_DEFINITIONS = "mixed_revenue_definitions"     # raison et avertissement : annees corrigees et douteuses

_EBIT = "OperatingIncomeLoss"
_CHARGES = ("OperatingExpenses", "CostsAndExpenses")        # un seul des deux suffit
_DISPOSAL = "GainLossOnDispositionOfAssets1"
_CONTRACT_PREFIX = "RevenueFromContractWithCustomer"
_TOTAL_CANDIDATES = ("Revenues", "RegulatedAndUnregulatedOperatingRevenue")   # B2
_REGULATED = "RegulatedAndUnregulatedOperatingRevenue"                        # B3 point 2
_GOODS, _SERVICES, _GROSS = "SalesRevenueGoodsNet", "SalesRevenueServicesNet", "GrossProfit"
_COSTS = ("CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold")


def _within(a: float, b: float) -> bool:
    """Ecart de a a b au plus 0,5 % de |b|."""
    return abs(a - b) <= PROOF_TOLERANCE * abs(b)


def _in_filing(cf: px.CompanyFacts, tag: str, end: date, accession: str) -> px.Fact | None:
    return px.fact_in_filing(cf, tag, unit="USD", end=end, accession=accession)


def is_proven(cf: px.CompanyFacts, value: float, *, end: date, accession: str) -> bool:
    """B1 : r = E - (V - C) dans UN depot ; prouve si |r| <= 0,5 % de |V|, ou si r est entre 0 et la
    cession d'actifs du meme depot (bornes comprises, signe respecte). Conflit : XbrlError."""
    ebit = _in_filing(cf, _EBIT, end, accession)
    if ebit is None:
        return False
    gain = _in_filing(cf, _DISPOSAL, end, accession)
    for tag in _CHARGES:
        charges = _in_filing(cf, tag, end, accession)
        if charges is None:
            continue
        r = ebit.value - (value - charges.value)
        if abs(r) <= PROOF_TOLERANCE * abs(value):
            return True
        if gain is not None and min(0.0, gain.value) <= r <= max(0.0, gain.value):
            return True
    return False


def _correct(cf: px.CompanyFacts, fact: px.Fact) -> px.Fact | None:
    """B2 : le candidat qui remplace un CA de contrats, ou None. Le fait actuel ne doit pas etre prouve."""
    if not fact.tag.startswith(_CONTRACT_PREFIX):
        return None
    found = [c for tag in _TOTAL_CANDIDATES
             if (c := _in_filing(cf, tag, fact.end, fact.accession)) is not None and c.value > 0]   # nul ou negatif : jamais
    proven = [c for c in found if is_proven(cf, c.value, end=fact.end, accession=fact.accession)]
    if not proven or any(not _within(c.value, proven[0].value) for c in proven):
        return None         # aucun candidat prouve, ou deux candidats prouves et differents
    # le premier candidat prouve qui differe de plus de 0,5 % du fait actuel ; le fait actuel ne doit pas l'etre
    better = next((c for c in proven if not _within(c.value, fact.value)), None)
    if better is None or is_proven(cf, fact.value, end=fact.end, accession=fact.accession):
        return None
    return better


def _is_doubtful(cf: px.CompanyFacts, fact: px.Fact) -> bool:
    """CA de contrats garde sans preuve alors que le meme depot publie, pour le meme exercice, un total
    positif a plus de 0,5 %, ou en conflit. Un conflit dans la preuve n'est pas une preuve."""
    if not fact.tag.startswith(_CONTRACT_PREFIX):
        return False
    try:
        if is_proven(cf, fact.value, end=fact.end, accession=fact.accession):
            return False
    except px.XbrlError as exc:
        if not px.is_conflict(exc):
            raise
    for tag in _TOTAL_CANDIDATES:
        try:
            total = _in_filing(cf, tag, fact.end, fact.accession)
        except px.XbrlError as exc:
            if not px.is_conflict(exc):
                raise
            return True
        if total is not None and total.value > 0 and not _within(total.value, fact.value):
            return True
    return False


def is_mixed(rows: Iterable[FinancialYear]) -> bool:
    """Vrai si ``rows`` (les annees qu'un calcul utilise vraiment, pas plus) contient au moins une annee
    ``proven_total`` et au moins une annee douteuse : le calcul rend alors null."""
    rows = list(rows)
    return any(r.revenue_method == PROVEN_TOTAL for r in rows) and any(r.revenue_doubtful for r in rows)


def _goods_net(cf: px.CompanyFacts, end: date, fact: px.Fact) -> px.Fact | None:
    """B3 point 1 : ventes de biens, si aucun service n'est tague dans le depot et si marge brute + cout
    egale le CA a 0,5 % (premier cout tague)."""
    services = cf.facts.get(("us-gaap", _SERVICES), {})
    if any(f.accession == fact.accession for fl in services.values() for f in fl):
        return None
    gross = _in_filing(cf, _GROSS, end, fact.accession)
    cost = next((c for t in _COSTS if (c := _in_filing(cf, t, end, fact.accession)) is not None), None)
    if gross is None or cost is None or not _within(gross.value + cost.value, fact.value):
        return None
    return fact


def _series(cf: px.CompanyFacts, tag: str, as_of: date | None) -> dict[date, px.Fact]:
    """Un fait annuel par exercice, du plus ancien depot ; conflit sur la balise : aucune annee."""
    try:
        return px.annual_series(cf, tag, unit="USD", policy="first_filed", as_of=as_of)
    except px.XbrlError as exc:
        if not px.is_conflict(exc):
            raise
        return {}


def _near(a: date, b: date) -> bool:
    return abs((a - b).days) < px.ANNUAL_MIN_DAYS


def _new_ends(*series: Mapping[date, px.Fact], chain_ends: Mapping[date, px.Fact]) -> list[date]:
    """Fins d'exercice candidates de B3 : a au moins ANNUAL_MIN_DAYS de toute fin de la chaine."""
    cands = sorted({e for s in series for e in s} - set(chain_ends))
    return [e for e in cands if not any(_near(e, c) for c in chain_ends)]


def resolve(
    cf: px.CompanyFacts, chain_facts: Mapping[date, px.Fact], *, as_of: date | None,
) -> tuple[dict[date, px.Fact], dict[date, str], set[date]]:
    """Faits de CA retenus (tries par date), methode par fin d'exercice et exercices douteux : B2 corrige
    un CA de contrats prouve faux, B3 ajoute les exercices sans CA de chaine."""
    facts: dict[date, px.Fact] = {}
    methods: dict[date, str] = {}
    doubtful: set[date] = set()
    for end, fact in chain_facts.items():
        try:
            better = _correct(cf, fact)
        except px.XbrlError as exc:
            if not px.is_conflict(exc):
                raise
            better = None
        facts[end], methods[end] = (fact, CHAIN) if better is None else (better, PROVEN_TOTAL)
        if better is None and _is_doubtful(cf, fact):
            doubtful.add(end)

    added: dict[date, tuple[px.Fact, str]] = {}
    proven_ends: set[date] = set()      # fins ayant au moins un candidat prouve, ajoutees ou non
    goods, regulated = _series(cf, _GOODS, as_of), _series(cf, _REGULATED, as_of)

    def goods_proven(end: date, fact: px.Fact) -> bool:
        return _goods_net(cf, end, fact) is not None

    def total_proven(end: date, fact: px.Fact) -> bool:
        return is_proven(cf, fact.value, end=end, accession=fact.accession)

    for end in _new_ends(goods, regulated, chain_ends=chain_facts):
        found: list[tuple[px.Fact, str]] = []
        conflict = False
        for series, proven, method in ((goods, goods_proven, GOODS_NET), (regulated, total_proven, PROVEN_TOTAL)):
            fact = series.get(end)
            try:
                if fact is not None and fact.value > 0 and proven(end, fact):
                    found.append((fact, method))
            except px.XbrlError as exc:
                if not px.is_conflict(exc):
                    raise
                conflict = True         # l'autre candidat reste essaye : prouve, il bloque une fin voisine
        if found:
            proven_ends.add(end)
        # un conflit, ou deux candidats prouves et differents : aucune annee ajoutee
        if found and not conflict and all(_within(f.value, found[0][0].value) for f, _ in found):
            added[end] = found[0]
    # deux exercices PROUVES a moins de ANNUAL_MIN_DAYS : meme exercice date deux fois, aucun n'est ajoute
    for end, (fact, method) in added.items():
        if not any(o != end and _near(end, o) for o in proven_ends):
            facts[end], methods[end] = fact, method
    return dict(sorted(facts.items())), dict(sorted(methods.items())), doubtful
