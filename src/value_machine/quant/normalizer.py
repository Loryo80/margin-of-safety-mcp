"""Regles comptables centralisees (PROJECT_PLAN 4.1, parametres geles dans REGISTER).

Fonctions pures. Rien ici ne choisit un parametre : les constantes viennent de
docs/REGISTER.md et un test verifie qu'elles y correspondent.

- Taux d'impot normalise : impot / RAI borne a [0.10, 0.35] ; 0.21 si RAI <= 0 ou
  donnee absente (interpretation de "anormal", notee dans docs/METHODOLOGY.md).
- Cash excedentaire : cash + titres de placement courants.
- NOPAT : EBIT x (1 - t). Baux operationnels exclus partout (REGISTER).
- Actions diluees totales (piege 1) : total tague s'il figure dans le 10-K d'origine de
  l'exercice, sinon resultat net / BPA dilue DU MEME 10-K (Alphabet : BPA identique
  pour les classes A, B, C, donc le quotient est le total A+B+C).
- Splits (piege 6, REGISTER S42.2, bis, ter) : chaque lien entre deux depots annuels
  consecutifs est prouve par les actions diluees reimprimees, sinon par le BPA seul ; un lien
  non prouve donne un facteur None aux depots anterieurs, jamais 1.
"""
from __future__ import annotations

import dataclasses
import itertools
import math
import re
import statistics
from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from value_machine.quant import parser_xbrl as px
from value_machine.quant import share_scale as ss

# --- geles (docs/REGISTER.md) -------------------------------------------------------
TAX_FLOOR = 0.10
TAX_CAP = 0.35
TAX_DEFAULT = 0.21

# --- tolerances techniques (pas des parametres de valorisation) ---------------------
H1_TOLERANCE = 0.005          # ecart max accepte vs 10-K (REGISTER H1)
CENT = 0.005                  # demi-cent : erreur d'arrondi max d'un BPA publie
MIN_EPS_FOR_SPLIT = 0.05      # BPA trop proche de zero : rapport non significatif

NET_INCOME_CHAIN = ["NetIncomeLossAvailableToCommonStockholdersDiluted", "NetIncomeLoss"]
# Amendement 5 (A5.2) : voies de repli, ETAPE SEPAREE (jamais dans NET_INCOME_CHAIN).
NET_INCOME_FALLBACK_BASIC = "NetIncomeLossAvailableToCommonStockholdersBasic"
PROFIT_LOSS = "ProfitLoss"
NCI_INCOME = "NetIncomeLossAttributableToNoncontrollingInterest"
# Amendement 5 (A5.3/A5.4) : passifs = total - fonds propres ; liste FERMEE des fonds propres temporaires.
TEMPORARY_EQUITY_TAGS = (
    "TemporaryEquityCarryingAmountAttributableToParent",
    "TemporaryEquityCarryingAmountIncludingPortionAttributableToNoncontrollingInterests",
    "RedeemableNoncontrollingInterestEquityCarryingAmount",
    "RedeemableNoncontrollingInterestEquityCommonCarryingAmount",
)
LIABILITIES_AND_EQUITY = "LiabilitiesAndStockholdersEquity"
EQUITY_INCL_NCI = "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"
PREFERRED_CHAIN = ["PreferredStockValue", "PreferredStockValueOutstanding"]
DILUTED_SHARES_TAG = "WeightedAverageNumberOfDilutedSharesOutstanding"
EPS_DILUTED_TAG = "EarningsPerShareDiluted"


# --- dette (REGISTER : regle gelee 2026-12-07 ; mappage valide sur verite terrain GOOGL) ---
# Definitions US-GAAP : LongTermDebtAndCapitalLeaseObligations = dette LT non courante
# INCLUANT la location-financement ; LongTermDebtNoncurrent = dette LT non courante HORS
# location-financement.
DEBT_NONCURRENT_INCL_FINANCE_LEASES = "LongTermDebtAndCapitalLeaseObligations"
DEBT_NONCURRENT_EXCL_FINANCE_LEASES = "LongTermDebtNoncurrent"
DEBT_CURRENT_INCL_FINANCE_LEASES = "LongTermDebtAndCapitalLeaseObligationsCurrent"
DEBT_CURRENT = "LongTermDebtCurrent"
CURRENT_DEBT_TOTAL = "DebtCurrent"       # ligne "dette courante" du bilan (REGISTER 0.1.21, S29.1)
# S29.11.1 (a) : totaux publies dont l'egalite avec DebtCurrent + part non courante prouve DebtCurrent.
CURRENT_DEBT_PROOF_TOTALS = (
    "DebtLongtermAndShorttermCombinedAmount", "DebtAndCapitalLeaseObligations", "LongTermDebt",
    "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities",
)
# S29.11.1 (b) : parents de DebtCurrent dans la structure de calcul qui en font une ligne de bilan.
CURRENT_DEBT_PROOF_PARENTS = frozenset({
    "us-gaap:LiabilitiesCurrent", "us-gaap:DebtLongtermAndShorttermCombinedAmount",
    "us-gaap:DebtAndCapitalLeaseObligations",
})
CURRENT_DEBT_UNPROVEN = "current_debt_unproven"
LEASE_LOCATION_UNCLEAR = "finance_lease_location_unclear"
FINANCE_LEASE_TOTAL = "FinanceLeaseLiability"
FINANCE_LEASE_CURRENT = "FinanceLeaseLiabilityCurrent"
FINANCE_LEASE_NONCURRENT = "FinanceLeaseLiabilityNoncurrent"
SHORT_TERM_CHAIN = ["ShortTermBorrowings", "CommercialPaper"]
# Voie 3 (amendement REGISTER 2026-12-07) : sans aucun total non courant, somme des
# sous-elements us-gaap de LongTermDebtNoncurrent dont la definition dit "Noncurrent".
# Une famille = elements alternatifs pour la MEME ligne : presents et differents -> refus.
NONCURRENT_DEBT_FAMILIES: tuple[tuple[str, ...], ...] = (
    ("ConvertibleLongTermNotesPayable", "ConvertibleDebtNoncurrent"),   # Rubrik FY2026
    ("SeniorLongTermNotes",),
    ("LongTermLineOfCredit",),
    ("OtherLongTermDebtNoncurrent",),
    ("UnsecuredLongTermDebt",),                                         # Analog Devices FY2017-2021
)
# Part courante des memes instruments (NVIDIA FY2016 : convertibles 1 413 M$ reclassees
# en courant, ConvertibleDebtNoncurrent = 0). Ajoutee a LongTermDebtCurrent.
CURRENT_DEBT_FAMILIES: tuple[tuple[str, ...], ...] = (
    ("ConvertibleDebtCurrent", "ConvertibleNotesPayableCurrent"),
    ("UnsecuredDebtCurrent",),
)
# Controle croise de la voie 3 : total LT (courant + non courant) s'il est tague.
DEBT_TOTAL_CHECK = "LongTermDebt"
DEBT_TAGS = [
    CURRENT_DEBT_TOTAL, DEBT_NONCURRENT_INCL_FINANCE_LEASES, DEBT_NONCURRENT_EXCL_FINANCE_LEASES,
    DEBT_CURRENT_INCL_FINANCE_LEASES, DEBT_CURRENT, FINANCE_LEASE_TOTAL, FINANCE_LEASE_CURRENT,
    FINANCE_LEASE_NONCURRENT,
    *SHORT_TERM_CHAIN,
    *(t for family in (*NONCURRENT_DEBT_FAMILIES, *CURRENT_DEBT_FAMILIES) for t in family),
    DEBT_TOTAL_CHECK,
    *(t for t in CURRENT_DEBT_PROOF_TOTALS if t != DEBT_TOTAL_CHECK),
]


def normalized_tax_rate(income_tax: float | None, pretax_income: float | None) -> float:
    if income_tax is None or pretax_income is None or pretax_income <= 0:
        return TAX_DEFAULT
    return min(TAX_CAP, max(TAX_FLOOR, income_tax / pretax_income))


def excess_cash(cash: float | None, short_term_securities: float | None) -> float | None:
    """Cash + titres courants. Une composante non taguee rend le total inconnu (None) :
    absent n'est pas zero (Alphabet FY2016 : titres sous un autre tag, 73 Md$)."""
    if cash is None or short_term_securities is None:
        return None
    return cash + short_term_securities


def nopat(ebit: float | None, tax_rate: float) -> float | None:
    return None if ebit is None else ebit * (1.0 - tax_rate)


# ------------------------------------------------------------------ dette

@dataclass(frozen=True)
class DebtResult:
    value: float | None
    method: str                      # "incl_finance_leases" | "excl_finance_leases[_later_filing]" | "unavailable"
    accession: str | None = None
    filed: date | None = None
    assumed_zero: tuple[str, ...] = ()   # composantes optionnelles non taguees, comptees 0
    # Dette a long terme (Graham) : part NON courante, location-financement non courante
    # incluse. None si la location-financement non courante n'est pas determinable.
    noncurrent: float | None = None
    # Dette LT non courante HORS location-financement (voie 1) : base pour completer
    # ``noncurrent`` depuis les faits dimensionnels du 10-K (complete_noncurrent_debt).
    noncurrent_excl_leases: float | None = None
    noncurrent_source: str = "companyfacts"
    # Composantes de la valeur : (element XBRL, valeur), somme == value. Une composante non
    # taguee y figure avec 0.0 (meme libelle que assumed_zero). Informatif : ne change pas method.
    components: tuple[tuple[str, float], ...] = ()
    # REGISTER 0.1.21, S29 et S29.11 : None, "current_debt_disagrees", "current_debt_conflict",
    # "current_debt_may_include_leases", "current_debt_unproven" ou "finance_lease_location_unclear".
    note: str | None = None
    # S29.11.2 : location-financement deja comptee dans les lignes de dette, non ajoutee une 2e fois.
    leases_inside: float | None = None


def resolve_current_debt(
    parts: tuple[tuple[str, float], ...], debt_current: float | None,
) -> tuple[tuple[tuple[str, float], ...], str | None]:
    """Parts courantes retenues et note (REGISTER 0.1.21, S29.1).

    ``debt_current`` (DebtCurrent, meme depot) plus grande que la somme des parts lues, au-dela de
    SPLIT_SUM_TOLERANCE : elle les remplace. Plus petite : rien ne change, note ``current_debt_disagrees``
    (on ne sait pas laquelle est juste). Absente ou <= 0 : rien ne change."""
    if debt_current is None or debt_current <= 0:
        return parts, None
    p = sum(v for _, v in parts)
    if abs(debt_current - p) <= SPLIT_SUM_TOLERANCE * max(debt_current, p):
        return parts, None
    if debt_current < p:
        return parts, "current_debt_disagrees"
    return ((CURRENT_DEBT_TOTAL, debt_current),), None


