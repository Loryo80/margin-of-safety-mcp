"""REGISTER S44bis.2 : dette imprimee = lignes de dette du bilan + locations-financement hors de ces lignes.

Elle n'existe que PROUVEE : bilan unique qui boucle, lignes de dette lues une fois chacune, aucune ligne de passif
restante dont le libelle evoque une dette, et l'emplacement de chaque part de la location etabli. Sinon
``printed_debt`` leve ``NotProven`` avec le motif. Fonction pure sur ``DebtFiling`` ; aucune lecture ici.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from value_machine.quant import debt_filing as df
from value_machine.quant import normalizer as nz

FOOTING_TOLERANCE = 0.001          # chaque sous-total du bilan : 0,1 %
NOTE_TOLERANCE = 0.005             # ligne de location imprimee et montant de la note : 0,5 %
ROOT = f"us-gaap:{nz.LIABILITIES_AND_EQUITY}"
ASSETS = "us-gaap:Assets"
PARTS = ("current", "noncurrent")

EQUITY_NODE = re.compile(r"Equity|Capital(?!ization)")                # fonds propres ; "Capitalization" porte aussi la dette
NOT_EQUITY = re.compile(r"Debt|Borrow|Notes|Loans|Lease|^Liabilities")
ASSET_NAME = re.compile(r"Securit|Receivable|Investment|IssuanceCost|AssetBacked.*Asset|Allowance", re.IGNORECASE)
# S44bis.2 (5) : libelle d'une ligne de passif qui evoque une dette
DEBT_LIKE = re.compile(
    r"\bbonds?\b|\bnotes?\b|\bloans?\b|\bdebt\b|\bborrowings?\b|\bfinancing\b|\bfinance obligations?\b|\boverdrafts?\b"
    r"|\bcredit facilit|\blines? of credit\b|\bmortgages?\b|\bdebentures?\b|\bcommercial paper\b"
    r"|\badvances?\b(?=.*\b(?:related|affiliate|shareholder|stockholder|officer|director))", re.IGNORECASE)
NOT_A_LOAN = re.compile(r"\bleases?\b|\bequity\b|\bstock\b", re.IGNORECASE)
LOAN_WORD = re.compile(r"debt|borrow|loan|notes? pay", re.IGNORECASE)
# S44bis.2 (6) et (7) : locations-financement, au nom ou au libelle
LEASE_NAME = re.compile(r"(?:Financ(?:e|ing)|Capital(?:ized)?)(?:And\w+)?Leases?\w*(?:Liabilit|Obligation)", re.IGNORECASE)
NOT_A_LEASE_BALANCE = re.compile(
    r"Operating|Debt|Borrow|Notes|Undiscounted|Interest|Imputed|Deferred|Asset|Incurred|Payment|Due|Maturit|Incre|Decre"
    r"|Minimum|RightOfUse|Excess", re.IGNORECASE)
LEASE_LABEL = re.compile(r"\b(?:capital(?:ized)?|financ(?:e|ing))\b.*\bleases?\b|\bleases?\b.*\bfinancing\b", re.IGNORECASE)
LEASE_WORD = re.compile(r"\bleases?\b", re.IGNORECASE)
NOT_FINANCE_LEASE = re.compile(r"operating|right.of.use", re.IGNORECASE)
NOT_A_LIABILITY = re.compile(r"Asset|Property|Receivable|Investment")
FINANCE_LEASES = (nz.FINANCE_LEASE_TOTAL, nz.FINANCE_LEASE_CURRENT, nz.FINANCE_LEASE_NONCURRENT)
CAPITAL_LEASES = ("CapitalLeaseObligations", "CapitalLeaseObligationsCurrent", "CapitalLeaseObligationsNoncurrent")
CAPITAL_LEASE_PRESENT_VALUE = "CapitalLeasesFutureMinimumPaymentsPresentValueOfNetMinimumPayments"
LONG_TERM_NAMES = (nz.DEBT_NONCURRENT_EXCL_FINANCE_LEASES, nz.DEBT_NONCURRENT_INCL_FINANCE_LEASES, nz.DEBT_CURRENT,
                   nz.DEBT_CURRENT_INCL_FINANCE_LEASES, nz.CURRENT_DEBT_TOTAL)
TOTAL_NAMES = frozenset(q.partition(":")[2] for q in nz.LIABILITY_TOTALS)


class NotProven(Exception):
    """Motif pour lequel la dette imprimee n'existe pas."""


