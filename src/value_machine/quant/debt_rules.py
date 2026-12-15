"""REGISTER S44.1, S44 bis et S44 quater : regles de dette appliquees APRES la preuve de dette (S29.11, S42.3), dans l'ordre gele
D1, D1b, D2, D3, D4a, D4, puis la dette imprimee au bilan quand elle est prouvee (``printed_debt``).
Fonctions pures sur (dette, fichiers du MEME depot : ``debt_filing.DebtFiling``) ; aucune lecture ici.
"""
from __future__ import annotations

import dataclasses
from itertools import combinations

from value_machine.quant import capital_leases
from value_machine.quant import normalizer as nz
from value_machine.quant import printed_debt as pd
from value_machine.quant.debt_filing import (
    DebtFiling,
    close,
    null,
    printed,
    q_name,
    same,
    sheet_line_names,
    with_components,
)
from value_machine.quant.printed_debt import lease_location

# ------------------------------------------------------------------ constantes gelees (S44.1)
SHEET_TOLERANCE = 0.005            # sommes du bilan, total publie, montants negligeables : 0,5 %
OVERLAP_TOLERANCE = 0.0001         # D1b : 0,01 %
COMBINED_TOTAL = "DebtLongtermAndShorttermCombinedAmount"
# D3 : noms qui contiennent aussi les locations, admis quand LTDCLO est la dette non courante comptee
INCLUSIVE_NAMES = frozenset({
    "DebtAndCapitalLeaseObligations", "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities",
    "DebtAndLeaseObligation",
})
CURRENT_DEBT_DUPLICATE_UNCLEAR = "current_debt_duplicate_unclear"
# part courante d'une dette a long terme servie sous une autre balise (Turtle Beach 2024 : ShortTermBorrowings)
DUE_WITHIN_A_YEAR = "LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths"
LONG_TERM_DEBT = "LongTermDebt"                                   # S44quater.1 : veto
BALANCE_SHEET_LINES = "balance_sheet_lines"                       # S44bis.3 : methode de la dette imprimee
LEASES_INSIDE_UNKNOWN = "finance_leases_inside_amount_unknown"

LTDC, LTDCLOC = nz.DEBT_CURRENT, nz.DEBT_CURRENT_INCL_FINANCE_LEASES
LTDN, LTDCLO = nz.DEBT_NONCURRENT_EXCL_FINANCE_LEASES, nz.DEBT_NONCURRENT_INCL_FINANCE_LEASES
LONG_TERM_CURRENT = (LTDC, LTDCLOC)
LEASES = (nz.FINANCE_LEASE_TOTAL, nz.FINANCE_LEASE_CURRENT, nz.FINANCE_LEASE_NONCURRENT)
NONCURRENT = frozenset({LTDN, LTDCLO, nz.NOTES_LONG_TERM, "none_reported_instance",
                        *(t for family in nz.NONCURRENT_DEBT_FAMILIES for t in family)})
# D3 : voies ou FinanceLeaseLiability est ajoutee a la dette (S29.11.2 ; voie 2 et billets : inchangees)
LEASE_ROUTES = ("excl_finance_leases", "noncurrent_components", "none_reported_instance")


def _related(f: DebtFiling, a: str, b: str) -> bool:
    roles = f.read("roles")
    return q_name(a) in nz._descendants(roles, {q_name(b)}) or q_name(b) in nz._descendants(roles, {q_name(a)})


def sheet_total(f: DebtFiling) -> float | None:
    """Somme des lignes de dette du bilan (instance ; ligne sans fait = 0). None : aucune ligne, instance illisible ou
    deux valeurs pour une ligne."""
    names = sheet_line_names(f)
    if not names:
        return None
    facts = f.read("facts")
    return None if facts is None else nz.balance_sheet_lines_total(names, facts, f.end)


# ------------------------------------------------------------------ lecture d'une dette
def _current(debt: nz.DebtResult) -> list[tuple[str, float]]:
    """Composantes a court terme comptees, non nulles, hors location-financement."""
    return [(t, v) for t, v in debt.components if v and t not in NONCURRENT and t not in LEASES]


def _noncurrent_sum(debt: nz.DebtResult) -> float:
    return sum(v for t, v in debt.components if t in NONCURRENT)


def _lease_sum(debt: nz.DebtResult) -> float:
    return sum(v for t, v in debt.components if t in LEASES)


