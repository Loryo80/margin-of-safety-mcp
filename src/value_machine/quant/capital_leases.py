"""REGISTER S44ter.1 : locations-financement d'avant ASC 842, balisees ``CapitalLeaseObligations*``.

Depot annuel dont la dette imprimee n'est pas prouvee et sans ``FinanceLeaseLiability*`` non nulle : la location, de
montant L, est lue dans une paire inclusive imprimee, reconnue deja dedans, ajoutee une fois, ou declaree inconnue,
dans l'ordre gele des six etapes. Fonction pure sur (dette, ``DebtFiling``) ; aucune lecture ici.
"""
from __future__ import annotations

import dataclasses
import re
from collections.abc import Iterator

from value_machine.quant import debt_filing as df
from value_machine.quant import normalizer as nz
from value_machine.quant import printed_debt as pd
from value_machine.quant.debt_filing import DebtFiling, same

# ------------------------------------------------------------------ constantes gelees (S44ter.1)
NEGLIGIBLE = 0.005                 # L <= 0,5 % de la dette : inchange ; meme seuil pour l'ecart de la paire inclusive
PAIR_CEILING = 1.1                 # etape 1 : la paire ne depasse pas la dette a long terme de plus de 1,1 L
UNKNOWN_CEILING = 0.05             # etape 6 : null au-dela de 5 % de la dette
TABLE_REACH = 1500                 # etape 2 : caracteres entre la ligne de location et la dette comptee
PRESENT_VALUE_FLOOR = 0.995        # la valeur actuelle vaut au moins 99,5 % de la plus grande part
CAPITAL_LEASE_UNKNOWN = "capital_lease_location_unknown"

TOTAL, CURRENT, NONCURRENT = pd.CAPITAL_LEASES
PRESENT_VALUE = pd.CAPITAL_LEASE_PRESENT_VALUE
LEASE_TAGS = frozenset({*pd.CAPITAL_LEASES, PRESENT_VALUE})
PAIR = (nz.DEBT_NONCURRENT_INCL_FINANCE_LEASES, nz.DEBT_CURRENT_INCL_FINANCE_LEASES)
INCLUSIVE_TOTALS = ("DebtAndCapitalLeaseObligations", "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities")

# ------------------------------------------------------------------ motifs (METHODOLOGY 3.1)
SHORT_TERM = re.compile(r"ShortTerm|Commercial|LinesOfCredit")        # composantes hors de la dette a long terme
CASH_FLOW_ROLE = re.compile(r"cashflow", re.IGNORECASE)
NOT_A_LEASE_LINE = re.compile(r"Asset|Property|Receivable|Investment|Operating")
NOT_A_LEASE_LABEL = re.compile(r"operating|^other|property|asset", re.IGNORECASE)
NOT_A_LEASE_FACT = re.compile(r"Debt|Operating|Payment|Interest")
NOT_A_LIABILITY_TOTAL = re.compile(r"Asset|Commitment|ContractualOblig")
OTHER_LIABILITY_TOTAL = re.compile(r"Accrued|OtherLiab|OtherAccr")
LEASE_LABEL = re.compile(r"\bleases?\b|lease financing", re.IGNORECASE)
# phrase : "capital lease ... are included in <suite>" ; ni negation ("not", "never"), ni obligation de resiliation
SENTENCE = re.compile(
    r"(?:\bcapital(?:ized)?\W+(?:and \w+ )?lease(?!\s+termination)"
    r"|\bportion of (?:the )?(?:present value of )?(?:minimum )?(?:capital|financ(?:e|ing)) lease(?!\s+termination))"
    r"(?:(?!\b(?:not|never)\b)(?:[^.;]|\.(?=\d))){0,180}?"
    r"\b(?:includ\w+|record\w+|report\w+|classif\w+|reflect\w+|present\w+|shown)\s+(?:with)?"
    r"(?:in|as|under|on|as part of|as a component of)\s+((?:[^.;]|\.(?=\d)){0,170})", re.IGNORECASE)
SAYS_OTHER = re.compile(
    r"\baccrued\b|\bother (?:[\w-]+ ){0,3}(?:liabilit|obligations?)"
    r"|\bother (?:current|long-term|noncurrent|non-current)\b(?!\s+assets?\b)|\bdeferred credits", re.IGNORECASE)
SAYS_DEBT = re.compile(
    r"\b(?:debt|borrowings?|notes payable|loans payable)\b|\bcurrent (?:maturities|installments)\b", re.IGNORECASE)