def current_debt_in_structure(roles) -> bool:
    """S29.11.1 (b) : DebtCurrent est, dans la structure de calcul du depot, l'enfant (arc non interdit)
    d'une ligne de bilan qui en fait la dette courante. Structure absente : pas de preuve."""
    return any(a.child == f"us-gaap:{CURRENT_DEBT_TOTAL}" and not a.prohibited and a.parent in CURRENT_DEBT_PROOF_PARENTS
               for role in roles or () for a in role.arcs)


# ------------------------------------------------------------------ S42.3 : lignes de dette du bilan
# Preuves lues dans la structure de calcul (``*_cal.xml``) et l'instance du MEME depot que la dette.
DEBT_LINE_ROUTES = ("excl_finance_leases", "incl_finance_leases", "noncurrent_components")   # voies 1, 2, 3
CURRENT_DEBT_LINES = (                       # S42.3 A : liste fermee ; LineOfCredit n'y est JAMAIS (chiffre de note)
    "LinesOfCreditCurrent", "LoansPayableCurrent", "NotesPayableCurrent", "OtherShortTermBorrowings",
    "ShortTermBankLoansAndNotesPayable",
)
LIABILITIES_CURRENT = "us-gaap:LiabilitiesCurrent"
LIABILITY_TOTALS = frozenset({LIABILITIES_CURRENT, "us-gaap:Liabilities", "us-gaap:LiabilitiesNoncurrent",
                              "us-gaap:LiabilitiesAndStockholdersEquity"})
CURRENT_DEBT_LINE_UNPROVEN = "current_debt_line_unproven"
DEBT_LINE_NOT_MAPPED = "debt_line_not_mapped"
DEBT_LINE_TOLERANCE = 0.005                  # S42.3 C : lignes du bilan au-dela des lignes comptees de plus de 0,5 %
# S42.3 C, nom d'une ligne de dette (nom local, balises propres a la societe comprises, casse ignoree) ; "OtherThan" exclu.
DEBT_LINE_NAME = re.compile(
    r"Debt|Borrowing|NotesPayable|LoansPayable|Lines?OfCredit|CommercialPaper|ConvertibleNotes|"
    r"(?:FinanceLease|CapitalLease)(?:Liabilit|Obligation)", re.IGNORECASE)
DEBT_LINE_EXCLUDED = re.compile(r"OtherThan", re.IGNORECASE)
# Role de bilan : dernier segment de l'URI du role, lettres seules, minuscules.
BALANCE_SHEET_ROLE = re.compile(r"balancesheet|financialposition|financialcondition|statementsofcondition|"
                                r"statementofcondition")
NOT_BALANCE_SHEET_ROLE = re.compile(r"parenthetical|detail|polic|table|disclosure|schedule|narrative|offbalancesheet")


def is_balance_sheet_role(uri: str) -> bool:
    """Role du bilan lui-meme, pas un role de details, de note, de politique ou de tableau (S42.3 B)."""
    name = re.sub(r"[^a-z]", "", uri.rstrip("/").rpartition("/")[2].lower())
    return bool(BALANCE_SHEET_ROLE.search(name)) and not NOT_BALANCE_SHEET_ROLE.search(name)


def single_balance_sheet(roles) -> bool:
    """S42.3ter.3 : le depot a exactement un role reconnu comme bilan (``is_balance_sheet_role``)."""
    return sum(1 for r in roles or () if is_balance_sheet_role(r.uri)) == 1


def _balance_sheet_arcs(roles) -> list:
    """Arcs du role de bilan, poids strictement positif, non interdits (S42.3ter.2.2) ; aucun sans role de bilan
    unique (S42.3ter.3 : ni preuve A, ni bascule B, ni ligne de la garde C)."""
    if not single_balance_sheet(roles):
        return []
    return [a for r in roles or () if is_balance_sheet_role(r.uri) for a in r.arcs
            if not a.prohibited and a.weight is not None and a.weight > 0]


def _descendants(roles, roots: set[str]) -> set[str]:
    """Tous les descendants de ``roots`` (noms qualifies), dans TOUS les roles, arcs non interdits."""
    children: dict[str, set[str]] = {}
    for r in roles or ():
        for a in r.arcs:
            if not a.prohibited:
                children.setdefault(a.parent, set()).add(a.child)
    out: set[str] = set()
    frontier = set(roots)
    while frontier:
        frontier = {c for p in frontier for c in children.get(p, ())} - out
        out |= frontier
    return out


def incl_route_proven(roles) -> bool:
    """S42.3 B : le role de bilan porte l'arc LongTermDebtAndCapitalLeaseObligations -> LongTermDebtNoncurrent."""
    return any(a.parent == f"us-gaap:{DEBT_NONCURRENT_INCL_FINANCE_LEASES}"
               and a.child == f"us-gaap:{DEBT_NONCURRENT_EXCL_FINANCE_LEASES}" for a in _balance_sheet_arcs(roles))


def _in_filing(cf: px.CompanyFacts, tag: str, end: date, accession: str) -> tuple[float | None, bool]:
    """(valeur, conflit) de ``tag`` a ``end`` dans le depot ``accession``."""
    try:
        f = px.fact_in_filing(cf, tag, unit="USD", end=end, accession=accession, kind="instant")
    except px.XbrlError as exc:
        if not px.is_conflict(exc):
            raise
        return None, True
    return (None if f is None else f.value), False


def _route(debt: DebtResult) -> str:
    return debt.method.removesuffix("_later_filing")


def _line_candidates(debt: DebtResult) -> tuple[str, ...]:
    """S42.3 A : la liste fermee et celui de ShortTermBorrowings / CommercialPaper qui n'a pas ete retenu ;
    rien quand DebtCurrent a remplace les parts courantes (S29.1)."""
    counted = {name for name, v in debt.components if v}
    if CURRENT_DEBT_TOTAL in counted:
        return ()
    return (*(t for t in SHORT_TERM_CHAIN if t not in counted), *CURRENT_DEBT_LINES)


def debt_lines_to_check(cf: px.CompanyFacts, end: date, debt: DebtResult | None) -> bool:
    """Vrai si S42.3 peut changer cette dette : voie 3 (garde C), voie 1 avec LongTermDebtAndCapitalLeaseObligations
    dans le depot (B), ou un element de A non nul (ou en conflit) dans le depot. Sinon la structure n'est pas lue."""
    if debt is None or debt.value is None or not debt.accession or _route(debt) not in DEBT_LINE_ROUTES:
        return False
    if _route(debt) == "noncurrent_components":
        return True
    if _route(debt) == "excl_finance_leases" and _in_filing(
            cf, DEBT_NONCURRENT_INCL_FINANCE_LEASES, end, debt.accession) != (None, False):
        return True
    return any(_in_filing(cf, t, end, debt.accession) not in ((None, False), (0.0, False))
               for t in _line_candidates(debt))


def _current_debt_lines(debt: DebtResult, cf: px.CompanyFacts, end: date,
                        roles) -> tuple[tuple[tuple[str, float], ...], tuple[str, ...]]:
    """S42.3 A : (lignes ajoutees, noms qualifies des elements non prouves).

    Ajoutee : element non nul de ``_line_candidates`` que le role de bilan place sous LiabilitiesCurrent (poids positif,
    non interdit), qui ne descend, dans aucun role, ni d'un element deja compte ni d'un autre element ajoute, et dont
    aucun element compte ne descend (lecture de "jamais un element descendant" : la ligne ne doit pas compter deux fois
    un montant deja compte). Non prouve : element non nul sans cet arc (structure absente comprise), ou en conflit."""
    if debt.value is None or not debt.accession or _route(debt) not in DEBT_LINE_ROUTES:
        return (), ()
    if not single_balance_sheet(roles):                 # S42.3ter.3 : rien n'est ajoute, aucune note
        return (), ()
    found, unproven = [], []
    for tag in _line_candidates(debt):
        value, conflict = _in_filing(cf, tag, end, debt.accession)
        if conflict:
            unproven.append(f"us-gaap:{tag}")
        elif value:                                                  # non nul
            found.append((tag, value))
    if not found:
        return (), tuple(unproven)
    counted = {f"us-gaap:{name}" for name, v in debt.components if v}
    inside = _descendants(roles, counted)
    under = {a.child for a in _balance_sheet_arcs(roles) if a.parent == LIABILITIES_CURRENT}
    kept = [(t, v) for t, v in found if f"us-gaap:{t}" not in inside and not _descendants(roles, {f"us-gaap:{t}"}) & counted]
    proven = [(t, v) for t, v in kept if f"us-gaap:{t}" in under]
    unproven += [f"us-gaap:{t}" for t, _ in kept if f"us-gaap:{t}" not in under]
    names = {f"us-gaap:{t}" for t, _ in proven}
    added = tuple((t, v) for t, v in proven if f"us-gaap:{t}" not in _descendants(roles, names - {f"us-gaap:{t}"}))
    return added, tuple(unproven)


def unproven_current_debt_lines(debt: DebtResult, cf: px.CompanyFacts, end: date, roles) -> tuple[str, ...]:
    """S42.3 A : elements non nuls de la liste sans preuve ; l'appelant ne lit la presentation que s'il y en a."""
    return _current_debt_lines(debt, cf, end, roles)[1]


def on_balance_sheet(presentation, qname: str) -> bool:
    """S42.3 bis.2 : ``qname`` figure dans la presentation d'un role de bilan (``presentation`` : role -> noms)."""
    return any(is_balance_sheet_role(uri) and qname in names for uri, names in (presentation or {}).items())


def single_balance_sheet_presentation(presentation) -> bool:
    """S43.3 : la presentation du depot a exactement un role reconnu comme bilan (S42.3ter.2.4 et S42.3ter.3)."""
    return sum(1 for uri in presentation or {} if is_balance_sheet_role(uri)) == 1


def securities_on_balance_sheet(presentation, qname: str) -> bool | None:
    """S43.3 : ``qname`` (element de la liste des titres) figure dans la presentation du role de bilan unique du depot ?
    None : presentation illisible ou bilan non unique (regle actuelle inchangee)."""
    if not single_balance_sheet_presentation(presentation):
        return None
    return on_balance_sheet(presentation, qname)


