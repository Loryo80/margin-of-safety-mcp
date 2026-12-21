"""Revenue total of the income statement, read from the calculation structure (0.1.38, R1 and C4).

The filing publishes which lines add up on its income statement. The top revenue line of that statement
role (a revenue line that is nobody's child among revenue lines) is the printed total; its annual fact is
served only when it is unambiguous. Anything doubtful leaves the value unknown (``Outcome.value is None``)
with its cause in ``why``: a partial or guessed revenue is never returned.
Pure module: no network, no file reads; roles and facts are read through their attributes
(``providers.sec_edgar.calculation.Role`` / ``Arc``, ``providers.sec_edgar.instance.InstanceFact``).
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from value_machine.providers.sec_edgar.calculation import US_GAAP, Arc, Role
from value_machine.providers.sec_edgar.instance import InstanceFact
from value_machine.quant.revenue import within

EXACT = 0.5                                  # dollars: values closer than this are the same figure
MIN_DAYS, MAX_DAYS = 350, 380                # annual period

ROLE_INCLUDE = ("income", "operations", "earnings")
ROLE_EXCLUDE = ("parenthetical", "schedule", "parent", "segment", "detail", "note", "polic")
ANCHORS = frozenset({"OperatingIncomeLoss", "GrossProfit", "NetIncomeLoss", "ProfitLoss"})
ANCHOR_PREFIX = "IncomeLossFromContinuingOperationsBefore"
CANDIDATE = re.compile(r"Revenue|Sales")
NOT_CANDIDATE = re.compile(
    r"Cost|Expense|Deferred|Receivable|Unbilled|IncreaseDecrease|Unearned|Gain|Loss|Proceeds|Marketing|SalesTax|ExciseTax|TaxesExcluded|IncomeTax|Nonoperating|Allowance")


@dataclass(frozen=True)
class Outcome:
    value: float | None          # None: no statement total
    qname: str | None            # qualified name of the total element, e.g. "us-gaap:Revenues"
    # why is set when value is None: no_calculation, no_instance, no_statement_role, no_revenue_total,
    # no_fact, several_totals or conflicting_facts
    why: str | None              # set when value is None


def _fail(why: str) -> Outcome:
    return Outcome(None, None, why)


def _local(qname: str) -> str:
    return qname.partition(":")[2]


def _is_statement(role: Role) -> bool:
    uri = role.uri.lower()
    if not any(w in uri for w in ROLE_INCLUDE) or any(w in uri for w in ROLE_EXCLUDE):
        return False
    names = {_local(n) for a in role.arcs if not a.prohibited for n in (a.parent, a.child)}
    return any(n in ANCHORS or n.startswith(ANCHOR_PREFIX) for n in names)


def _is_candidate(qname: str) -> bool:
    local = _local(qname)
    return bool(CANDIDATE.search(local)) and not NOT_CANDIDATE.search(local)


def _descendants(start: str, below: dict[str, list[str]]) -> set[str]:
    """Every element reachable downward from ``start`` through live arcs (a cycle ends the walk)."""
    seen: set[str] = set()
    todo = list(below.get(start, ()))
    while todo:
        name = todo.pop()
        if name not in seen:
            seen.add(name)
            todo.extend(below.get(name, ()))
    return seen


def _top_candidates(arcs: Sequence[Arc]) -> list[str]:
    """Candidates that are no other candidate's descendant, at any depth (S53.1ter)."""
    live = [a for a in arcs if not a.prohibited]
    below: dict[str, list[str]] = {}
    for a in live:
        below.setdefault(a.parent, []).append(a.child)
    names = {n for a in live for n in (a.parent, a.child) if _is_candidate(n)}
    reached = {d for n in names for d in _descendants(n, below) - {n}}
    return sorted(names - reached)


def _matches(fact: InstanceFact, qname: str) -> bool:
    prefix, _, local = qname.partition(":")
    return fact.name == local and (fact.taxonomy == US_GAAP) == (prefix == US_GAAP)


def _annual(fact: InstanceFact, end: date) -> bool:
    return (fact.unit == "USD" and not fact.dims and fact.end == end and fact.start is not None
            and MIN_DAYS <= (fact.end - fact.start).days <= MAX_DAYS)


def _role_result(role: Role, facts: Sequence[InstanceFact], end: date) -> tuple[Outcome, bool]:
    """Outcome of one statement role, and whether an ambiguity (several tops) involves a printed annual fact."""
    tops = _top_candidates(role.arcs)
    if not tops:
        return _fail("no_revenue_total"), False
    found = {q: [f.value for f in facts if _annual(f, end) and _matches(f, q)] for q in tops}
    if len(tops) > 1:
        return _fail("several_totals"), any(found.values())
    values = found[tops[0]]
    if not values:
        return _fail("no_fact"), False
    if max(values) - min(values) >= EXACT:
        return _fail("conflicting_facts"), False
    return Outcome(values[0], tops[0], None), False


# when no role yields a value: the most specific cause wins
_PRIORITY = ("conflicting_facts", "several_totals", "no_fact", "no_revenue_total")


