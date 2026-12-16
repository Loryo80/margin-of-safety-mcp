"""Norme comptable et devise de publication d'un emetteur, lues dans companyfacts (REGISTER S47.1 et S47.2).

Fonction pure, sans reseau. Depot de reference : le plus recent depot annuel (ou 6-K) qui porte un flux d'un an en
devise ; la norme et la devise sont les plus frequentes de ce depot. Egalite ou aucun fait : ``None`` avec une raison,
jamais un choix.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from value_machine.quant import parser_xbrl as px

STANDARDS = ("us-gaap", "ifrs-full")
# S47.1 : les 10-Q sont exclus (un 10-Q ne porte que quelques faits d'un an).
REFERENCE_FORMS = frozenset({"10-K", "10-KT", "20-F", "40-F", "6-K"})
AMBIGUOUS = "ambiguous"
NO_ANNUAL_FACTS = "no_annual_facts"


@dataclass(frozen=True)
class ReportingBasis:
    standard: str | None
    currency: str | None
    reason: str | None
    period_end: date | None
    filed: date | None
    accession: str | None
    form: str | None


def _annual_money(cf: px.CompanyFacts, as_of: date | None) -> Iterable[tuple[str, str, px.Fact]]:
    for (taxonomy, _tag), units in cf.facts.items():
        if taxonomy not in STANDARDS:
            continue
        for unit, facts in units.items():
            if not (len(unit) == 3 and unit.isalpha() and unit.isupper()):
                continue
            for f in facts:
                if (f.form.removesuffix("/A") in REFERENCE_FORMS and f.days is not None
                        and px.ANNUAL_MIN_DAYS <= f.days <= px.ANNUAL_MAX_DAYS
                        and (as_of is None or f.filed <= as_of)):
                    yield taxonomy, unit, f


def _majority(values: Iterable[str]) -> str | None:
    top = Counter(values).most_common(2)
    return None if not top or (len(top) == 2 and top[0][1] == top[1][1]) else top[0][0]


def reporting_basis(cf: px.CompanyFacts, *, as_of: date | None = None) -> ReportingBasis:
    """Norme et devise du plus recent depot de reference connu a ``as_of``."""
    found = list(_annual_money(cf, as_of))
    if not found:
        return ReportingBasis(None, None, NO_ANNUAL_FACTS, None, None, None, None)
    key = max((f.filed, f.accession) for _, _, f in found)
    latest = [x for x in found if (x[2].filed, x[2].accession) == key]
    standard = _majority(t for t, _, _ in latest)
    currency = None if standard is None else _majority(u for t, u, _ in latest if t == standard)
    return ReportingBasis(standard, currency, None if currency else AMBIGUOUS,
                          max(f.end for _, _, f in latest), key[0], key[1],
                          latest[0][2].form.removesuffix("/A"))