# S43bis.3 : ligne de placements de l'actif courant (nom local, sans casse), hors tresorerie et tresorerie restreinte
INVESTMENT_LINE = re.compile(r"Investment|Securities|MarketableSecurities|ShortTermInvestments", re.IGNORECASE)
CASH_LINE = re.compile(r"Cash", re.IGNORECASE)
ASSETS_CURRENT = "us-gaap:AssetsCurrent"


def other_investment_lines(presentation, roles, listed) -> tuple[str, ...] | None:
    """S43bis.3 : elements hors liste (``listed`` : noms qualifies) au nom de placements, ni tresorerie ni tresorerie
    restreinte, que le bilan presente dans les actifs courants : presents dans la presentation du role de bilan ET
    descendants de ``AssetsCurrent`` (arcs non interdits) dans un role de calcul reconnu comme bilan. None : structure
    illisible ou sans ``AssetsCurrent`` au bilan (preuve d'absence impossible)."""
    children: dict[str, set[str]] = {}
    for r in roles or ():
        if is_balance_sheet_role(r.uri):
            for a in r.arcs:
                if not a.prohibited:
                    children.setdefault(a.parent, set()).add(a.child)
    if ASSETS_CURRENT not in children:
        return None
    below: set[str] = set()
    frontier = {ASSETS_CURRENT}
    while frontier:
        frontier = {c for p in frontier for c in children.get(p, ())} - below
        below |= frontier
    return tuple(sorted(q for q in below if q not in set(listed) and on_balance_sheet(presentation, q)
                        and INVESTMENT_LINE.search(_local(q)) and not CASH_LINE.search(_local(q))))


def printed_balance_sheet_date(cf: px.CompanyFacts, accession: str, end: date) -> bool:
    """S43bis.4 : ``end`` est une date de bilan que le depot imprime : fin de son exercice (fin la plus tardive d'un fait
    annuel de 340 a 380 jours du depot, us-gaap) ou fin de l'exercice precedent (340 a 380 jours plus tot)."""
    ends = [f.end for units in (u for (tax, _), u in cf.facts.items() if tax == "us-gaap")
            for facts in units.values() for f in facts
            if f.accession == accession and f.start is not None and 340 <= (f.end - f.start).days <= 380]
    if not ends:
        return False
    last = max(ends)
    return end == last or 340 <= (last - end).days <= 380


def add_current_debt_lines(debt: DebtResult, cf: px.CompanyFacts, end: date, roles, presentation=None) -> DebtResult:
    """S42.3 A et S42.3 bis.2, voies 1 a 3 : ajoute les lignes prouvees (``_current_debt_lines``). Un element non
    prouve laisse la valeur ; il pose la note ``current_debt_line_unproven`` seulement s'il figure dans la presentation
    du role de bilan du meme depot (``presentation`` : role -> noms qualifies ; None : illisible, aucune note). Un
    element absent de la presentation du bilan est un chiffre de note : aucune note. Une note deja posee reste."""
    added, unproven = _current_debt_lines(debt, cf, end, roles)
    shown = any(on_balance_sheet(presentation, q) for q in unproven)
    note = debt.note or (CURRENT_DEBT_LINE_UNPROVEN if shown else None)
    if not added and note == debt.note:
        return debt
    return dataclasses.replace(debt, value=debt.value + sum(v for _, v in added),
                               components=(*debt.components, *added), note=note)


def is_debt_line_name(local: str) -> bool:
    """S42.3 C : nom de ligne de dette (voir DEBT_LINE_NAME), sauf un nom contenant "OtherThan"."""
    return bool(DEBT_LINE_NAME.search(local)) and not DEBT_LINE_EXCLUDED.search(local)


def balance_sheet_debt_lines(roles) -> set[str]:
    """S42.3 C : lignes au nom de dette placees directement sous un total de passif du role de bilan."""
    return {a.child for a in _balance_sheet_arcs(roles)
            if a.parent in LIABILITY_TOTALS and is_debt_line_name(_local(a.child))}


def unmapped_debt_lines(debt: DebtResult, roles, facts, end: date) -> DebtResult:
    """S42.3 C, voie 3 seulement : dette null ``debt_line_not_mapped`` quand la somme des lignes de dette du bilan
    (instance du depot ; ligne listee sans fait = 0) depasse la somme des lignes comptees de plus de 0,5 %.
    Structure ou instance absente, ou deux valeurs differentes pour une meme ligne : dette inchangee."""
    if debt.value is None or _route(debt) != "noncurrent_components" or facts is None:
        return debt
    lines = balance_sheet_debt_lines(roles)
    total = balance_sheet_lines_total(lines, facts, end) if lines else None
    if total is None:
        return debt
    counted = sum(v for _, v in debt.components)
    if total > counted + DEBT_LINE_TOLERANCE * abs(counted):
        return DebtResult(None, DEBT_LINE_NOT_MAPPED, debt.accession, debt.filed)
    return debt


def balance_sheet_lines_total(lines, facts, end: date) -> float | None:
    """Somme des lignes ``lines`` (noms qualifies) dans l'instance du depot, non dimensionnees, USD ; ligne sans fait = 0.
    None : deux valeurs differentes pour une meme ligne."""
    total = 0.0
    for qname in lines:
        prefix, _, name = qname.partition(":")
        values = {f.value for f in facts if f.name == name and (f.taxonomy == "us-gaap") == (prefix == "us-gaap")
                  and f.end == end and f.start is None and not f.dims and f.unit == "USD"}
        if len(values) > 1:
            return None
        total += values.pop() if values else 0.0
    return total


def _leases_inside(locations, counted: set[str], fl_current: float | None,
                   fl_noncurrent: float | None, fl_total: float) -> tuple[float | None, bool, bool]:
    """S29.11.2 : (montant deja dans la dette ou None, part non courante dedans ?, emplacement incertain ?).

    ``locations`` : {"current"|"noncurrent"|"total": noms des lignes, ou None si les contextes divergent}.
    Une part sans liste propre prend celle du total ; une part sans liste n'est pas dedans."""
    if not locations:
        return None, False, False
    inside: dict[str, bool] = {}
    for part in ("current", "noncurrent"):
        key = part if part in locations else "total"
        if key not in locations:
            inside[part] = False
            continue
        lines = locations[key]
        if lines is None:
            return None, False, True                           # valeurs differentes selon les contextes
        hits = {line in counted for line in lines}
        if hits == {True, False}:
            return None, False, True                           # lignes melangees
        inside[part] = hits == {True}
    if inside["current"] and inside["noncurrent"]:
        return fl_total, True, False                           # les deux parts : le total suffit
    amount = fl_current if inside["current"] else fl_noncurrent if inside["noncurrent"] else 0.0
    if amount is None:
        return None, False, True                               # montant de la part inconnu
    return (amount or None), inside["noncurrent"], False