SAYS_NEITHER = re.compile(
    r"\b(?:property|equipment|plant|depreciation|amortization|expense|assets?|income|cash flows?|buildings?|machinery"
    r"|commitments?|table|EBITDA)\b", re.IGNORECASE)
# tableau de note : ligne de location, puis nombres
TABLE_ROW = re.compile(r"\b(?:capital(?:ized)?|financ(?:e|ing))\W+(?:and \w+ )?leases?\b|\bleases? (?:payable|obligations?)\b",
                       re.IGNORECASE)
NUMBER = re.compile(r"(?<![\d,.])\d{1,3}(?:,\d{3})+(?:\.\d+)?(?![\d,])|(?<![\d,.])\d+(?:\.\d+)?(?![\d,])")
ROW_REACH, ROW_NUMBERS = 170, 8    # nombres cherches sur la ligne de location


@dataclasses.dataclass(frozen=True)
class Lease:
    """Montants de la location dans le depot ; ``parts`` : (balise, montant) dont la somme est ``amount``."""
    amount: float
    parts: tuple[tuple[str, float], ...]
    noncurrent: float | None


def lease_amounts(debt: nz.DebtResult, f: DebtFiling) -> Lease | None:
    """L : le premier disponible du total, des deux parts, de la valeur actuelle, de la seule part. None : aucun."""
    total, current, noncurrent, present = (f.amount(t, debt.accession) for t in (TOTAL, CURRENT, NONCURRENT, PRESENT_VALUE))
    if total is not None:
        parts = ((TOTAL, total),)
    elif current is not None and noncurrent is not None:
        parts = ((CURRENT, current), (NONCURRENT, noncurrent))
    elif present is not None and present >= PRESENT_VALUE_FLOOR * max(current or 0.0, noncurrent or 0.0):
        parts = ((PRESENT_VALUE, present),)
    else:
        parts = tuple((t, v) for t, v in ((CURRENT, current), (NONCURRENT, noncurrent)) if v is not None)
    amount = sum(v for _, v in parts)
    whole = total is not None or parts != ((CURRENT, current),)
    if noncurrent is None and current is not None and whole:
        noncurrent = amount - current
    return Lease(amount, parts, noncurrent) if amount > 0 else None