def _versions(debt: nz.DebtResult) -> tuple[float, float]:
    """La dette hors locations et locations comprises."""
    return debt.value - _lease_sum(debt), debt.value


def _renote(debt: nz.DebtResult, f: DebtFiling) -> nz.DebtResult:
    """Les notes qui comparent DebtCurrent aux parts courantes decrivent les parts servies apres D1, D1b ou D2."""
    if debt.note not in (None, nz.CURRENT_DEBT_UNPROVEN, "current_debt_disagrees"):
        return debt
    parts = tuple(_current(debt))
    if any(t == nz.CURRENT_DEBT_TOTAL for t, _ in parts):
        return debt
    kept, note = nz.resolve_current_debt(parts, f.amount(nz.CURRENT_DEBT_TOTAL, debt.accession))
    return dataclasses.replace(debt, note=nz.CURRENT_DEBT_UNPROVEN if kept != parts else note)


def _without(debt: nz.DebtResult, f: DebtFiling, tag: str) -> nz.DebtResult:
    return _renote(with_components(debt, [(t, v) for t, v in debt.components if t != tag]), f)


# ------------------------------------------------------------------ D1
def duplicate_current_part(debt: nz.DebtResult, f: DebtFiling) -> nz.DebtResult:
    """D1 : une composante a court terme egale a la part courante de la dette a long terme, comptee elle aussi."""
    for twin in [t for t, _ in _current(debt) if t not in LONG_TERM_CURRENT]:
        counted = dict(_current(debt))
        part = next((t for t in LONG_TERM_CURRENT if t in counted), None)
        if part is None or debt.value is None:
            break
        if same(counted[twin], counted[part]):
            debt = _one_duplicate(debt, f, twin, part, counted[part])
    return debt


def _one_duplicate(debt: nz.DebtResult, f: DebtFiling, twin: str, part: str, amount: float) -> nz.DebtResult:
    if _related(f, twin, part):                                                   # (a) : le contenant reste
        inner = part if q_name(part) in nz._descendants(f.read("roles"), {q_name(twin)}) else twin
        return _without(debt, f, inner)
    twin_printed, part_printed = printed(f, twin), printed(f, part)
    if twin_printed and part_printed:                                             # (b)
        return debt
    if {twin_printed, part_printed} == {True, False}:                             # (c)
        return _without(debt, f, part if twin_printed else twin)
    once = _without(debt, f, part if twin_printed else twin)                      # (d) : une ligne imprimee reste
    for total in (sheet_total, _combined_total(debt)):
        reference = total(f)
        twice_ok, once_ok = (reference is not None and any(close(reference, v, SHEET_TOLERANCE) for v in _versions(d))
                             for d in (debt, once))
        if twice_ok != once_ok:
            return debt if twice_ok else once
    if amount <= SHEET_TOLERANCE * abs(debt.value):                               # (e)
        return debt
    return null(debt, CURRENT_DEBT_DUPLICATE_UNCLEAR)


def _combined_total(debt: nz.DebtResult):
    return lambda f: f.amount(COMBINED_TOTAL, debt.accession) or None


# ------------------------------------------------------------------ D1b
def overlapping_current_part(debt: nz.DebtResult, f: DebtFiling) -> nz.DebtResult:
    """D1b : le total publie egale la dette sans la part courante de la dette a long terme, et rien d'autre ne
    l'explique. Il faut une seconde ligne courante : sans elle il n'y a pas de recouvrement."""
    current = dict(_current(debt))
    part = next((t for t in LONG_TERM_CURRENT if t in current), None)
    others = [v for t, v in current.items() if t != part]
    total = f.amount(COMBINED_TOTAL, debt.accession)
    if part is None or not others or not total:
        return debt

    def explained_without(v: float) -> bool:
        return any(close(total, served - v, OVERLAP_TOLERANCE) for served in _versions(debt))

    if not explained_without(current[part]) or any(explained_without(v) for v in others):
        return debt
    if any(same(total, served) for served in _versions(debt)):
        return debt
    sheet = sheet_total(f)
    if sheet is not None and any(close(sheet, served, SHEET_TOLERANCE) for served in _versions(debt)):
        return debt
    return _without(debt, f, part)