def debt_in_filing(
    cf: px.CompanyFacts, end: date, accession: str, filed: date, *, no_borrowings: bool = False,
    current_debt_proven: bool = False, lease_locations=None, incl_first: bool = False,
) -> DebtResult:
    """Dette (REGISTER) a ``end``, TOUTES les composantes lues dans le MEME depot.

    Emprunts (valeur comptable, part courante incluse) + location-financement + emprunts
    court terme. La composante non courante est obligatoire ; une composante courante ou
    court terme non taguee compte 0 et est listee dans ``assumed_zero``.
    ``current_debt_proven`` : preuve S29.11.1 (b) lue par l'appelant ; ``lease_locations`` : S29.11.2.
    ``incl_first`` (S42.3 B, preuve lue par l'appelant, ``incl_route_proven``) : voie 2 avant la voie 1.
    """
    def get(tag: str) -> float | None:
        f = px.fact_in_filing(cf, tag, unit="USD", end=end, accession=accession, kind="instant")
        return None if f is None else f.value

    zero: list[str] = []

    def opt(tag: str) -> float:
        v = get(tag)
        if v is None:
            zero.append(tag)
            return 0.0
        return v

    short_term_name, short_term = "|".join(SHORT_TERM_CHAIN), None
    for t in SHORT_TERM_CHAIN:
        if (v := get(t)) is not None:
            short_term_name, short_term = t, v
            break
    if short_term is None:
        zero.append(short_term_name)
        short_term = 0.0

    try:
        total_current, conflict_note = get(CURRENT_DEBT_TOTAL), None
    except px.XbrlError as exc:
        if not px.is_conflict(exc):
            raise
        total_current, conflict_note = None, "current_debt_conflict"

    def proven_by_total(noncurrent: float) -> bool:
        """S29.11.1 (a) : un total publie du meme depot egale DebtCurrent + part non courante."""
        target = total_current + noncurrent
        for tag in CURRENT_DEBT_PROOF_TOTALS:
            try:
                v = get(tag)
            except px.XbrlError as exc:
                if not px.is_conflict(exc):
                    raise
                continue                                     # total en conflit : pas une preuve
            if v is not None and abs(v - target) <= SPLIT_SUM_TOLERANCE * max(abs(v), abs(target)):
                return True
        return False

    def resolve(cur: tuple[tuple[str, float], ...], noncurrent: float,
                ) -> tuple[tuple[tuple[str, float], ...], str | None, bool]:
        """(parts retenues, note, remplacees ?) ; les parts remplacees sortent de ``zero``."""
        kept, note = resolve_current_debt(cur, total_current)
        if kept != cur and not (current_debt_proven or proven_by_total(noncurrent)):
            return cur, CURRENT_DEBT_UNPROVEN, False         # S29.11.1 : sans preuve, rien ne change
        replaced = kept != cur
        if replaced:
            for name, _ in cur:
                if name in zero:
                    zero.remove(name)
        return kept, note or conflict_note, replaced

    def excl_route(excl_parts: tuple[tuple[str, float], ...], method: str,
                   extra_parts: tuple[tuple[str, float], ...] = ()) -> DebtResult:
        excl = sum(v for _, v in excl_parts)
        fl_total, fl_current = get(FINANCE_LEASE_TOTAL), get(FINANCE_LEASE_CURRENT)
        fl_nc = get(FINANCE_LEASE_NONCURRENT)
        if fl_nc is None:
            if fl_total is None:
                fl_nc = 0.0                      # aucune location-financement taguee
            elif fl_current is not None:
                fl_nc = fl_total - fl_current
        debt_current, fl_part = opt(DEBT_CURRENT), opt(FINANCE_LEASE_TOTAL)
        cur_parts, note, replaced = resolve(((DEBT_CURRENT, debt_current), *extra_parts, (short_term_name, short_term)),
                                            excl)
        inside, nc_inside, unclear = None, False, False
        if fl_part:                                        # non nul : FinanceLeaseLiability est balise
            counted = {name for name, _ in (*excl_parts, *cur_parts) if name not in zero}
            inside, nc_inside, unclear = _leases_inside(lease_locations, counted, fl_current, fl_nc, fl_total)
        if inside:
            fl_part -= inside
        if replaced and fl_part:
            note = "current_debt_may_include_leases"       # S29.2 : sur-compte possible, borne par la part courante
        if unclear and note is None:
            note = LEASE_LOCATION_UNCLEAR                  # une seule note : celle de la part courante d'abord
        lease = (FINANCE_LEASE_TOTAL, fl_part)
        # ordre de la 0.1.20 (parts courantes, location-financement, court terme) sauf remplacement par DebtCurrent
        comps = (*excl_parts, *cur_parts, lease) if replaced else (*excl_parts, *cur_parts[:-1], lease, cur_parts[-1])
        value = sum(v for _, v in comps)
        noncurrent = excl if nc_inside else (None if fl_nc is None else excl + fl_nc)
        return DebtResult(value, method, accession, filed, tuple(zero), noncurrent, excl, components=comps, note=note,
                          leases_inside=inside)

    # 1) Voie "hors location-financement" d'abord : la location-financement est ajoutee
    #    depuis SON element, sans ambiguite. (Alphabet FY2024 tague l'element "incluant"
    #    avec la seule dette obligataire alors que la location-financement est a part.)
    #    S42.3 B : sauf quand le bilan place LongTermDebtNoncurrent sous LongTermDebtAndCapitalLeaseObligations.
    excl = get(DEBT_NONCURRENT_EXCL_FINANCE_LEASES)
    if excl is not None and not (incl_first and get(DEBT_NONCURRENT_INCL_FINANCE_LEASES) is not None):
        return excl_route(((DEBT_NONCURRENT_EXCL_FINANCE_LEASES, excl),), "excl_finance_leases")

    # 2) Repli : non courant incluant la location-financement (presentation Alphabet FY2021-2023).
    incl = get(DEBT_NONCURRENT_INCL_FINANCE_LEASES)
    if incl is not None:
        current_incl = get(DEBT_CURRENT_INCL_FINANCE_LEASES)
        if current_incl is not None:
            cur_parts = ((DEBT_CURRENT_INCL_FINANCE_LEASES, current_incl),)
        else:
            cur_parts = ((DEBT_CURRENT, opt(DEBT_CURRENT)), (FINANCE_LEASE_CURRENT, opt(FINANCE_LEASE_CURRENT)))
        kept, note, _ = resolve((*cur_parts, (short_term_name, short_term)), incl)
        comps = ((DEBT_NONCURRENT_INCL_FINANCE_LEASES, incl), *kept)
        return DebtResult(sum(v for _, v in comps), "incl_finance_leases", accession, filed, tuple(zero), incl,
                          components=comps, note=note)

    # 3) Amendement : somme des sous-elements (familles exclusives), part courante des
    #    memes instruments incluse ; si le total LongTermDebt est tague, il doit concorder.
    def family_sum(families: tuple[tuple[str, ...], ...]) -> tuple[float, bool, tuple[tuple[str, float], ...]] | None:
        total, seen, parts = 0.0, False, []
        for family in families:
            found = [(t, v) for t in family if (v := get(t)) is not None]
            if len({v for _, v in found}) > 1:
                return None
            if found:
                total, seen = total + found[0][1], True
                parts.append(found[0])       # le tag reellement lu (premier de la famille)
        return total, seen, tuple(parts)

    nc, cur = family_sum(NONCURRENT_DEBT_FAMILIES), family_sum(CURRENT_DEBT_FAMILIES)
    if nc is None or cur is None:
        return DebtResult(None, "ambiguous_components", accession, filed)
    if not nc[1]:
        if no_borrowings:
            # Preuve d'absence (instance du MEME depot, voir no_borrowings_reported) :
            # emprunts = 0 ; location-financement et CT restent lues comme ailleurs.
            # Composante nommee "none_reported_instance" : ce zero est une preuve d'absence,
            # pas un fait LongTermDebtNoncurrent tague.
            return excl_route((("none_reported_instance", 0.0),), "none_reported_instance")
        return DebtResult(None, "unavailable", accession, filed)
    check = get(DEBT_TOTAL_CHECK)
    if check is not None:
        lt = nc[0] + cur[0] + (get(DEBT_CURRENT) or 0.0)
        if abs(lt - check) > SPLIT_SUM_TOLERANCE * max(abs(check), 1.0):
            return DebtResult(None, "components_disagree_with_total", accession, filed)
    return excl_route(nc[2], "noncurrent_components", cur[2])


def debt_by_year(
    cf: px.CompanyFacts, ends_to_filing: Mapping[date, tuple[str, date]], *, as_of: date | None = None,
    proven_tags: bool = True,
) -> dict[date, DebtResult]:
    """Pour chaque exercice : dette lue dans son 10-K d'origine, sinon dans le premier
    10-K posterieur qui permet le calcul (date de depot honnete). Jamais de melange.
    Dernier recours (0.1.13, ``proven_tags``) : la voie des billets, depot d'origine seulement."""
    filings = px.annual_filings(cf, "Liabilities", unit="USD", kind="instant", as_of=as_of)
    out: dict[date, DebtResult] = {}
    for end, (acc, filed) in ends_to_filing.items():
        res = debt_in_filing(cf, end, acc, filed)
        if res.value is None:
            for later_acc, (later_filed, values) in filings.items():
                if later_acc != acc and later_filed >= filed and end in values:
                    later = debt_in_filing(cf, end, later_acc, later_filed)
                    if later.value is not None:
                        res = dataclasses.replace(later, method=later.method + "_later_filing")
                        break
        if proven_tags and res.method == "unavailable":
            res = notes_payable_debt(cf, end, acc, filed) or res
        out[end] = res
    return out


# Voie 4 (REGISTER 0.1.13, B4) : billets a long terme + part courante + location-financement TOTALE,
# les deux premiers termes controles par le total publie. Papier commercial detenu a l'actif : jamais lu.
NOTES_LONG_TERM = "LongTermNotesPayable"
NOTES_DEBT_CURRENT = "DebtCurrent"          # distinct de LongTermDebtCurrent (voies 1 a 3)
NOTES_CURRENT = "NotesPayableCurrent"
NOTES_CHECK_TOTAL = "DebtLongtermAndShorttermCombinedAmount"


def notes_payable_debt(cf: px.CompanyFacts, end: date, accession: str, filed: date) -> DebtResult | None:
    """Dette par les billets, lue dans le SEUL depot ``accession`` ; None sans valeur sure.

    Controle absent ou faux (0.5 %), billets ou part courante non tagues, conflit de balises -> None
    (la dette reste ``unavailable``, l'emetteur n'est jamais perdu)."""
    def get(tag: str) -> float | None:
        f = px.fact_in_filing(cf, tag, unit="USD", end=end, accession=accession, kind="instant")
        return None if f is None else f.value

    try:
        notes, check, debt_current = get(NOTES_LONG_TERM), get(NOTES_CHECK_TOTAL), get(NOTES_DEBT_CURRENT)
        notes_current = get(NOTES_CURRENT) if debt_current is None else None
        short_term_name, short_term = "|".join(SHORT_TERM_CHAIN), None
        for t in SHORT_TERM_CHAIN:
            if (v := get(t)) is not None:
                short_term_name, short_term = t, v
                break
        fl_total, fl_current = get(FINANCE_LEASE_TOTAL), get(FINANCE_LEASE_CURRENT)
        fl_noncurrent = get(FINANCE_LEASE_NONCURRENT) if fl_total is None else None   # lu seulement sans le total
    except px.XbrlError as exc:
        if not px.is_conflict(exc):
            raise
        return None
    if fl_total is None and (fl_current or fl_noncurrent):
        return None                                       # une part de location-financement existe : total inconnu
    if notes is None or check is None:
        return None
    zero: list[str] = []
    if debt_current is not None:
        cur_parts = ((NOTES_DEBT_CURRENT, debt_current),)
    elif notes_current is not None:
        if short_term is None:
            zero.append(short_term_name)
        cur_parts = ((NOTES_CURRENT, notes_current), (short_term_name, short_term or 0.0))
    else:
        return None                                       # aucune part courante : pas de valeur
    if notes == 0 and all(v == 0 for _, v in cur_parts):
        return None                                       # tout a 0 : la preuve d'absence de l'instance decide
    if abs(notes + sum(v for _, v in cur_parts) - check) > SPLIT_SUM_TOLERANCE * max(abs(check), 1.0):
        return None
    if fl_total is None:
        zero.append(FINANCE_LEASE_TOTAL)
    lease = fl_total or 0.0
    comps = ((NOTES_LONG_TERM, notes), *cur_parts, (FINANCE_LEASE_TOTAL, lease))
    noncurrent = notes if fl_total is None else None if fl_current is None else notes + (fl_total - fl_current)
    return DebtResult(sum(v for _, v in comps), "notes_payable_checked", accession, filed, tuple(zero), noncurrent,
                      notes, components=comps)


# ------------------------------------------------------------------ actions diluees

@dataclass(frozen=True)
class SharesResult:
    value: float | None
    method: str                       # voir _shares_in_filing ; "unavailable" ou "shares_scale_suspect" sans valeur
    accession: str | None = None
    filed: date | None = None
    max_rounding_error: float | None = None
    raw_value: float | None = None    # etiquette corrigee ou ecartee pour son echelle (0.1.17, S20), sinon None
    verified: bool = False            # etiquette confirmee par une preuve du meme depot (S20)


def net_income_fallback(
    cf: px.CompanyFacts, end: date, accession: str, conflicts: list[str] | None = None,
) -> tuple[float, str, px.Fact] | None:
    """Repli du resultat net (A5.2), lu dans le 10-K d'origine ``accession`` seulement.

    1. Basic disponible aux actionnaires ordinaires ; 2. ProfitLoss - part des minoritaires
    (les deux dans le meme depot ; NCI non tague -> None, jamais suppose nul).
    Conflit de balises (A6.2) sur un fait lu -> None, "net_income" ajoute a ``conflicts``.
    """
    try:
        basic = px.fact_in_filing(cf, NET_INCOME_FALLBACK_BASIC, unit="USD", end=end, accession=accession)
        if basic is not None:
            return basic.value, "basic_available", basic
        total = px.fact_in_filing(cf, PROFIT_LOSS, unit="USD", end=end, accession=accession)
        nci = px.fact_in_filing(cf, NCI_INCOME, unit="USD", end=end, accession=accession)
    except px.XbrlError as exc:
        if not px.is_conflict(exc):
            raise
        if conflicts is not None:
            conflicts.append("net_income")
        return None
    if total is not None and nci is not None:
        return total.value - nci.value, "profitloss_minus_nci", total
    return None