class _Evidence:
    """Ce que le depot dit de la place de la location, lu seulement quand une etape le demande."""

    def __init__(self, debt: nz.DebtResult, f: DebtFiling, lease: Lease) -> None:
        self.debt, self.f, self.lease = debt, f, lease
        self.counted = [(nz._local(t), v) for t, v in debt.components if v]
        self.long_term = debt.value - sum(v for t, v in self.counted if SHORT_TERM.search(t))
        self.totals = [v for v in (debt.value, self.long_term) if v]
        self.sums = [*self.totals, *(v for _, v in self.counted)]
        self.lease_counted = any(df.lease_only(t) for t, _ in self.counted)
        self._values = None
        self._parents = None

    def one(self, qname: str) -> float | None:
        """Valeur unique de l'instance a la cloture."""
        if self._values is None:
            self._values = df.sheet_values(self.f) or {}
        found = self._values.get(df.value_key(qname), ())
        return next(iter(found)) if len(found) == 1 else None

    def labels(self) -> dict[str, tuple[str, ...]]:
        out: dict[str, tuple[str, ...]] = {}
        for sheet in (self.f.read("labels") or {}).values():
            for q, texts in sheet.items():
                out[q] = (*out.get(q, ()), *df.plain(texts))
        return out

    def is_total(self, v: float | None) -> bool:
        return any(same(v, t) for t in self.totals)

    def parents(self) -> list[tuple[str, float]]:
        """Lignes du calcul (hors tableau de flux) qui contiennent la location : (nom, montant)."""
        if self._parents is None:
            self._parents = []
            for role in self.f.read("roles") or ():
                if CASH_FLOW_ROLE.search(role.uri):
                    continue
                for parent in sorted({a.parent for a in role.arcs if not a.prohibited}):
                    name = nz._local(parent)
                    if (name not in LEASE_TAGS and not NOT_A_LIABILITY_TOTAL.search(name)
                            and any(map(_lease_fact, nz._descendants([role], {parent})))
                            and (v := self.one(parent)) is not None):
                        self._parents.append((name, v))
        return self._parents

    def parent_is(self, amounts: list[float]) -> bool:
        return any(same(v, w) for _, v in self.parents() for w in amounts)

    def in_other_liabilities(self) -> bool:
        return any(OTHER_LIABILITY_TOTAL.search(name) and not any(same(v, w) or same(v, w + self.lease.amount) for w in self.sums)
                   for name, v in self.parents())

    def said(self) -> set[str]:
        """Ce que disent les phrases : "other", "debt", "both"."""
        out = set()
        for text in self.f.read("notes") or ():
            for m in SENTENCE.finditer(text):
                other, owed, neither = (p.search(m.group(1)) for p in (SAYS_OTHER, SAYS_DEBT, SAYS_NEITHER))
                first = min((x.start() for x in (other, owed) if x), default=None)
                if first is not None and (neither is None or first < neither.start()):
                    out.add("both" if other and owed else "other" if other else "debt")
        return out

    def outside_proven(self) -> bool:
        """Etape 5 : dans des charges a payer ou d'autres passifs, et aucune phrase ne nomme la dette."""
        said = self.said()
        return (self.in_other_liabilities() or "other" in said) and not said & {"debt", "both"}

    def in_debt_table(self) -> bool:
        wanted = [v for v in self.sums if v > self.lease.amount]
        leases = [v for v in (self.lease.amount, self.lease.noncurrent) if v]
        return any(_table_says_inside(text, leases, wanted) for text in self.f.read("notes") or ())

    def own_lines(self) -> dict[str, float]:
        """Lignes du bilan propres a la location, non comptees."""
        labels, sheet = self.labels(), {}
        presented = set(labels) | {a.child for r in self.f.read("roles") or () if nz.is_balance_sheet_role(r.uri)
                                   for a in r.arcs if not a.prohibited}
        for q in sorted(presented):
            name, text = nz._local(q), " ".join(labels.get(q, ()))
            if (pd.LEASE_NAME.search(name) and not df.DEBT_WORD.search(name) and not NOT_A_LEASE_LINE.search(name)
                    and not NOT_A_LEASE_LABEL.search(text) and (self.one(q) or 0.0) > 0):
                sheet[q] = self.one(q)
        sheets = [r for r in self.f.read("roles") or () if nz.is_balance_sheet_role(r.uri)]
        counted = {t if ":" in t else df.q_name(t) for t, v in self.debt.components if v}
        inner = nz._descendants(sheets, set(sheet)) | nz._descendants(sheets, counted)   # sous une ligne comptee : dedans
        return {q: v for q, v in sheet.items() if q not in inner and nz._local(q) not in dict(self.counted)}

    def counted_line_includes(self) -> bool:
        """Etape 4 : nom ou libelle d'une composante comptee, ou parent egal a un montant compte."""
        if any("CapitalLease" in t and df.DEBT_WORD.search(t) for t, _ in self.counted):
            return True
        if any(not df.lease_only(nz._local(q)) and any(same(self.one(q), v) for _, v in self.counted)
               and any(LEASE_LABEL.search(t) and "operating" not in t.lower() for t in texts)
               for q, texts in self.labels().items()):
            return True
        return self.parent_is(self.sums)


def _lease_fact(qname: str) -> bool:
    name = nz._local(qname)
    return name in LEASE_TAGS or bool(pd.LEASE_NAME.search(name) and not NOT_A_LEASE_FACT.search(name))


# ------------------------------------------------------------------ tableaux de note
def _scales(number: str, value: float) -> set[float]:
    """Echelles (unites, milliers, millions) auxquelles ``number`` est ``value``, a son propre arrondi."""
    shown, places = float(number.replace(",", "")), len(number.partition(".")[2])
    slack = 1e-6 * max(shown, 1.0) + (1.01 * 10 ** -places if shown >= 1000 else 0.0)
    return {s for s in (1.0, 1e3, 1e6) if shown and abs(round(value / s, places) - shown) < slack}


def _table_says_inside(text: str, leases: list[float], debts: list[float]) -> bool:
    """Une ligne de location porte son montant, et la dette comptee suit AVANT la dette augmentee de la location."""
    for m in TABLE_ROW.finditer(text):
        row = list(NUMBER.finditer(text, m.end(), m.end() + ROW_REACH))[:ROW_NUMBERS]
        hit = next(((n, s) for n in row if (s := set().union(*(_scales(n.group(), v) for v in leases)))), None)
        if hit is None:
            continue
        for n in _numbers_after(text, hit[0].end()):
            if any(_scales(n, d) & hit[1] for d in debts):
                return True
            if any(_scales(n, d + leases[0]) & hit[1] for d in debts):
                break
    return False


