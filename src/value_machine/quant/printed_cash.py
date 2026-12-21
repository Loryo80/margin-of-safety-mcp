"""Cash and securities checked against the printed balance sheet (0.1.38, S53.5 P1 and P2).

P1: a cash figure tagged ``Cash`` that the balance sheet does not print is a note amount (cash held in a bank, say), not the
balance sheet cash. P2: current securities that the calculation structure already places inside the served cash are not added
to it again.
Pure module: no network, no file reads; roles, presentation and facts are passed in
(``providers.sec_edgar.calculation.Role`` / ``Arc``, ``balance_presentation.Presentation``,
``providers.sec_edgar.instance.InstanceFact``).
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date

from value_machine.providers.sec_edgar.calculation import US_GAAP, Role
from value_machine.providers.sec_edgar.instance import InstanceFact
from value_machine.quant import normalizer as nz
from value_machine.quant.revenue import within

EXACT = 0.5                                  # dollars: values closer than this are the same figure
NOTE_TAG = "Cash"
NOT_A_CONTAINER = frozenset({f"{US_GAAP}:Assets", f"{US_GAAP}:AssetsCurrent"})


def _local(qname: str) -> str:
    return qname.partition(":")[2]


def _matches(fact: InstanceFact, qname: str) -> bool:
    prefix, _, local = qname.partition(":")
    return fact.name == local and (fact.taxonomy == US_GAAP) == (prefix == US_GAAP)


def _plain_instants(facts: Sequence[InstanceFact], end: date) -> list[InstanceFact]:
    return [f for f in facts if f.unit == "USD" and f.start is None and f.end == end and not f.dims]


def is_note_amount(presentation: Mapping[str, Sequence[str]] | None, facts: Sequence[InstanceFact] | None, end: date,
                   tag: str, value: float) -> bool:
    """S53.5 P1: ``value`` (source tag ``tag``) is only a note amount, not a figure of the balance sheet.

    True only when the tag is ``Cash``, the presentation shows exactly one balance-sheet role, that role does not show
    ``us-gaap:Cash``, at least one of its elements whose local name contains ``Cash`` has a plain USD instant fact at ``end``,
    and none of those facts is within 0.5 % of ``value``."""
    if tag != NOTE_TAG:
        return False
    if presentation is None or facts is None:
        return False
    if not nz.single_balance_sheet_presentation(presentation):
        return False
    shown = [n for uri, names in presentation.items() if nz.is_balance_sheet_role(uri) for n in names]
    if f"{US_GAAP}:{NOTE_TAG}" in shown:
        return False
    instants = _plain_instants(facts, end)
    printed = [f.value for q in shown if "Cash" in _local(q) for f in instants if _matches(f, q)]
    if not printed:
        return False
    return not any(within(v, value) for v in printed)


def inside_cash(roles: Sequence[Role] | None, facts: Sequence[InstanceFact] | None, end: date, securities_tag: str,
                cash: float) -> bool:
    """S53.5 P2: in a balance-sheet calculation role, ``us-gaap:<securities_tag>`` is a descendant of an element, other than
    ``Assets`` and ``AssetsCurrent``, whose plain USD instant at ``end`` equals ``cash`` within 0.5 dollar (arcs not prohibited)."""
    if roles is None or facts is None:
        return False
    instants = _plain_instants(facts, end)
    target = f"{US_GAAP}:{securities_tag}"
    for role in roles:
        if not nz.is_balance_sheet_role(role.uri):
            continue
        above: dict[str, list[str]] = {}
        for a in role.arcs:
            if not a.prohibited:
                above.setdefault(a.child, []).append(a.parent)
        seen: set[str] = set()
        todo = list(above.get(target, ()))
        while todo:                                  # every ancestor of the securities element (a cycle ends the walk)
            name = todo.pop()
            if name in seen:
                continue
            seen.add(name)
            todo.extend(above.get(name, ()))
        for name in sorted(seen - NOT_A_CONTAINER):
            if any(_matches(f, name) and abs(f.value - cash) < EXACT for f in instants):
                return True
    return False