def temporary_equity_reported(
    cf: px.CompanyFacts, end: date, accession: str, conflicts: list[str] | None = None,
) -> bool:
    """Un des tags FERMES de fonds propres temporaires est tague non nul (meme depot, meme date).
    Conflit de balises (A6.2) sur un de ces tags : compte comme present (prudence, True) et
    "total_liabilities" (le champ que ce garde protege) est ajoute a ``conflicts``."""
    for tag in TEMPORARY_EQUITY_TAGS:
        try:
            temp = px.fact_in_filing(cf, tag, unit="USD", end=end, accession=accession, kind="instant")
        except px.XbrlError as exc:
            if not px.is_conflict(exc):
                raise
            if conflicts is not None:
                conflicts.append("total_liabilities")
            return True
        if temp is not None and temp.value != 0:
            return True
    return False


def liabilities_fallback(
    cf: px.CompanyFacts, end: date, accession: str, conflicts: list[str] | None = None,
) -> tuple[float, px.Fact] | None:
    """Passifs totaux = L&SE - fonds propres incl. minoritaires (A5.3), meme depot et meme date.

    None si l'un manque ou si un tag de fonds propres temporaires est non nul (la difference
    classerait a tort ces montants en passif).
    Conflit de balises (A6.2) sur un fait lu -> None, "total_liabilities" ajoute a ``conflicts``.
    """
    try:
        total = px.fact_in_filing(cf, LIABILITIES_AND_EQUITY, unit="USD", end=end, accession=accession,
                                  kind="instant")
        equity = px.fact_in_filing(cf, EQUITY_INCL_NCI, unit="USD", end=end, accession=accession, kind="instant")
    except px.XbrlError as exc:
        if not px.is_conflict(exc):
            raise
        if conflicts is not None:
            conflicts.append("total_liabilities")
        return None
    if total is None or equity is None or temporary_equity_reported(cf, end, accession, conflicts):
        return None
    return total.value - equity.value, total


def implied_diluted_shares(net_income: float | None, eps_diluted: float | None) -> SharesResult:
    """Resultat net / BPA dilue. Refuse (None) si l'arrondi au cent du BPA peut a lui
    seul depasser la tolerance H1 (|BPA| < 1 $)."""
    if net_income is None or eps_diluted is None or eps_diluted == 0:
        return SharesResult(None, "unavailable")
    err = CENT / abs(eps_diluted)
    if err > H1_TOLERANCE:
        return SharesResult(None, "unavailable", max_rounding_error=err)
    return SharesResult(net_income / eps_diluted, "implied_ni_over_eps", max_rounding_error=err)


def _shares_in_filing(cf: px.CompanyFacts, end: date, accession: str, filed: date) -> SharesResult:
    """Actions d'UN depot : l'etiquette, jugee sur son echelle (REGISTER 0.1.17, S20), sinon resultat net / BPA."""
    tagged = px.fact_in_filing(cf, DILUTED_SHARES_TAG, unit="shares", end=end, accession=accession)
    try:
        ni = next(
            (f for tag in NET_INCOME_CHAIN
             if (f := px.fact_in_filing(cf, tag, unit="USD", end=end, accession=accession))),
            None,
        )
        eps = px.fact_in_filing(cf, EPS_DILUTED_TAG, unit="USD/shares", end=end, accession=accession)
    except px.XbrlError:
        if tagged is None:
            raise
        ni = eps = None                 # conflit : cette preuve est sans avis, l'etiquette reste lisible
    if tagged is None:
        r = implied_diluted_shares(ni.value if ni else None, eps.value if eps else None)
        return SharesResult(r.value, r.method, accession, filed, r.max_rounding_error)
    v = ss.judge(tagged.value, net_income=ni.value if ni else None, eps=eps.value if eps else None,
                 cover=ss.cover_in_filing(cf, accession))
    if v.suspect:
        return SharesResult(None, ss.SUSPECT, accession, filed, raw_value=tagged.value)
    if v.scale is not None:
        return SharesResult(v.value, f"tagged_rescaled_{v.scale}", accession, filed, 0.0,
                            raw_value=tagged.value, verified=True)
    return SharesResult(tagged.value, "tagged", accession, filed, 0.0, verified=v.verified)


# ------------------------------------------------------------------ actions diluees (REGISTER S44.4)
BASIC_AND_DILUTED_SHARES_TAG = "WeightedAverageNumberOfShareOutstandingBasicAndDiluted"
EPS_BASIC_AND_DILUTED_TAG = "EarningsPerShareBasicAndDiluted"
BASIC_SHARES_TAG = "WeightedAverageNumberOfSharesOutstandingBasic"
COVER_RATIO_MAX = 20.0           # S44.4.3 : [1/20 ; 20] du nombre d'actions de la page de garde du meme depot
DILUTED_TO_BASIC_MIN = 0.5       # S44.4.4 : diluees < 50 % des actions de base du meme depot
IMPLAUSIBLE = "diluted_shares_implausible"
BASIC_AND_DILUTED = "_basic_and_diluted"      # suffixe de methode d'une valeur lue par S44.4.1
BASIC_SHARES_PROOF = "basic_shares"           # preuve d'un lien de split par les actions de base (S44.4.2)


def tag_in_filing(cf: px.CompanyFacts, tag: str, unit: str, accession: str) -> bool:
    """La balise a au moins un fait (toute periode) dans ce depot."""
    return any(f.accession == accession for f in cf.facts.get(("us-gaap", tag), {}).get(unit, ()))


def near_cover(cf: px.CompanyFacts, value: float, accession: str) -> bool:
    """S44.4.3 : rapport a la page de garde du meme depot dans [1/20 ; 20] ; page de garde absente : non."""
    cover = ss.cover_in_filing(cf, accession)
    return (cover is not None and cover > 0 and value > 0
            and 1 / COVER_RATIO_MAX <= value / cover <= COVER_RATIO_MAX)


def eps_in_filing(cf: px.CompanyFacts, end: date, accession: str) -> px.Fact | None:
    """BPA dilue du depot ; ``EarningsPerShareBasicAndDiluted`` seulement si la balise diluee est absente du depot."""
    eps = px.fact_in_filing(cf, EPS_DILUTED_TAG, unit="USD/shares", end=end, accession=accession)
    if eps is None and not tag_in_filing(cf, EPS_DILUTED_TAG, "USD/shares", accession):
        eps = px.fact_in_filing(cf, EPS_BASIC_AND_DILUTED_TAG, unit="USD/shares", end=end, accession=accession)
    return eps


def eps_basic_and_diluted(cf: px.CompanyFacts, end: date, *, policy: px.Policy = "first_filed",
                          as_of: date | None = None) -> px.Fact | None:
    """S44.4.1 : BPA ``BasicAndDiluted`` de l'exercice, depot sans balise de BPA dilue ; conflit : None."""
    try:
        fact = px.annual_series(cf, EPS_BASIC_AND_DILUTED_TAG, unit="USD/shares", policy=policy,
                                as_of=as_of).get(end)
    except px.XbrlError:
        return None
    if fact is None or tag_in_filing(cf, EPS_DILUTED_TAG, "USD/shares", fact.accession):
        return None
    return fact


def _basic_and_diluted_in_filing(cf: px.CompanyFacts, end: date, accession: str, filed: date) -> SharesResult:
    """S44.4.1 et 3 : actions d'UN depot par ``...BasicAndDiluted`` (balise diluee absente du depot), ou resultat net /
    BPA ``BasicAndDiluted`` ; ignorees hors de [1/20 ; 20] de la page de garde du depot ou sans page de garde."""
    none = SharesResult(None, "unavailable")
    try:
        tagged = None
        if not tag_in_filing(cf, DILUTED_SHARES_TAG, "shares", accession):
            tagged = px.fact_in_filing(cf, BASIC_AND_DILUTED_SHARES_TAG, unit="shares", end=end, accession=accession)
        eps = eps_in_filing(cf, end, accession)
        ni = next((f for tag in NET_INCOME_CHAIN
                   if (f := px.fact_in_filing(cf, tag, unit="USD", end=end, accession=accession))), None)
    except px.XbrlError:
        return none
    if tagged is None and (eps is None or eps.tag != EPS_BASIC_AND_DILUTED_TAG):
        return none                      # rien que la regle actuelle n'ait deja lu
    if tagged is None:
        r = implied_diluted_shares(ni.value if ni else None, eps.value)
        result = SharesResult(r.value, r.method + BASIC_AND_DILUTED, accession, filed, r.max_rounding_error)
    else:
        v = ss.judge(tagged.value, net_income=ni.value if ni else None, eps=eps.value if eps else None,
                     cover=ss.cover_in_filing(cf, accession))
        if v.value is None:
            return none
        method = ("tagged" if v.scale is None else f"tagged_rescaled_{v.scale}") + BASIC_AND_DILUTED
        result = SharesResult(v.value, method, accession, filed, 0.0,
                              raw_value=tagged.value if v.scale is not None else None, verified=v.verified)
    if result.value is None or not near_cover(cf, result.value, accession):
        return none
    return result


def _basic_and_diluted_shares(cf: px.CompanyFacts, end: date, orig_acc: str, orig_filed: date,
                              as_of: date | None) -> SharesResult | None:
    """S44.4.1 : le 10-K d'origine d'abord, puis les depots posterieurs qui rapportent l'exercice, comme la regle actuelle."""
    pool: dict[str, tuple[date, set[date]]] = {}
    for tag, unit in ((BASIC_AND_DILUTED_SHARES_TAG, "shares"), (EPS_BASIC_AND_DILUTED_TAG, "USD/shares")):
        for acc, (filed, values) in px.annual_filings(cf, tag, unit=unit, as_of=as_of).items():
            pool.setdefault(acc, (filed, set()))[1].update(values)
    later = [(acc, filed) for acc, (filed, ends) in sorted(pool.items(), key=lambda kv: (kv[1][0], kv[0]))
             if acc != orig_acc and filed >= orig_filed and end in ends]
    for acc, filed in [(orig_acc, orig_filed), *later]:
        r = _basic_and_diluted_in_filing(cf, end, acc, filed)
        if r.value is not None:
            return r if acc == orig_acc else dataclasses.replace(r, method=r.method + "_later_filing")
    return None