class LeaseUnplaced(NotProven):
    """Tout est prouve sauf la place d'une location dont seule la valeur actuelle est balisee (S44bis.2 point 7,
    precise par S44ter.1). ``lines`` : la dette imprimee sans elle."""

    def __init__(self, lines: PrintedDebt) -> None:
        super().__init__("capital_lease_unplaced")
        self.lines = lines


@dataclass(frozen=True)
class PrintedDebt:
    value: float
    components: tuple[tuple[str, float], ...]     # lignes du bilan, puis locations hors de ces lignes
    noncurrent: float | None                      # None : bilan non classe, ou part non courante inconnue
    noncurrent_excl_leases: float | None          # base quand seule la part des locations manque
    leases_inside: float | None                   # locations deja dans les lignes ; None : aucune, ou montant inconnu
    leases_inside_unknown: bool                   # les lignes disent en contenir, sans montant separable
    no_lease_reported: bool                       # hypothese S44bis.2 (7)


# ------------------------------------------------------------------ bilan
def _equity(qname: str) -> bool:
    name = nz._local(qname)
    return bool(EQUITY_NODE.search(name)) and not NOT_EQUITY.search(name)


class _Sheet:
    """Bilan unique d'un depot : arbre de calcul, valeurs a la cloture et libelles imprimes."""

    def __init__(self, f: df.DebtFiling) -> None:
        self.roles = f.read("roles")
        self.children: dict[str, set[str]] = {}
        for a in nz._balance_sheet_arcs(self.roles):
            self.children.setdefault(a.parent, set()).add(a.child)
        if ROOT not in self.children:                                 # bilan non unique, illisible ou sans total
            raise NotProven("no_single_balance_sheet")
        values = df.sheet_values(f)
        if values is None:
            raise NotProven("instance_unreadable")
        self.values = values
        self._foot(ROOT, frozenset())
        labels = f.sheet_labels()
        if labels is None:
            raise NotProven("no_single_balance_sheet")
        self.labels = labels
        self.liabilities, self.current = self.under(ROOT), self.under(nz.LIABILITIES_CURRENT)

    def value(self, qname: str) -> float | None:
        """Valeur unique a la cloture ; absente : None. Deux valeurs : rien n'est prouve."""
        found = self.values.get(df.value_key(qname), ())
        if len(found) > 1:
            raise NotProven("two_values")
        return next(iter(found), None)

    def amount(self, tag: str) -> float | None:
        """Montant d'une note ; absent ou en conflit : None."""
        found = self.values.get((True, tag), ())
        return next(iter(found)) if len(found) == 1 else None

    def texts(self, qname: str) -> list[str]:
        return df.plain(self.labels.get(qname, ()))

    def side(self, qname: str) -> str:
        return "current" if qname in self.current else "noncurrent"

    def under(self, root: str) -> set[str]:
        """Descendants de ``root`` dans le bilan, sans les fonds propres."""
        out: set[str] = set()
        frontier = {root}
        while frontier:
            frontier = {c for p in frontier for c in self.children.get(p, ()) if not _equity(c)} - out
            out |= frontier
        return out

    def _foot(self, qname: str, above: frozenset[str]) -> float:
        """S44bis.2 (2) : montant de la ligne, apres controle de chaque sous-total."""
        shown = self.value(qname)
        if qname not in self.children or qname in above or _equity(qname):
            return shown or 0.0
        total = sum(self._foot(c, above | {qname}) for c in self.children[qname])
        if shown is None and qname != ROOT:
            return total
        if shown is None or abs(total - shown) > FOOTING_TOLERANCE * abs(shown):
            raise NotProven("does_not_foot")
        return shown


# ------------------------------------------------------------------ lignes de dette
def _is_debt(s: _Sheet, qname: str) -> bool:
    return ((df.debt_name(qname) and not ASSET_NAME.search(nz._local(qname)))
            or df.debt_label(qname, s.labels.get(qname, ())))


