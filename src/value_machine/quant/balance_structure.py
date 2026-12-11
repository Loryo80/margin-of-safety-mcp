"""Titres courants lus dans la structure de calcul du bilan (REGISTER, serveur MCP 0.1.15, S3 a S6, S11, S12, S15).

Le depot publie quelles lignes s'additionnent pour former l'actif courant. Si leur somme redonne le total
et contient la tresorerie deja lue, chaque ligne non nulle doit etre reconnue : titres (liste fermee) ou
neutre. Une ligne douteuse ou inconnue laisse la valeur inconnue : un montant partiel n'est jamais rendu.
Module pur : aucun reseau, aucune lecture de fichier ; roles et arcs sont lus par leurs attributs
(``providers.sec_edgar.calculation.Role`` / ``Arc``). Inconnu = ``Outcome.value is None`` avec sa cause.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from value_machine.quant import financials_10y as f10
from value_machine.quant.normalizer import SECURITIES_NAME

TOLERANCE = 1e-4                       # S4 : 0,01 % du total
EXACT = 0.5                            # S12 : ecart en dollars sous lequel la somme est exacte
MAX_DEPTH, MAX_LINES = 50, 5000        # S12 : structure anormale au-dela
METHOD_READ = "balance_structure"
METHOD_ZERO = "balance_structure_zero"
US_GAAP = "us-gaap"
TOTAL = f"{US_GAAP}:AssetsCurrent"

# S5 : liste fermee, us-gaap, nom exact
SECURITIES_LINES = frozenset({
    "MarketableSecuritiesCurrent", "MarketableSecurities", "MarketableSecuritiesFixedMaturitiesCurrent",
    "MarketableSecuritiesEquitySecuritiesCurrent", "AvailableForSaleSecuritiesCurrent",
    "AvailableForSaleSecurities", "AvailableForSaleSecuritiesDebtSecuritiesCurrent",
    "AvailableForSaleSecuritiesDebtSecurities", "AvailableForSaleSecuritiesEquitySecuritiesCurrent",
    "DebtSecuritiesCurrent", "DebtSecuritiesAvailableForSaleExcludingAccruedInterestCurrent",
    "DebtSecuritiesAvailableForSaleExcludingAccruedInterest", "HeldToMaturitySecuritiesCurrent",
    "HeldToMaturitySecurities", "DebtSecuritiesHeldToMaturityAmortizedCostAfterAllowanceForCreditLossCurrent",
    "TradingSecuritiesCurrent", "TradingSecurities", "EquitySecuritiesFvNiCurrent", "EquitySecuritiesFvNi",
    "ShortTermInvestments", "OtherShortTermInvestments", "Investments",
})
# S11.2 : neutres ; balises us-gaap de la voie "cash", total avec parts bloquees, fonds de tiers, prefixes us-gaap
CASH_TAGS = frozenset(f10.CONCEPTS["cash"][0])
CASH_WITH_RESTRICTED = "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"
THIRD_PARTY = re.compile(r"HeldForClients|HeldForCustomers|CustomerCollateral", re.IGNORECASE)
NEUTRAL_PREFIXES = (
    "Derivative", "AccountsReceivable", "AccountsNotes", "NotesReceivable", "NotesAndLoansReceivable",
    "LoansReceivable", "LoansAndLeasesReceivable", "FinancingReceivable", "NetInvestmentInLease",
    "CapitalLeases", "SalesTypeLease", "DirectFinancingLease",
)
# S11.3 : douteux, avant S11.4 ; "Billed" et "Billing" ne sont pas des bons du Tresor ("Bill")
DOUBTFUL = re.compile(
    r"Securit|Invest|Marketable|Treasur|Paper|MoneyMarket|Certificate|Deposit|Bond|Fund|Bill(?!ed|ing)|"
    r"Obligation|Placement|Instrument|Equit|Debenture|Loan|Cash|Financial|Escrow|Trust", re.IGNORECASE)
# S11.4 : neutres par un mot ("Derviative" : faute de frappe de NextEra, 2016-2017)
RECOGNIZED = re.compile(
    r"Receivable|Inventor|Prepaid|Prepayment|OtherAssets|OtherCurrentAssets|Regulatory|Derivative|Derviative|"
    r"HeldForSale|DisposalGroup|DiscontinuedOperation|Tax|ContractWithCustomer|ContractAsset|Cost|DueFrom|"
    r"Unbilled|Supplies|Materials|Stockpile|Deferred|Advance|Expense|Fuel|Merchandise|FinishedGoods|"
    r"WorkInProc|Incentive|Allowances", re.IGNORECASE)
CURRENT_SUFFIXES = ("Current", "ShortTermInvestments")     # S6 : fait de titres courants hors des lignes
# S18 : avertissement sur un zero dont des titres peuvent se cacher dans une ligne "autres" (jamais une valeur)
NOTE_OTHER_LINES = "possibly_in_other_lines"
NOTE_SHARE = 0.03                      # S18.1 (b) : part de l'actif courant
HIDING_LINE = re.compile(r"Prepaid|Prepayment|OtherAssets|OtherCurrentAssets|Advance", re.IGNORECASE)
NOT_A_PLACEMENT = re.compile(
    r"^(Deferred|AccumulatedOther)|Noncurrent|Unrealized|Gross|Maturities|DeferredTax|Equity|Allowance|Supplemental|"
    r"BenefitPlan|Pension", re.IGNORECASE)


@dataclass(frozen=True)
class Outcome:
    value: float | None                              # titres courants ; None = inconnu
    method: str | None                               # METHOD_READ, METHOD_ZERO ou None
    lines: tuple[tuple[str, float], ...] = ()        # lignes de titres lues (nom qualifie, valeur publiee)
    unknown: str | None = None                       # cause de l'inconnu (rapport de mesure seulement)
    note: str | None = None                          # S18 : NOTE_OTHER_LINES sur un zero, sinon None


class Unknown(Exception):
    pass


def _unknown(cause: str) -> Outcome:
    return Outcome(None, None, (), cause)


def _cash_only(local: str) -> bool:
    """S15 : `Cash` present, et aucun autre mot douteux sauf `Escrow`."""
    words = {w.lower() for w in DOUBTFUL.findall(local)}
    return "cash" in words and words <= {"cash", "escrow"}


def classify(qname: str) -> str:
    """'securities', 'neutral', 'doubtful' ou 'unrecognized' (S11 et S15, dans cet ordre) pour une ligne."""
    prefix, _, local = qname.partition(":")
    if prefix == US_GAAP and local in SECURITIES_LINES:
        return "securities"
    if THIRD_PARTY.search(local) or (local.startswith("Restricted") and _cash_only(local)):
        return "neutral"
    if prefix == US_GAAP and (local in CASH_TAGS or local == CASH_WITH_RESTRICTED
                              or local.startswith(NEUTRAL_PREFIXES)):
        return "neutral"
    if DOUBTFUL.search(local):
        return "doubtful"
    return "neutral" if RECOGNIZED.search(local) else "unrecognized"


def _balance(facts, end: date):
    return [f for f in facts if f.start is None and f.end == end and f.unit == "USD" and not f.dims]


def fact_value(balance, qname: str) -> float | None:
    """Valeur d'une ligne (S3) parmi des faits deja filtres (USD, sans dimension, une seule periode) ; sans fait = None."""
    prefix, _, local = qname.partition(":")
    found = {f.value for f in balance if f.name == local and (f.taxonomy == US_GAAP) == (prefix == US_GAAP)}
    if len(found) > 1:
        raise Unknown("duplicate_fact")
    return found.pop() if found else None