def plausible(cf: px.CompanyFacts, end: date, r: SharesResult) -> SharesResult:
    """S44.4.4 : actions <= 0, ou diluees < 50 % des actions de base du meme depot (base mise a l'echelle de la valeur
    rendue, S20) : null ``diluted_shares_implausible``."""
    if r.value is None:
        return r
    bad = SharesResult(None, IMPLAUSIBLE, r.accession, r.filed, raw_value=r.value)
    if r.value <= 0:
        return bad
    try:
        basic = px.fact_in_filing(cf, BASIC_SHARES_TAG, unit="shares", end=end, accession=r.accession)
    except px.XbrlError:
        return r
    if basic is None or basic.value <= 0:
        return r
    scale = r.value / r.raw_value if r.raw_value else 1.0
    return bad if r.value < DILUTED_TO_BASIC_MIN * basic.value * scale else r


def diluted_shares_by_year(
    cf: px.CompanyFacts,
    *,
    as_of: date | None = None,
    ends_to_filing: Mapping[date, tuple[str, date]] | None = None,
) -> dict[date, SharesResult]:
    """Actions diluees totales par exercice, dans la base de split du depot qui les donne.

    Exercices et 10-K d'origine : ``ends_to_filing`` (defaut : ancre chiffre d'affaires,
    comme financials_10y). PAS le resultat net : Keysight ne tague `NetIncomeLoss` que
    depuis 2024, et l'ancrage sur le resultat net perdait FY2019-2021 et datait FY2022
    du 10-K de 2024.

    D'abord le 10-K D'ORIGINE. S'il ne permet pas le calcul (BPA tague par classe
    seulement), le premier 10-K POSTERIEUR qui rapporte l'exercice (actions ou BPA) :
    ``filed`` dit alors honnetement quand la valeur est devenue connue. Jamais de
    melange de deux depots dans un meme quotient.
    """
    if ends_to_filing is None:
        rev = px.resolve_chain(cf, px.CHAINS["revenue"], unit="USD", as_of=as_of)
        ends_to_filing = {e: (f.accession, f.filed) for e, f in rev.items()}
    pool: dict[str, tuple[date, set[date]]] = {}
    for tag, unit in ((DILUTED_SHARES_TAG, "shares"), (EPS_DILUTED_TAG, "USD/shares")):
        for acc, (filed, values) in px.annual_filings(cf, tag, unit=unit, as_of=as_of).items():
            pool.setdefault(acc, (filed, set()))[1].update(values)
    later_filings = sorted(pool.items(), key=lambda kv: (kv[1][0], kv[0]))
    out: dict[date, SharesResult] = {}
    for end, (orig_acc, orig_filed) in ends_to_filing.items():
        result = _shares_in_filing(cf, end, orig_acc, orig_filed)
        if result.value is None:
            suspect = result.method == ss.SUSPECT
            for acc, (filed, ends) in later_filings:
                if acc != orig_acc and filed >= orig_filed and end in ends:
                    try:
                        later = _shares_in_filing(cf, end, acc, filed)
                    except px.XbrlError:
                        if not suspect:
                            raise
                        continue
                    if later.method == ss.SUSPECT and not suspect:
                        suspect, result = True, later                   # S21.2 : raison et valeur brute gardees
                    # apres une etiquette suspecte, seule une valeur prouvee la remplace (S20.3)
                    if later.value is not None and (later.verified or not suspect):
                        result = dataclasses.replace(later, method=later.method + "_later_filing")
                        break
        if result.value is None and result.method != ss.SUSPECT:
            # S44.4.1 et 3 : seulement la ou rien n'est servi ; une valeur deja servie ne change pas
            result = _basic_and_diluted_shares(cf, end, orig_acc, orig_filed, as_of) or result
        out[end] = plausible(cf, end, result)                       # S44.4.4
    return out


# ------------------------------------------------------------------ splits (REGISTER S42.2)
# Chaine des depots annuels ; chaque lien entre deux depots consecutifs est prouve par les actions
# diluees reimprimees (d'abord), sinon par le BPA seul ; un lien non prouve donne un facteur None a
# tous les depots anterieurs, jamais 1 par defaut. Splits 3 pour 2 hors regle (limite dite).

SPLIT_FORMS = frozenset({"10-K", "10-K/A", "20-F", "10-KT", "10-KT/A"})   # S42.2.1
SPLIT_MIN_DAYS = 80                  # periodes comparees : au moins 80 jours
SPLIT_DAYS_SLACK = 15                # memes fins, durees a +/- 15 jours pres
SHARES_ABS_TOL = 0.5                 # |ancien / n - nouveau| <= max(0.5 action ; 0.1 % du nouveau)
SHARES_REL_TOL = 0.001              # ratio n different de 1 (S42.2.2)
SHARES_SAME_REL_TOL = 0.02           # ratio 1, pas de split : max(0.5 action ; 2 % du nouveau) (S42.2 bis)
MAX_ROUNDING_UNIT = 10**6              # unite d'arrondi du chiffre imprime : au plus 10^6 (S42.2 ter)
MAX_SPLIT_SCAN = 100_000              # garde de calcul : entiers essayes au plus
UNIT_POWERS = (1e3, 1e6, 1e9, 1e12)  # puissances de 1 000 : etiquette d'unite (S20), jamais un split

Period = tuple[date, int]            # (fin, duree en jours)


@dataclass(frozen=True)
class SplitLink:
    before_filing: str
    after_filing: str
    ratio: float | None   # actions apres / avant : 20 pour un 20:1, 1/30 pour un 1 pour 30 ; None : non prouve
    proof: str            # shares | eps ; sinon cause : no_common_period, no_proof, restated, ambiguous, conflict


def _eps_explains(pairs: Sequence[tuple[float, float]], t: float) -> bool:
    """Chaque comparatif s'explique par t et l'arrondi au cent des deux BPA publies."""
    return all(abs(o / t - nw) <= CENT * (1 + 1 / t) + 1e-12 for o, nw in pairs)


def _split_ratio(old: Mapping[Hashable, float], new: Mapping[Hashable, float]) -> float | None:
    """Rapport de split lu dans le BPA entre deux depots (n >= 2), ou None (pas de split / indetermine).

    Un rapport t (entier n ou 1/n) est retenu si CHAQUE comparatif s'explique par t et
    l'arrondi au cent des deux BPA publies : |ancien / t - nouveau| <= CENT x (1 + 1/t).
    (NVIDIA 10:1 en 2024 : 1.74 -> 0.17 donne 10.24, 11.93 -> 1.19 donne 10.03 ; un
    critere relatif a 1 % rejetait ce split.) Les rapports voisins (n-1, n+1) ne doivent
    PAS expliquer les comparatifs : sinon indetermine -> None. Splits 3:2 non geres."""
    pairs = [
        (old[k], new[k]) for k in old.keys() & new.keys()
        if abs(old[k]) >= MIN_EPS_FOR_SPLIT and abs(new[k]) >= MIN_EPS_FOR_SPLIT
    ]
    if not pairs or any(o / n <= 0 for o, n in pairs):
        return None
    mid = statistics.median(o / n for o, n in pairs)
    n = round(mid) if mid > 1 else round(1 / mid)
    if n < 2:
        return None                    # rapport proche de 1 : pas de split

    def ratio(m: int) -> float:
        return float(m) if mid > 1 else 1.0 / m

    if not _eps_explains(pairs, ratio(n)):
        return None                    # comparatifs incoherents ou non entiers : retraitement
    if _eps_explains(pairs, ratio(n - 1) if n > 2 else 1.0) or _eps_explains(pairs, ratio(n + 1)):
        return None                    # BPA trop petits pour trancher entre n-1, n, n+1
    return ratio(n)


def _eps_verdict(pairs: Sequence[tuple[float, float]]) -> float | None:
    """S42.2.3 : ce que le BPA seul conclut (actions apres / avant), ou None. Le test de
    ``_split_ratio``, inchange ; ou 1 si 1 explique chaque comparatif et que 2 et 1/2 sont exclus."""
    usable = [(o, n) for o, n in pairs if abs(o) >= MIN_EPS_FOR_SPLIT and abs(n) >= MIN_EPS_FOR_SPLIT]
    if not usable or any(o / n <= 0 for o, n in usable):
        return None
    r = _split_ratio(dict(enumerate(o for o, _ in usable)), dict(enumerate(n for _, n in usable)))
    if r is not None:
        return r
    if _eps_explains(usable, 1.0) and not _eps_explains(usable, 2.0) and not _eps_explains(usable, 0.5):
        return 1.0
    return None


def _rounding_unit(v: float) -> float:
    """S42.2 ter : plus grande puissance de 10 (au plus 10^6) dont le chiffre imprime est multiple ; 1 sinon."""
    if v != int(v):
        return 1.0
    iv, u = int(v), 1
    while u < MAX_ROUNDING_UNIT and iv % (u * 10) == 0:
        u *= 10
    return float(u)


def _shares_tol(o: float, nw: float, t: float) -> float:
    """Tolerance d'un ratio different de 1 (t = ancien / nouveau) : max(0.5 action ; 0.1 % du nouveau ;
    arrondi), arrondi = u_ancien / (2 t) + u_nouveau / 2, soit n u_ancien / 2 + u_nouveau / 2 pour un
    split n pour 1 et u_ancien / (2n) + u_nouveau / 2 pour un 1 pour n (S42.2 ter)."""
    return max(SHARES_ABS_TOL, SHARES_REL_TOL * nw, _rounding_unit(o) / (2 * t) + _rounding_unit(nw) / 2)


def _shares_fit(pairs: Sequence[tuple[float, float]], t: float) -> bool:
    """Ratio n different de 1 : |ancien / t - nouveau| <= tolerance (S42.2.2, S42.2 ter) pour chaque periode commune."""
    return all(abs(o / t - nw) <= _shares_tol(o, nw, t) for o, nw in pairs)


def _shares_same(pairs: Sequence[tuple[float, float]]) -> bool:
    """Ratio 1 (S42.2 bis) : |ancien - nouveau| <= max(0.5 action ; 2 % du nouveau) pour chaque periode commune.
    Les ratios voisins (2, 1/2) sont hors de portee de cette tolerance."""
    return all(abs(o - nw) <= max(SHARES_ABS_TOL, SHARES_SAME_REL_TOL * nw) for o, nw in pairs)