# ------------------------------------------------------------------ D2 et D3
def missing_current_part(debt: nz.DebtResult, f: DebtFiling) -> tuple[nz.DebtResult, bool]:
    """D2, voie 1 : la part courante publiee sous LTDCLOC seulement. (dette, ligne ajoutee ?)."""
    if nz._route(debt) != "excl_finance_leases" or nz.CURRENT_DEBT_TOTAL in dict(_current(debt)):
        return debt, False
    amount = f.amount(LTDCLOC, debt.accession)
    if not amount or nz._in_filing(f.cf, LTDC, f.end, debt.accession) != (None, False):
        return debt, False
    if any(_related(f, LTDCLOC, t) for t, v in debt.components if v):
        return debt, False
    shown = printed(f, LTDCLOC)
    if shown is None and amount > SHEET_TOLERANCE * abs(debt.value):
        return null(debt, nz.CURRENT_DEBT_LINE_UNPROVEN), False
    if not shown:
        return debt, False
    comps = [(LTDCLOC, amount) if t == LTDC else (t, v) for t, v in debt.components]
    added = with_components(debt, comps, assumed_zero=tuple(t for t in debt.assumed_zero if t != LTDC))
    return _renote(added, f), True


def counted_names(debt: nz.DebtResult, f: DebtFiling) -> set[str]:
    """D3 : noms de lignes dont le montant est deja dans la dette comptee."""
    def worth(tag: str, amount: float) -> bool:
        return same(f.amount(tag, debt.accession), amount)

    names = {t for t, v in debt.components if v and t not in LEASES}
    noncurrent, current = _noncurrent_sum(debt), dict(_current(debt))
    names |= {t for t in (LTDN, LTDCLO) if worth(t, noncurrent)}
    part = next((current[t] for t in LONG_TERM_CURRENT if t in current), 0.0)
    names |= {t for t in LONG_TERM_CURRENT if worth(t, part)}
    if worth(nz.CURRENT_DEBT_TOTAL, sum(current.values())):
        names.add(nz.CURRENT_DEBT_TOTAL)
    return names | INCLUSIVE_NAMES if LTDCLO in names else names


def _unclear_list(locations) -> bool:
    return any(lines is None for lines in (locations or {}).values())


def _lease_split(debt: nz.DebtResult, f: DebtFiling, total: float) -> tuple[float | None, float | None]:
    current, noncurrent = (f.amount(t, debt.accession) for t in (nz.FINANCE_LEASE_CURRENT, nz.FINANCE_LEASE_NONCURRENT))
    if current is None and noncurrent is not None:
        current = total - noncurrent
    if noncurrent is None and current is not None:
        noncurrent = total - current
    return current, noncurrent


def lease_counted_once(debt: nz.DebtResult, f: DebtFiling, *, line_added: bool = False) -> nz.DebtResult:
    """D3 (et la fin de D2, ``line_added``) : la location-financement deja dans une ligne comptee sort une fois."""
    served, inside = dict(debt.components).get(nz.FINANCE_LEASE_TOTAL) or 0.0, debt.leases_inside or 0.0
    total = served + inside
    if nz._route(debt) not in LEASE_ROUTES or total <= 0:
        return debt
    locations = f.read("locations")
    names = counted_names(debt, f)
    in_current, in_noncurrent = (lease_location(locations, part, names) for part in ("current", "noncurrent"))
    if line_added:
        if in_noncurrent is None:
            return null(debt, nz.LEASE_LOCATION_UNCLEAR)
        in_current = in_current is not False              # reputee comprise, sauf liste contraire
    elif (locations is not None and not locations and {LTDN, LTDCLO} <= names
          and served > SHEET_TOLERANCE * abs(debt.value)):
        return null(debt, nz.LEASE_LOCATION_UNCLEAR)     # LTDN = LTDCLO et aucune liste : on ne peut pas savoir
    if not in_current and not in_noncurrent:
        return debt
    current, noncurrent = _lease_split(debt, f, total)
    amount = total if in_current and in_noncurrent else current if in_current else noncurrent
    if amount is None:
        return null(debt, nz.LEASE_LOCATION_UNCLEAR)
    if amount <= 0 or same(amount, inside) or amount < inside:
        return debt
    left = total - amount
    base = _noncurrent_sum(debt)
    note = debt.note
    if ((note == nz.LEASE_LOCATION_UNCLEAR and not _unclear_list(locations) and None not in (in_current, in_noncurrent))
            or (note == "current_debt_may_include_leases" and not left)):
        note = None
    return with_components(debt, [(t, left if t == nz.FINANCE_LEASE_TOTAL else v) for t, v in debt.components],
                 leases_inside=amount, note=note,
                 noncurrent=base if in_noncurrent else None if noncurrent is None else base + noncurrent)