def leaves(role, total: str = TOTAL) -> list[tuple[str, float]]:
    """Lignes finales sous ``total`` (l'actif courant), avec le produit des poids (S3)."""
    if any(a.prohibited or a.weight is None for a in role.arcs):
        raise Unknown("broken_arc")
    tree: dict[str, list] = {}
    for a in role.arcs:
        tree.setdefault(a.parent, []).append(a)
    opened = -1                                                             # le total ne compte pas

    def walk(name: str, weight: float, path: tuple[str, ...]) -> list[tuple[str, float]]:
        nonlocal opened
        opened += 1
        if name in path:
            raise Unknown("cycle")
        if len(path) > MAX_DEPTH or opened > MAX_LINES:
            raise Unknown("abnormal_structure")                             # S12
        if name not in tree:
            return [(name, weight)]
        return [leaf for a in tree[name] for leaf in walk(a.child, weight * a.weight, (*path, name))]

    return walk(total, 1.0, ())


def _role_securities(role, balance, total: float, cash_tag: str, cash_value: float):
    lines = [(name, weight, fact_value(balance, name)) for name, weight in leaves(role)]
    gap = abs(sum(w * (v or 0.0) for _, w, v in lines) - total)
    if gap > TOLERANCE * abs(total):
        raise Unknown("sum_mismatch")                                      # S4
    if not any(n == f"{US_GAAP}:{cash_tag}" and v == cash_value for n, _, v in lines):
        raise Unknown("cash_line_missing")                                 # S4
    if gap >= EXACT and any(v is None and classify(n) != "neutral" for n, _, v in lines):
        raise Unknown("line_without_fact")                                 # S12
    kinds = [(n, w, v, classify(n)) for n, w, v in lines if v]
    found = {k for *_, k in kinds}
    if "doubtful" in found:
        raise Unknown("doubtful_line")                                     # S11.3
    if "unrecognized" in found:
        raise Unknown("unrecognized_line")                                 # S11.5
    read = [(n, w, v) for n, w, v, k in kinds if k == "securities"]
    return sum(w * v for _, w, v in read), tuple((n, v) for n, _, v in read)