def _integer_range(pairs: Sequence[tuple[float, float]], forward: bool) -> range:
    """Entiers m >= 2 qui peuvent convenir (bornes larges : la tolerance est majoree par la somme de ses
    termes). ``forward`` : t = 1/m (split m pour 1), sinon t = m (1 pour m)."""
    lo, hi = 2.0, math.inf
    for o, nw in pairs:
        uo, c = _rounding_unit(o), SHARES_ABS_TOL + SHARES_REL_TOL * nw + _rounding_unit(nw) / 2
        if forward:                                    # |o m - nw| <= c + uo m / 2
            lo = max(lo, (nw - c) / (o + uo / 2))
            hi = min(hi, (nw + c) / (o - uo / 2))
        else:                                          # |o / m - nw| <= c + uo / (2 m)
            lo = max(lo, (o - uo / 2) / (nw + c))
            hi = min(hi, (o + uo / 2) / (nw - c) if nw > c else math.inf)
    if hi == math.inf or hi < lo:
        return range(0)
    return range(max(2, math.ceil(lo)), min(math.floor(hi), math.ceil(lo) + MAX_SPLIT_SCAN) + 1)


def _shares_verdict(pairs: Sequence[tuple[float, float]]) -> tuple[str, float | None]:
    """S42.2.2, S42.2 bis et ter : (verdict, t) avec t = ancien / nouveau (n ou 1/n). ``none`` : aucune periode
    commune ; ``proven`` 1 : memes actions a 2 % pres ; ``unit`` : une puissance de 1 000 explique (S20,
    jamais un split) ; ``proven`` n : un seul entier different de 1 convient ; ``ambiguous`` : plusieurs ;
    ``restated`` : aucun."""
    pairs = [(o, n) for o, n in pairs if o > 0 and n > 0]
    if not pairs:
        return "none", None
    if _shares_same(pairs):
        return "proven", 1.0
    for p in UNIT_POWERS:
        for t in (p, 1 / p):
            if _shares_fit(pairs, t):
                return "unit", t
    fits: list[float] = []
    for forward in (True, False):
        for m in _integer_range(pairs, forward):
            t = 1.0 / m if forward else float(m)
            if _shares_fit(pairs, t):
                fits.append(t)
                if len(fits) > 1:
                    return "ambiguous", None
    if not fits:
        return "restated", None
    return "proven", fits[0]


def _common_pairs(old: Mapping[Period, float], new: Mapping[Period, float]) -> list[tuple[float, float]]:
    """(ancien, nouveau) des periodes de meme fin et de meme duree a +/- 15 jours pres (>= 80 jours)."""
    by_end: dict[date, list[tuple[int, float]]] = {}
    for (end, days), v in new.items():
        by_end.setdefault(end, []).append((days, v))
    return [(o, n) for (end, days), o in sorted(old.items())
            for d, n in by_end.get(end, ()) if abs(d - days) <= SPLIT_DAYS_SLACK]


def _link(eps_pairs: Sequence[tuple[float, float]],
          share_pairs: Sequence[tuple[float, float]]) -> tuple[float | None, str]:
    """S42.2.2-4 : (actions apres / avant, preuve) d'un lien, ou (None, cause)."""
    kind, t = _shares_verdict(share_pairs)
    ev = _eps_verdict(eps_pairs)
    if kind == "proven":
        r = 1.0 / t
        if ev is not None and not math.isclose(ev, r, rel_tol=1e-9):
            return None, "conflict"             # BPA et actions donnent des splits differents
        return (1.0 if t == 1.0 else r), "shares"
    if kind in ("restated", "ambiguous"):
        return None, kind                       # actions comparables sans un seul n : retraitement sans preuve
    if ev is not None:                          # sans actions comparables (aucune, ou etiquette d'unite)
        return ev, "eps"
    if not eps_pairs and kind == "none":
        return None, "no_common_period"
    return None, "no_proof"                     # BPA ambigu, retraite ou trop petit


def chain_filings(cf: px.CompanyFacts, tag: str, unit: str, *,
                  as_of: date | None = None) -> dict[str, tuple[date, dict[Period, float]]]:
    """Par depot de la chaine (formes ``SPLIT_FORMS``) : (date de depot, {(fin, jours): valeur}) des
    periodes d'au moins 80 jours. Deux valeurs differentes pour la meme periode dans le meme depot
    (dimension aplatie) : la periode n'est pas une preuve, elle est retiree."""
    out: dict[str, tuple[date, dict[Period, float]]] = {}
    dropped: set[tuple[str, Period]] = set()
    for f in cf.facts.get(("us-gaap", tag), {}).get(unit, ()):
        if f.form not in SPLIT_FORMS or f.days is None or f.days < SPLIT_MIN_DAYS:
            continue
        if as_of is not None and f.filed > as_of:
            continue
        values = out.setdefault(f.accession, (f.filed, {}))[1]
        key = (f.end, f.days)
        if key in values and values[key] != f.value:
            dropped.add((f.accession, key))
        values.setdefault(key, f.value)
    for acc, key in dropped:
        out[acc][1].pop(key, None)
    return dict(sorted(out.items(), key=lambda kv: (kv[1][0], kv[0])))


def _guarded(cf: px.CompanyFacts, filings: dict[str, tuple[date, dict[Period, float]]], without: tuple[str, str] | None,
             guard: bool) -> dict[str, tuple[date, dict[Period, float]]]:
    """Depots d'une balise S44.4 : sans la balise ``without`` (balise, unite) dans le depot ; valeurs hors de
    [1/20 ; 20] de la page de garde du depot ignorees si ``guard`` (S44.4.3)."""
    out = {}
    for acc, (d, values) in filings.items():
        if without is not None and tag_in_filing(cf, *without, acc):
            continue
        kept = {k: v for k, v in values.items() if not guard or near_cover(cf, v, acc)}
        if kept:
            out[acc] = (d, kept)
    return out


def _chain(cf: px.CompanyFacts, as_of: date | None, extended: bool = True):
    """Depots de la chaine. ``extended`` (S44.4.1) : un depot sans balise diluee y entre par ``...BasicAndDiluted``
    (actions gardees par la page de garde, S44.4.3)."""
    eps = chain_filings(cf, EPS_DILUTED_TAG, "USD/shares", as_of=as_of)
    shares = chain_filings(cf, DILUTED_SHARES_TAG, "shares", as_of=as_of)
    if extended:
        eps |= _guarded(cf, chain_filings(cf, EPS_BASIC_AND_DILUTED_TAG, "USD/shares", as_of=as_of),
                        (EPS_DILUTED_TAG, "USD/shares"), guard=False)
        shares |= _guarded(cf, chain_filings(cf, BASIC_AND_DILUTED_SHARES_TAG, "shares", as_of=as_of),
                           (DILUTED_SHARES_TAG, "shares"), guard=True)
    filed = {acc: d for acc, (d, _) in eps.items()} | {acc: d for acc, (d, _) in shares.items()}
    order = sorted(filed, key=lambda acc: (filed[acc], acc))
    return eps, shares, filed, order


def split_chain(cf: px.CompanyFacts, *, as_of: date | None = None, extended: bool = True) -> list[SplitLink]:
    """Liens entre depots consecutifs de la chaine (BPA dilue ou actions diluees), dans l'ordre de depot. ``extended``
    (S44.4.2) : un lien que ni les diluees ni le BPA ne prouvent (hors conflit) peut l'etre par les actions de base
    seules (gardees par la page de garde)."""
    eps, shares, _, order = _chain(cf, as_of, extended)
    basic = (_guarded(cf, chain_filings(cf, BASIC_SHARES_TAG, "shares", as_of=as_of), None, guard=True)
             if extended else {})
    links = []
    for a, b in itertools.pairwise(order):
        ep = _common_pairs(eps[a][1], eps[b][1]) if a in eps and b in eps else []
        sp = _common_pairs(shares[a][1], shares[b][1]) if a in shares and b in shares else []
        ratio, proof = _link(ep, sp)
        if ratio is None and proof != "conflict" and a in basic and b in basic:
            r, _ = _link([], _common_pairs(basic[a][1], basic[b][1]))
            if r is not None:
                ratio, proof = r, BASIC_SHARES_PROOF
        links.append(SplitLink(a, b, ratio, proof))
    return links


def _factors(cf: px.CompanyFacts, as_of: date | None, extended: bool) -> dict[str, float | None]:
    _, _, _, order = _chain(cf, as_of, extended)
    links = split_chain(cf, as_of=as_of, extended=extended)
    out: dict[str, float | None] = {}
    if not order:
        return out
    factor: float | None = 1.0
    out[order[-1]] = factor
    for link in reversed(links):
        factor = None if factor is None or link.ratio is None else factor * link.ratio
        out[link.before_filing] = factor
    return {acc: out[acc] for acc in order}


def split_factors_by_filing(cf: px.CompanyFacts, *, as_of: date | None = None) -> dict[str, float | None]:
    """Par depot de la chaine : facteur qui convertit une quantite d'actions de la base de ce
    depot vers la base du dernier depot connu a ``as_of`` (multiplier les actions, diviser le
    BPA). None : un lien non prouve separe ce depot du dernier (S42.2.4). S44.4 : chaine etendue,
    mais un facteur deja connu sans elle ne change pas (S44.4.3)."""
    old = _factors(cf, as_of, extended=False)
    new = _factors(cf, as_of, extended=True)
    return {acc: old[acc] if old.get(acc) is not None else f for acc, f in new.items()}


def factor_for(cf: px.CompanyFacts, accession: str, filed: date,
               factors: Mapping[str, float | None]) -> float | None:
    """Facteur d'un depot hors de la chaine : celui du dernier depot de la chaine anterieur
    ou egal (un split n'existe dans les comptes qu'a partir du depot qui le montre).
    Aucun depot anterieur -> None : seul ce champ (actions en base recente) reste
    inconnu, le titre n'est pas perdu (H3-A3). Un facteur None se propage (S42.2.4)."""
    if accession in factors:
        return factors[accession]
    _, _, dates, order = _chain(cf, None)
    prior = [acc for acc in order if dates[acc] <= filed and acc in factors]
    if not prior:
        return None
    return factors[prior[-1]]


def split_factors_to_latest(cf: px.CompanyFacts, *, as_of: date | None = None) -> dict[date, float | None]:
    """Par exercice : facteur de la base du 10-K d'origine (celui du BPA first_filed)
    vers la base du dernier depot connu a ``as_of``."""
    factors = split_factors_by_filing(cf, as_of=as_of)
    return {
        end: factor_for(cf, eps.accession, eps.filed, factors)
        for end, eps in px.annual_series(cf, EPS_DILUTED_TAG, unit="USD/shares", as_of=as_of).items()
    }


# ------------------------------------------------------------------ faits dimensionnels du 10-K