def _debt_lines(s: _Sheet) -> dict[str, float]:
    """S44bis.2 (3) : lignes de dette les plus hautes du passif ; une ligne sans fait compte 0, donc est omise."""
    top: set[str] = set()
    seen: set[str] = set()
    frontier = {ROOT}
    while frontier:
        seen |= frontier
        below = {c for p in frontier for c in s.children.get(p, ()) if not _equity(c)} - seen
        found = {q for q in below if _is_debt(s, q)}
        top |= found
        frontier = below - found
    lines = {q: v for q in sorted(top) if (v := s.value(q)) is not None}
    if not lines:
        raise NotProven("no_debt_line")
    if any(v < 0 for v in lines.values()):
        raise NotProven("negative_line")
    if any((nz._descendants(s.roles, {q}) & set(lines)) - {q} for q in lines):
        raise NotProven("line_inside_line")
    return lines


def _check_nothing_left(s: _Sheet, lines: dict[str, float]) -> None:
    """S44bis.2 (4) et (5) : aucune dette presentee hors du calcul, aucune ligne restante qui evoque une dette."""
    counted = set(lines) | nz._descendants(s.roles, set(lines))
    for q in set(s.labels) - counted - s.under(ASSETS):
        if _is_debt(s, q) and not ASSET_NAME.search(nz._local(q)) and any(s.values.get(df.value_key(q), ())):
            raise NotProven("debt_outside_calculation")
    for q in s.liabilities - counted:
        text = " ".join(s.texts(q))
        if not DEBT_LIKE.search(text) or (NOT_A_LOAN.search(text) and not LOAN_WORD.search(text)):
            continue
        if s.value(q) and not s.under(q) & set(lines):
            raise NotProven("uncounted_debt_like_line")


# ------------------------------------------------------------------ locations-financement
def lease_location(locations, part: str, names: Iterable[str]) -> bool | None:
    """La part est-elle dans des lignes comptees ? None : pas de liste, contextes divergents ou lignes melangees."""
    lines = (locations or {}).get(part, (locations or {}).get("total"))
    hits = {line in names for line in lines or ()}
    return hits.pop() if len(hits) == 1 else None


def _location_in_real_lines(locations, part: str, names: set[str]) -> bool | None:
    """Comme ``lease_location`` ; une liste qui nomme un total de passif ne prouve rien."""
    cited = (locations or {}).get(part, (locations or {}).get("total")) or ()
    return None if TOTAL_NAMES & set(cited) else lease_location(locations, part, names)


def _own_lease_lines(s: _Sheet, lines: dict[str, float]) -> dict[str, float]:
    """Lignes du passif propres a la location-financement, non nulles."""
    out: dict[str, float] = {}
    for q in sorted(s.liabilities & set(s.labels) - set(lines)):
        name, text = nz._local(q), " ".join(s.texts(q))
        if (NOT_FINANCE_LEASE.search(f"{name} {text}") or NOT_A_LIABILITY.search(name)
                or name.startswith("Other") or text.lower().startswith("other")):
            continue
        if ((LEASE_NAME.search(name) and not df.DEBT_WORD.search(name)) or LEASE_LABEL.search(text)) and s.value(q):
            out[q] = s.value(q)
    if any(s.under(q) & set(out) for q in out):
        raise NotProven("line_inside_line")
    return out


def _no_lease(s: _Sheet, own: dict[str, float]) -> bool:
    """S44bis.2 (7) : ni ligne ni fait de location-financement non nul dans le depot."""
    return not own and not any(LEASE_NAME.search(name) and not NOT_A_LEASE_BALANCE.search(name) and any(found)
                               for (_, name), found in s.values.items())


def _note_amounts(s: _Sheet) -> tuple[tuple[str, str, str], float | None, dict[str, float | None]]:
    """(balises, total, {part: montant}) de la note ; une part manquante se deduit du total."""
    tags = FINANCE_LEASES if any(s.amount(t) is not None for t in FINANCE_LEASES) else CAPITAL_LEASES
    total, current, noncurrent = (s.amount(t) for t in tags)
    if total is not None and current is None and noncurrent is not None:
        current = total - noncurrent
    elif total is not None and noncurrent is None and current is not None:
        noncurrent = total - current
    return tags, total, {"current": current, "noncurrent": noncurrent}