def _numbers_after(text: str, start: int) -> Iterator[str]:
    return (n.group() for n in NUMBER.finditer(text, start, start + TABLE_REACH) if len(n.group()) >= 3)


# ------------------------------------------------------------------ les six etapes
def applies(debt: nz.DebtResult, f: DebtFiling) -> Lease | None:
    """La location a placer ; None : 10-Q, location-financement ASC 842 publiee, ou montant absent ou negligeable."""
    lease = lease_amounts(debt, f) if f.annual else None
    if lease is None or lease.amount <= NEGLIGIBLE * abs(debt.value):
        return None
    if any(f.amount(t, debt.accession) for t in pd.FINANCE_LEASES):
        return None
    return lease


def settle(debt: nz.DebtResult, f: DebtFiling) -> nz.DebtResult:
    """S44ter.1, dette imprimee non prouvee. Leve ``Unread`` si un fichier manque a ``f``."""
    lease = applies(debt, f)
    if lease is None:
        return debt
    e = _Evidence(debt, f, lease)
    if not e.lease_counted:
        pair = _inclusive_pair(debt, f, e)                                        # 1
        if pair is not None:
            return pair
        if _already_inside(debt, f, e):                                           # 2
            return debt
    own = e.own_lines()
    if own:                                                                       # 3
        if (lease.amount > sum(own.values()) and not e.lease_counted and not e.counted_line_includes()
                and e.outside_proven()):
            return _add(debt, lease.parts, lease.noncurrent)
        return _add_own(debt, f, own)
    if e.lease_counted or e.counted_line_includes():                              # 4
        return debt
    if e.outside_proven():                                                        # 5
        return _add(debt, lease.parts, lease.noncurrent)
    if lease.amount > UNKNOWN_CEILING * abs(debt.value):                          # 6
        return df.null(debt, nz.LEASE_LOCATION_UNCLEAR)
    return dataclasses.replace(debt, note=debt.note or CAPITAL_LEASE_UNKNOWN)


def _inclusive_pair(debt: nz.DebtResult, f: DebtFiling, e: _Evidence) -> nz.DebtResult | None:
    amounts = [f.amount(t, debt.accession) for t in PAIR]
    if not all(amounts):
        return None
    excess = sum(amounts) - e.long_term
    if not NEGLIGIBLE * e.long_term < excess <= PAIR_CEILING * e.lease.amount:
        return None
    if not all(df.q_name(t) in e.labels() for t in PAIR):
        return None
    later = "_later_filing" if debt.method.endswith("_later_filing") else ""
    kept = [(t, v) for t, v in debt.components if SHORT_TERM.search(t)]
    return df.with_components(debt, (*zip(PAIR, amounts, strict=True), *kept), method=f"incl_finance_leases{later}",
                              assumed_zero=tuple(t for t in debt.assumed_zero if SHORT_TERM.search(t)),
                              noncurrent=amounts[0], noncurrent_excl_leases=None, noncurrent_source="companyfacts")


def _already_inside(debt: nz.DebtResult, f: DebtFiling, e: _Evidence) -> bool:
    if same(e.lease.amount, e.long_term):
        return True
    pair = [f.amount(t, debt.accession) for t in PAIR]
    published = [f.amount(t, debt.accession) for t in INCLUSIVE_TOTALS] + ([sum(pair)] if all(pair) else [])
    return any(map(e.is_total, published)) or e.parent_is(e.totals) or e.in_debt_table()


def _add(debt: nz.DebtResult, parts, noncurrent: float | None) -> nz.DebtResult:
    """La location ajoutee remplace la composante de location comptee 0 faute de balise."""
    gone = {t for t, v in debt.components if t in pd.FINANCE_LEASES and not v}
    whole = debt.noncurrent + noncurrent if None not in (debt.noncurrent, noncurrent) else None
    return df.with_components(debt, (*((t, v) for t, v in debt.components if t not in gone), *parts),
                              assumed_zero=tuple(t for t in debt.assumed_zero if t not in gone),
                              noncurrent=whole, noncurrent_excl_leases=None)


def _add_own(debt: nz.DebtResult, f: DebtFiling, own: dict[str, float]) -> nz.DebtResult:
    roles = f.read("roles")
    current = nz._descendants(roles, {nz.LIABILITIES_CURRENT})
    noncurrent = sum(v for q, v in own.items() if q not in current) if current else None
    return _add(debt, tuple((nz._local(q) if q.startswith("us-gaap:") else q, v) for q, v in own.items()), noncurrent)