def missing_part_then_leases(debt: nz.DebtResult, f: DebtFiling) -> nz.DebtResult:
    """D2 puis D3 : la ligne ajoutee par D2 change ce que D3 suppose de la location courante."""
    debt, added = missing_current_part(debt, f)
    return debt if debt.value is None else lease_counted_once(debt, f, line_added=added)


# ------------------------------------------------------------------ D4a et D4
def printed_noncurrent_line(debt: nz.DebtResult, f: DebtFiling) -> nz.DebtResult:
    """D4a : le bilan imprime LTDCLO, plus grande, et pas LTDN ; aucune location comptee (Alphabet 2017-2019).
    La valeur servie suit alors la voie 2 (locations comprises) : methode et composantes le disent."""
    comps = dict(debt.components)
    if not comps.get(LTDN) or _lease_sum(debt) or debt.leases_inside:
        return debt
    line = f.amount(LTDCLO, debt.accession)
    if line is None or line <= comps[LTDN] or same(line, comps[LTDN]):
        return debt
    if printed(f, LTDCLO) is not True or printed(f, LTDN) is not False:
        return debt
    swapped = [(LTDCLO, line) if t == LTDN else (t, v) for t, v in debt.components if t not in LEASES]
    if not close(sheet_total(f), sum(v for _, v in swapped), SHEET_TOLERANCE):
        return debt
    return with_components(debt, swapped, method=debt.method.replace("excl_finance_leases", "incl_finance_leases"),
                 assumed_zero=tuple(t for t in debt.assumed_zero if t not in LEASES),
                 noncurrent=line, noncurrent_excl_leases=None, noncurrent_source="companyfacts")


def uncounted_sheet_line(debt: nz.DebtResult, f: DebtFiling) -> bool:
    """D4 (avec S44bis.1) : les lignes de dette du bilan depassent la dette comptee hors location de plus de 0,5 %,
    et l'ecart n'est pas une location (a 0,5 % du montant de CETTE location)."""
    # toutes les lignes du bilan sont deja des composantes : l'ecart est impossible, l'instance n'est pas lue
    if sheet_line_names(f) <= {q_name(t) for t, _ in debt.components}:
        return False
    sheet, counted = sheet_total(f), debt.value - _lease_sum(debt)
    if sheet is None or sheet <= counted + SHEET_TOLERANCE * abs(counted):
        return False
    leases = {f.amount(t, debt.accession) for t in LEASES} | {debt.leases_inside, _lease_sum(debt)}
    return not any(v and abs(sheet - counted - v) <= SHEET_TOLERANCE * abs(v) for v in leases)


# ------------------------------------------------------------------ S44bis.3 : la dette imprimee
def _hidden_current_parts(debt: nz.DebtResult, f: DebtFiling, shown: pd.PrintedDebt):
    """Parts courantes balisees d'une dette a long terme, non imprimees, que les lignes imprimees ne font pas deja."""
    lines = [v for _, v in shown.components if v]
    due = f.amount(DUE_WITHIN_A_YEAR, debt.accession)
    for tag, part in _current(debt):
        if ((tag in LONG_TERM_CURRENT or same(part, due))
                and printed(f, tag) is False and not _sum_of_lines(part, lines)):
            yield tag, part


def _unprinted_current_part(debt: nz.DebtResult, f: DebtFiling, shown: pd.PrintedDebt) -> bool:
    """S44bis.3 (2) : l'ecart est la part courante d'une dette a long terme balisee, non imprimee et logee dans une
    ligne hors dette ; si des lignes de dette imprimees font deja ce montant, elle y est, et l'ecart est un double compte."""
    gap = debt.value - shown.value
    return any(abs(gap - part) <= SHEET_TOLERANCE * part for _, part in _hidden_current_parts(debt, f, shown))