def _line_names(s: _Sheet, lines: dict[str, float]) -> set[str]:
    """Noms des lignes comptees, et noms us-gaap d'un montant egal : une liste peut citer l'un ou l'autre."""
    names = {nz._local(q) if q.startswith("us-gaap:") else f"ext:{nz._local(q)}" for q in lines}
    return names | {t for t in LONG_TERM_NAMES if (a := s.amount(t))
                    and any(df.same(a, v) for v in lines.values())}


def _lease_part(s: _Sheet, f: df.DebtFiling, part: str, lines: dict[str, float], own: dict[str, float],
                amount: float | None) -> str:
    """S44bis.2 (6) : "own" (ligne propre), "inside" (dans une ligne de dette), "outside" ou "none" (montant nul).
    Ligne propre sans montant de cette part dans la note : rien ne la contredit, elle est gardee (AMC 2016, cas fige)."""
    shown = sum(v for q, v in own.items() if s.side(q) == part)
    if shown:
        if amount is not None and abs(shown - amount) > NOTE_TOLERANCE * max(shown, amount):
            raise NotProven("lease_line_differs_from_note")
        return "own"
    here = [q for q in lines if s.side(q) == part]
    said = any(LEASE_WORD.search(t) for q in here for t in s.texts(q))
    if amount == 0 and not said:
        return "none"
    located = _location_in_real_lines(f.read("locations"), part, _line_names(s, lines))
    if located is False and (said or any("Lease" in nz._local(q) for q in here)):
        raise NotProven("lease_name_and_list_disagree")
    if said or located:
        return "inside"
    if located is None:
        raise NotProven("lease_location_unknown")
    return "outside"


# ------------------------------------------------------------------ total
def _component(qname: str) -> str:
    return nz._local(qname) if qname.startswith("us-gaap:") else qname


def printed_debt(f: df.DebtFiling) -> PrintedDebt:
    """Dette imprimee prouvee, sinon ``NotProven``. Leve ``Unread`` si un fichier manque a ``f``."""
    s = _Sheet(f)
    lines = _debt_lines(s)
    _check_nothing_left(s, lines)
    own = _own_lease_lines(s, lines)
    comps = [(_component(q), v) for q, v in (*lines.items(), *own.items())]
    printed = sum(v for _, v in comps)
    noncurrent = (sum(v for q, v in (*lines.items(), *own.items()) if s.side(q) == "noncurrent")
                  if nz.LIABILITIES_CURRENT in s.children else None)
    if _no_lease(s, own):
        shown = PrintedDebt(printed, (*comps, (nz.FINANCE_LEASE_TOTAL, 0.0)), noncurrent, None, None, False, True)
        if any(s.values.get((True, CAPITAL_LEASE_PRESENT_VALUE), ())):
            raise LeaseUnplaced(shown)
        return shown

    tags, total, amounts = _note_amounts(s)
    where = {part: _lease_part(s, f, part, lines, own, amounts[part]) for part in PARTS}
    outside = [p for p in PARTS if where[p] == "outside"]
    if any(amounts[p] is None for p in outside):                      # seul le total est publie
        if total is None or len(outside) < len(PARTS):
            raise NotProven("lease_split_unknown")
        return PrintedDebt(printed + total, (*comps, (tags[0], total)), None, noncurrent, None, False, False)
    added = {p: amounts[p] for p in outside}
    inside = [amounts[p] for p in PARTS if where[p] == "inside"]
    # une ligne propre dont seul le libelle dit la location ne se reconnait plus a son nom : inseparable elle aussi
    unknown = None in inside or not all(df.lease_only(nz._local(q)) for q in own)
    return PrintedDebt(
        printed + sum(added.values()), (*comps, *((tags[1 + PARTS.index(p)], v) for p, v in added.items())),
        None if noncurrent is None else noncurrent + added.get("noncurrent", 0.0), None,
        None if unknown else sum(inside) or None, unknown, False)
