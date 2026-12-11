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
- Splits (piege 6) : detectes en comparant les comparatifs de deux 10-K consecutifs ;
  un rapport entier coherent (x20, 1/10) est un split, un ecart non entier est un
  retraitement et n'ajuste rien.
"""
from __future__ import annotations

import dataclasses
import itertools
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
    current_debt_proven: bool = False, lease_locations=None,
) -> DebtResult:
    """Dette (REGISTER) a ``end``, TOUTES les composantes lues dans le MEME depot.

    Emprunts (valeur comptable, part courante incluse) + location-financement + emprunts
    court terme. La composante non courante est obligatoire ; une composante courante ou
    court terme non taguee compte 0 et est listee dans ``assumed_zero``.
    ``current_debt_proven`` : preuve S29.11.1 (b) lue par l'appelant ; ``lease_locations`` : S29.11.2.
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
    excl = get(DEBT_NONCURRENT_EXCL_FINANCE_LEASES)
    if excl is not None:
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
        out[end] = result
    return out


# ------------------------------------------------------------------ splits

@dataclass(frozen=True)
class SplitEvent:
    before_filing: Hashable
    after_filing: Hashable
    ratio: float          # actions apres / avant : 20 pour un 20:1, 0.1 pour un 1:10


def _split_ratio(old: Mapping[Hashable, float], new: Mapping[Hashable, float]) -> float | None:
    """Rapport de split entre deux depots, ou None (pas de split / indetermine)."""
    """Un rapport t (entier n ou 1/n) est retenu si CHAQUE comparatif s'explique par t et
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

    def explains(t: float) -> bool:
        return all(abs(o / t - nw) <= CENT * (1 + 1 / t) + 1e-12 for o, nw in pairs)

    if not explains(ratio(n)):
        return None                    # comparatifs incoherents ou non entiers : retraitement
    if explains(ratio(n - 1) if n > 2 else 1.0) or explains(ratio(n + 1)):
        return None                    # BPA trop petits pour trancher entre n-1, n, n+1
    return ratio(n)


def detect_splits(
    filings: Mapping[Hashable, tuple[date, Mapping[Hashable, float]]],
) -> list[SplitEvent]:
    """``filings`` : depot -> (date de depot, {periode: BPA}). Compare chaque depot au
    precedent sur leurs periodes communes."""
    ordered = sorted(filings.items(), key=lambda kv: (kv[1][0], str(kv[0])))
    events = []
    for (prev_id, (_, prev)), (cur_id, (_, cur)) in itertools.pairwise(ordered):
        r = _split_ratio(prev, cur)
        if r is not None:
            events.append(SplitEvent(prev_id, cur_id, r))
    return events


def split_factors_by_filing(cf: px.CompanyFacts, *, as_of: date | None = None) -> dict[str, float]:
    """Par depot annuel : facteur qui convertit une quantite d'actions de la base de ce
    depot vers la base du dernier 10-K connu a ``as_of`` (multiplier les actions,
    diviser le BPA). Les splits se lisent dans les comparatifs de BPA."""
    filings = px.annual_filings(cf, EPS_DILUTED_TAG, unit="USD/shares", as_of=as_of)
    events = detect_splits(filings)
    order = {acc: i for i, acc in enumerate(filings)}
    out: dict[str, float] = {}
    for acc, pos in order.items():
        factor = 1.0
        for e in events:
            if order[e.after_filing] > pos:
                factor *= e.ratio
        out[acc] = factor
    return out


def factor_for(cf: px.CompanyFacts, accession: str, filed: date, factors: Mapping[str, float]) -> float | None:
    """Facteur d'un depot qui ne porte pas de BPA : celui du dernier depot a BPA anterieur
    ou egal (un split n'existe dans les comptes qu'a partir du depot qui le montre).
    Aucun depot a BPA anterieur -> None : seul ce champ (actions en base recente) reste
    inconnu, le titre n'est pas perdu (H3-A3)."""
    if accession in factors:
        return factors[accession]
    eps_filings = px.annual_filings(cf, EPS_DILUTED_TAG, unit="USD/shares")
    prior = [acc for acc, (f, _) in eps_filings.items() if f <= filed and acc in factors]
    if not prior:
        return None
    return factors[prior[-1]]


def split_factors_to_latest(cf: px.CompanyFacts, *, as_of: date | None = None) -> dict[date, float]:
    """Par exercice : facteur de la base du 10-K d'origine (celui du BPA first_filed)
    vers la base du dernier 10-K connu a ``as_of``."""
    factors = split_factors_by_filing(cf, as_of=as_of)
    return {
        end: factors[eps.accession]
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


def _balance_facts(facts, end: date):
    return [f for f in facts if f.start is None and f.end == end and f.unit == "USD" and not f.dims]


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
    """``proven_tags`` (0.1.13, B6) : un nom qui COMMENCE par ``RestrictedCash`` n'est plus un titre
    (DIS : ``RestrictedCashAndInvestmentsCurrent``) ; ``RestrictedInvestmentsCurrent`` bloque toujours."""
    return not any(
        f.value != 0 and SECURITIES_NAME.search(f.name) and not (proven_tags and f.name.startswith("RestrictedCash"))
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