def statement_total(roles: Sequence[Role] | None, facts: Sequence[InstanceFact] | None, end: date) -> Outcome:
    """Printed revenue total of the income statement for the fiscal year ending ``end``."""
    if roles is None:
        return _fail("no_calculation")
    if facts is None:
        return _fail("no_instance")
    statements = [r for r in roles if _is_statement(r)]
    if not statements:
        return _fail("no_statement_role")
    pairs = [_role_result(r, facts, end) for r in statements]
    results = [o for o, _ in pairs]
    if any(o.why == "conflicting_facts" for o in results):
        return _fail("conflicting_facts")          # doubtful role: fall back, another role never overrides it
    if any(o.why == "several_totals" and with_fact for o, with_fact in pairs):
        return _fail("several_totals")
    served = [o for o in results if o.value is not None]
    if served:
        if any(abs(o.value - served[0].value) >= EXACT for o in served[1:]):
            return _fail("several_totals")
        return served[0]
    return _fail(min((o.why for o in results), key=_PRIORITY.index))


# ------------------------------------------------------------------ S53.5 P3 and P4

REVENUES = "us-gaap:Revenues"
NONINTEREST_INCOME = "us-gaap:NoninterestIncome"
SETTLEMENT = re.compile(r"Litigation|LegalSettlement|Lawsuit")      # S53.5bis 1: a legal settlement, not a payment business
_NOT_A_PART = Outcome(None, None, "not_a_part")


def _amounts(facts: Sequence[InstanceFact], end: date, qname: str) -> list[float]:
    return [f.value for f in facts if _annual(f, end) and _matches(f, qname)]


def _live_children(role: Role, parent: str) -> list[Arc]:
    return [a for a in role.arcs if not a.prohibited and a.parent == parent]


def _holds(role: Role, qname: str) -> bool:
    return any(qname in (a.parent, a.child) for a in role.arcs if not a.prohibited)


def _printed_revenues(role: Role, facts: Sequence[InstanceFact], end: date) -> float | None:
    """Printed ``us-gaap:Revenues`` of a role: its single annual amount or, when several are filed, the only one equal to the
    weighted sum of its direct children (within EXACT); None when it cannot be told."""
    amounts = _amounts(facts, end, REVENUES)
    if not amounts:
        return None
    if max(amounts) - min(amounts) < EXACT:
        return amounts[0]
    summed = 0.0
    for arc in _live_children(role, REVENUES):
        values = _amounts(facts, end, arc.child)
        if not values or max(values) - min(values) >= EXACT:
            return None
        summed += arc.weight * values[0]
    near = [v for v in amounts if abs(v - summed) < EXACT]
    if not near:
        return None
    if max(near) - min(near) >= EXACT:
        return None
    return near[0]


def _is_part(role: Role, facts: Sequence[InstanceFact], end: date, qname: str, total: float) -> bool:
    below: dict[str, list[str]] = {}
    for a in role.arcs:
        if not a.prohibited:
            below.setdefault(a.parent, []).append(a.child)
    if qname in _descendants(REVENUES, below):
        return True
    if qname in _descendants(NONINTEREST_INCOME, below):
        # a bank subtotal that leaves out net interest income: a part only when smaller than the total
        subtotal = _amounts(facts, end, NONINTEREST_INCOME)
        if not subtotal:
            return False
        if max(subtotal) - min(subtotal) >= EXACT:
            return False
        return subtotal[0] < total
    return False


def part_of_total(roles: Sequence[Role] | None, facts: Sequence[InstanceFact] | None, end: date,
                  qname: str, value: float) -> Outcome:
    """S53.5 P3: ``qname`` (annual amount ``value``) is a proven part of the printed ``us-gaap:Revenues`` of the income statement.

    Only statement roles that hold ``Revenues`` count; each must give the same printed total, more than 0.5 % above ``value``,
    and ``qname`` must be a part there (a descendant of ``Revenues``, or of ``NoninterestIncome`` when that subtotal is smaller
    than ``Revenues``). Otherwise ``Outcome(None, None, "not_a_part")``."""
    if roles is None or facts is None:
        return _NOT_A_PART
    holders = [r for r in roles if _is_statement(r) and _holds(r, REVENUES)]
    if not holders:
        return _NOT_A_PART
    totals = [_printed_revenues(r, facts, end) for r in holders]
    if any(t is None for t in totals):
        return _NOT_A_PART
    if any(abs(t - totals[0]) >= EXACT for t in totals[1:]):
        return _NOT_A_PART
    total = totals[0]
    if within(total, value):                    # S53.5 P3: the band is measured against the served amount
        return _NOT_A_PART
    if total <= value:
        return _NOT_A_PART
    if not all(_is_part(r, facts, end, qname, total) for r in holders):
        return _NOT_A_PART
    return Outcome(total, REVENUES, None)


def without_settlement(roles: Sequence[Role] | None, facts: Sequence[InstanceFact] | None, end: date,
                       total: Outcome, kept: float) -> bool:
    """S53.5 P4: the printed total only adds a legal settlement to the kept fact.

    True when a direct child of ``total.qname`` named ``Litigation``, ``LegalSettlement`` or ``Lawsuit`` exists in a statement role and the total
    less the weighted sum of such children equals ``kept`` within EXACT."""
    if roles is None or facts is None or total.value is None or total.qname is None:
        return False
    for role in roles:
        if not _is_statement(role):
            continue
        settled = 0.0
        found = False
        proven = True
        for arc in _live_children(role, total.qname):
            if not SETTLEMENT.search(_local(arc.child)):
                continue
            values = _amounts(facts, end, arc.child)
            if not values or max(values) - min(values) >= EXACT:
                proven = False                  # S53.5bis 3: no single annual amount, no proof in this role
                break
            settled += arc.weight * values[0]
            found = True
        if not proven:
            continue
        if not found:
            continue
        if abs(total.value - settled - kept) < EXACT:
            return True
    return False