BALANCE_SHEET_LOCATION_AXIS = "us-gaap:BalanceSheetLocationAxis"
SPLIT_SUM_TOLERANCE = 0.005           # courant + non courant = total publie, a 0.5 % (H1)


def finance_lease_split(facts, end: date) -> tuple[float, float] | None:
    """(courant, non courant) de la location-financement a ``end`` depuis les faits d'un
    10-K (``InstanceFact``), ou None.

    1. Elements non dimensionnes ``FinanceLeaseLiabilityCurrent`` / ``...Noncurrent`` ;
    2. sinon ``FinanceLeaseLiability`` ventile sur le SEUL axe ``BalanceSheetLocationAxis``
       (ex. Microsoft : "autres passifs courants" / "autres passifs non courants") ; le
       membre est classe par son nom (``Noncurrent`` avant ``Current``), un membre ni
       courant ni non courant -> None.
    Accepte seulement si courant + non courant = total non dimensionne (0.5 %).
    """
    at_end = [f for f in facts if f.end == end and f.start is None and f.unit == "USD" and f.taxonomy == "us-gaap"]

    def plain(name: str) -> float | None:
        vals = {f.value for f in at_end if f.name == name and not f.dims}
        return vals.pop() if len(vals) == 1 else None

    total = plain(FINANCE_LEASE_TOTAL)
    if total is None:
        return None
    current, noncurrent = plain(FINANCE_LEASE_CURRENT), plain(FINANCE_LEASE_NONCURRENT)
    if current is None or noncurrent is None:
        current = noncurrent = 0.0
        located = [f for f in at_end if f.name == FINANCE_LEASE_TOTAL and f.dims
                   and len(f.dims) == 1 and f.dims[0][0] == BALANCE_SHEET_LOCATION_AXIS]
        if not located or len({f.dims for f in located}) != len(located):
            return None                       # absent, ou meme membre deux fois (ambigu)
        for f in located:
            member = f.dims[0][1]
            if "Noncurrent" in member:
                noncurrent += f.value
            elif "Current" in member:
                current += f.value
            else:
                return None
    if abs(current + noncurrent - total) > SPLIT_SUM_TOLERANCE * abs(total):
        return None
    return current, noncurrent


# ------------------------------------------------------------------ absent ou zero ?
# companyfacts ne dit pas "zero" : un element absent peut etre non tague, ou tague par une
# extension de la societe (exclue de companyfacts). L'instance XBRL du depot contient TOUT.
# Regle (REGISTER, amendement 2026-12-07) : aucun fait NON dimensionnel, a la date de
# bilan, en USD, NON NUL, dont le nom evoque un emprunt -> emprunts = 0. Le moindre fait
# non nul de ce type que le mappage ne sait pas lire -> la valeur reste inconnue.
BORROWING_NAME = re.compile(
    r"Debt|Borrowing|NotesPayable|LoansPayable|LineOfCredit|CreditFacilit|ConvertibleNotes|"
    r"SeniorNotes|CommercialPaper", re.IGNORECASE)
NOT_BORROWING_NAME = re.compile(
    r"Securit|Receivable|Investment|Issuance|Discount|Premium|FairValue|Capacity|Maturit|"
    r"Interest|Covenant|Extinguish|Proceeds|Repayment|Payment|Amortiz|Expense|Income|Gain|"
    r"Loss|Rate|Percentage|Weighted|Remaining|Available|Increase|Decrease|Fee|Collateral",
    re.IGNORECASE)
SECURITIES_NAME = re.compile(
    r"ShortTermInvestments|MarketableSecurities|AvailableForSale|HeldToMaturity|"
    r"TradingSecurities|InvestmentsCurrent|TimeDeposits", re.IGNORECASE)

# S5: closed list, us-gaap, exact name (moved from balance_structure, S53.3: one list for both routes)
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


def _balance_facts(facts, end: date):
    return [f for f in facts if f.start is None and f.end == end and f.unit == "USD" and not f.dims]


# 0.1.38 D1: an instance proves an absence only when it prints the balance sheet of that date.
NO_BALANCE_SHEET = "balance_sheet_not_in_filing"
BALANCE_SHEET_TOTALS = ("Assets", "LiabilitiesAndStockholdersEquity")


def balance_sheet_printed(facts, end: date) -> bool:
    """True when the instance holds a plain us-gaap USD balance total (Assets or L+E) at ``end``."""
    return any(f.taxonomy == "us-gaap" and f.name in BALANCE_SHEET_TOTALS for f in _balance_facts(facts, end))


def no_borrowings_reported(facts, end: date) -> bool:
    return not any(
        f.value != 0 and BORROWING_NAME.search(f.name) and not NOT_BORROWING_NAME.search(f.name)
        for f in _balance_facts(facts, end)
    )


# Dette taguee seulement par dimension (REGISTER 0.1.13, D1 a D3) : liste fermee, taxonomie us-gaap, nom exact.
DIMENSIONAL_BORROWING_NAMES = frozenset({
    "LongTermDebt", "LongTermDebtCurrent", "LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations",
    "LongTermDebtAndCapitalLeaseObligationsCurrent",
    "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities", "DebtAndCapitalLeaseObligations",
    "DebtLongtermAndShorttermCombinedAmount", "DebtCurrent", "DebtInstrumentCarryingAmount",
    "ShortTermBorrowings", "CommercialPaper", "NotesPayable", "NotesPayableCurrent", "LongTermNotesPayable",
    "NotesPayableToBank", "LoansPayable", "LoansPayableCurrent", "LongTermLoansPayable", "LoansPayableToBank",
    "OtherLoansPayableCurrent", "OtherLoansPayableLongTerm", "SeniorNotes", "SeniorLongTermNotes",
    "SecuredDebt", "UnsecuredDebt", "UnsecuredLongTermDebt", "NonRecourseDebt", "ConvertibleDebt",
    "ConvertibleDebtCurrent", "ConvertibleDebtNoncurrent", "ConvertibleNotesPayable",
    "ConvertibleNotesPayableCurrent", "ConvertibleLongTermNotesPayable", "LineOfCredit",
    "LongTermLineOfCredit", "OtherLongTermDebtCurrent", "OtherLongTermDebtNoncurrent",
})
DIMENSIONAL_DEBT_METHOD = "borrowings_only_by_dimension"
EQUITY_METHOD_AXIS = "ScheduleOfEquityMethodInvestmentEquityMethodInvesteeNameAxis"
LETTER_OF_CREDIT = ("LetterOfCredit", "LettersOfCredit")


def _local(qname: str) -> str:
    return qname.rpartition(":")[2]          # "us-gaap:X" ou "<uri>:X" -> "X"


def _is_dimensional_borrowing(f) -> bool:
    if not (f.dims and f.start is None and f.unit == "USD" and f.value != 0
            and f.taxonomy == "us-gaap" and f.name in DIMENSIONAL_BORROWING_NAMES):
        return False
    axes = [_local(a) for a, _ in f.dims]
    if any(w in _local(m) for _, m in f.dims for w in LETTER_OF_CREDIT):      # engagement, pas un emprunt
        return False
    if EQUITY_METHOD_AXIS in axes:                                             # dette d'un tiers
        return False
    return not (f.name == "CommercialPaper" and any(a.startswith("FairValue") for a in axes))   # placement


def dimensional_borrowing(facts, end: date):
    """Premier fait bloquant (plus grande valeur absolue ; None s'il n'y en a pas) : solde d'emprunt de la
    liste fermee, non nul, USD, instantane a ``end``, AVEC au moins une dimension (D1 a D3)."""
    best = None
    for f in facts:
        if f.end == end and _is_dimensional_borrowing(f) and (best is None or abs(f.value) > abs(best.value)):
            best = f
    return best


def no_securities_reported(facts, end: date, *, proven_tags: bool = False) -> bool:
    """``proven_tags`` (0.1.13, B6): a name that STARTS with ``RestrictedCash`` is no longer a security
    (DIS: ``RestrictedCashAndInvestmentsCurrent``); ``RestrictedInvestmentsCurrent`` always blocks.
    S53.3: with ``proven_tags``, a non-zero us-gaap fact whose exact name is in ``SECURITIES_LINES`` (the
    names the balance-structure route reads, e.g. ``Investments``) also blocks the zero proof."""
    return not any(
        f.value != 0 and (
            (SECURITIES_NAME.search(f.name) and not (proven_tags and f.name.startswith("RestrictedCash")))
            or (proven_tags and f.taxonomy == "us-gaap" and f.name in SECURITIES_LINES)
        )
        for f in _balance_facts(facts, end)
    )


CASH_TOTAL_WITH_RESTRICTED = "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"
RESTRICTED_CASH_PARTS = ("RestrictedCashCurrent", "RestrictedCashNoncurrent")


def no_other_restricted_cash(facts, end: date, read: Sequence[str] = ()) -> bool:
    """Preuve d'absence (0.1.13, B5) : aucun fait de bilan (instant a ``end``, USD, non dimensionne,
    extensions comprises) non nul dont le nom contient ``Restricted`` et ``Cash``, hors le total et les
    parts deja lues (``read``). Une variation de periode (flux) n'est pas un solde."""
    skip = {CASH_TOTAL_WITH_RESTRICTED, *read}
    return not any(
        f.value != 0 and f.name not in skip and "Restricted" in f.name and "Cash" in f.name
        for f in _balance_facts(facts, end)
    )


def no_minority_interest_reported(facts, end: date) -> bool:
    """Preuve d'absence (A5.3) : aucun fait MinorityInterest (nom exact) non nul, non dimensionnel."""
    return not any(f.value != 0 and f.name == "MinorityInterest" for f in _balance_facts(facts, end))


def no_preferred_reported(facts, end: date) -> bool:
    """Preuve d'absence (A5.4) : aucun fait non nul dont le nom contient PreferredStock et Value."""
    return not any(
        f.value != 0 and "PreferredStock" in f.name and "Value" in f.name for f in _balance_facts(facts, end)
    )


def complete_noncurrent_debt(debt: DebtResult, facts, end: date) -> DebtResult:
    """Complete ``noncurrent`` (voie 1, location-financement non courante inconnue dans
    companyfacts) depuis les faits du 10-K de la MEME accession. Sinon ``debt`` inchange."""
    if debt.noncurrent is not None or debt.noncurrent_excl_leases is None:
        return debt
    split = finance_lease_split(facts, end)
    if split is None:
        return debt
    return dataclasses.replace(debt, noncurrent=debt.noncurrent_excl_leases + split[1],
                               noncurrent_source="instance_dimensional")