def part_and_other_borrowings(debt: nz.DebtResult, f: DebtFiling, shown: pd.PrintedDebt) -> tuple[str, float] | None:
    """S44quater.1 : l'ecart egale (0,5 % de la somme) la part courante non imprimee PLUS chaque autre emprunt courant
    compte et non imprime. (balise, part) a ajouter seule a la dette imprimee ; None sinon, ou si le total
    ``LongTermDebt`` du depot egale une ligne de dette imprimee (la part y est deja : McDonald's 2025). Un emprunt dont
    l'impression est illisible n'est pas "non imprime" : il ne compte pas dans la somme."""
    gap = debt.value - shown.value
    for tag, part in _hidden_current_parts(debt, f, shown):
        others = [v for t, v in _current(debt) if t != tag and printed(f, t) is False]
        both = part + sum(others)
        if others and abs(gap - both) <= SHEET_TOLERANCE * both:
            total = f.amount(LONG_TERM_DEBT, debt.accession)
            if total and any(same(total, v) for _, v in shown.components if v):
                return None
            return tag, part
    return None


SUM_OF_LINES_MAX = 14                               # au-dela, 2^n sommes : "non trouve" (borne de calcul, pas de regle)


def _sum_of_lines(amount: float, lines: list[float]) -> bool:
    if len(lines) > SUM_OF_LINES_MAX:
        return False
    return any(same(amount, sum(some)) for n in range(1, len(lines) + 1) for some in combinations(lines, n))


def _served_from_sheet(debt: nz.DebtResult, shown: pd.PrintedDebt, part: tuple[str, float] | None = None) -> nz.DebtResult:
    later = "_later_filing" if debt.method.endswith("_later_filing") else ""
    return nz.DebtResult(
        shown.value + (part[1] if part else 0.0), BALANCE_SHEET_LINES + later, debt.accession, debt.filed,
        assumed_zero=(nz.FINANCE_LEASE_TOTAL,) if shown.no_lease_reported else (),
        noncurrent=shown.noncurrent, noncurrent_excl_leases=shown.noncurrent_excl_leases,
        noncurrent_source=BALANCE_SHEET_LINES, components=(*shown.components, *((part,) if part else ())),
        note=LEASES_INSIDE_UNKNOWN if shown.leases_inside_unknown else None, leases_inside=shown.leases_inside)


def printed_debt_decides(debt: nz.DebtResult, f: DebtFiling) -> nz.DebtResult:
    """D4 declenchee : dette imprimee si elle est prouvee, sinon null. D4 non declenchee : la dette imprimee prouvee
    remplace une valeur qui s'en ecarte de plus de 0,5 %, sauf part courante logee hors des lignes de dette ; si l'ecart est
    cette part plus d'autres emprunts non imprimes, la part seule s'ajoute a la dette imprimee (S44quater.1)."""
    missing = uncounted_sheet_line(debt, f)

    def stands(shown: pd.PrintedDebt) -> bool:
        agrees = abs(debt.value - shown.value) <= SHEET_TOLERANCE * abs(debt.value)
        return not missing and (agrees or _unprinted_current_part(debt, f, shown))

    def served(shown: pd.PrintedDebt) -> nz.DebtResult:
        return _served_from_sheet(debt, shown, None if missing else part_and_other_borrowings(debt, f, shown))

    try:
        shown = pd.printed_debt(f)
    except pd.LeaseUnplaced as unplaced:                              # S44ter.1 cherche la place de la location
        placed = None if stands(unplaced.lines) else capital_leases.settle(served(unplaced.lines), f)
        if f.annual and placed is not None and placed.value is not None and placed.note is None:
            return placed
    except pd.NotProven:
        pass
    else:
        return debt if stands(shown) else served(shown)
    return null(debt, nz.DEBT_LINE_NOT_MAPPED) if missing else capital_leases.settle(debt, f)


# ------------------------------------------------------------------ ordre gele
def apply(debt: nz.DebtResult, f: DebtFiling) -> nz.DebtResult:
    """D1, D1b, D2, D3, D4a, D4 et dette imprimee ; s'arrete au premier null. Leve ``Unread`` si un fichier manque."""
    if debt.value is None or not debt.accession:
        return debt
    for rule in (duplicate_current_part, overlapping_current_part, missing_part_then_leases, printed_noncurrent_line,
                 printed_debt_decides):
        debt = rule(debt, f)
        if debt.value is None:
            return debt
    return debt