def _may_hide_securities(role, balance, total: float) -> bool:
    """S18.1 : une ligne "autres" non nulle ET un fait de placement d'au moins 3 % de l'actif courant."""
    if not any(v and HIDING_LINE.search(n.partition(":")[2]) for n, v in ((n, fact_value(balance, n)) for n, _ in leaves(role))):
        return False
    return any(f.value != 0 and SECURITIES_NAME.search(f.name) and not f.name.startswith("RestrictedCash")
               and not NOT_A_PLACEMENT.search(f.name) and abs(f.value) >= NOTE_SHARE * abs(total) for f in balance)


def current_securities(roles, facts, end: date, cash_tag: str, cash_value: float) -> Outcome:
    """Titres courants a ``end`` d'apres la structure ``roles`` (None : pas de structure lisible) et les
    faits de l'instance du meme depot. ``cash_tag`` / ``cash_value`` : la tresorerie deja lue."""
    if roles is None:
        return _unknown("no_structure")
    current = [r for r in roles if any(a.parent == TOTAL for a in r.arcs)]
    if not current:
        return _unknown("no_current_assets_role")
    balance = _balance(facts, end)
    try:
        total = fact_value(balance, TOTAL)
        if not total:
            return _unknown("no_total")
        results = [_role_securities(r, balance, total, cash_tag, cash_value) for r in current]
    except Unknown as exc:
        return _unknown(str(exc))
    value, lines = results[0]
    if any(v != value for v, _ in results[1:]):
        return _unknown("roles_disagree")                                   # S4
    if lines:
        return Outcome(value, METHOD_READ, lines)
    if any(f.value != 0 and f.name in SECURITIES_LINES and f.name.endswith(CURRENT_SUFFIXES) for f in balance):
        return _unknown("current_fact_outside_lines")                       # S6
    return Outcome(0.0, METHOD_ZERO, note=NOTE_OTHER_LINES if any(_may_hide_securities(r, balance, total) for r in current) else None)
