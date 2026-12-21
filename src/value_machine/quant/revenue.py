"""Revenue proven by the income statement identity (REGISTER "Serveur MCP 0.1.13").

Revenue tags contradict each other (contracts / regulated total, goods sales alone). An amount V is
kept only if an annual filing proves it: E = V - C, with E the operating income and C the operating
expenses, within 0.5 % (B1). Without proof, the chain value stays. A conflict on a new tag never
makes the issuer fail: the previous value stays.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date
from typing import TYPE_CHECKING

from value_machine.quant import parser_xbrl as px

if TYPE_CHECKING:                       # financials_10y imports this module
    from value_machine.quant.financials_10y import FinancialYear

PROOF_TOLERANCE = 0.005     # B1: same tolerance as H1
CHAIN = "chain"
PROVEN_TOTAL = "proven_total"
STATEMENT_TOTAL = "statement_total"    # 0.1.38 R1: printed total of the income statement (calculation linkbase)
TOTALS = (PROVEN_TOTAL, STATEMENT_TOTAL)   # 0.1.38 C2: methods that serve a total
GOODS_NET = "goods_net_proven"
MIXED_DEFINITIONS = "mixed_revenue_definitions"     # reason and warning: corrected and doubtful years

_EBIT = "OperatingIncomeLoss"
_CHARGES = ("OperatingExpenses", "CostsAndExpenses")        # either one is enough
_DISPOSAL = "GainLossOnDispositionOfAssets1"
CONTRACT_PREFIX = "RevenueFromContractWithCustomer"
_TOTAL_CANDIDATES = ("Revenues", "RegulatedAndUnregulatedOperatingRevenue")   # B2
_REGULATED = "RegulatedAndUnregulatedOperatingRevenue"                        # B3 point 2
_GOODS, _SERVICES, _GROSS = "SalesRevenueGoodsNet", "SalesRevenueServicesNet", "GrossProfit"
_COSTS = ("CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold")


def within(a: float, b: float) -> bool:
    """True if a differs from b by at most 0.5 % of |b|."""
    return abs(a - b) <= PROOF_TOLERANCE * abs(b)


def _in_filing(cf: px.CompanyFacts, tag: str, end: date, accession: str) -> px.Fact | None:
    return px.fact_in_filing(cf, tag, unit="USD", end=end, accession=accession)


def is_proven(cf: px.CompanyFacts, value: float, *, end: date, accession: str) -> bool:
    """B1: r = E - (V - C) within ONE filing; proven if |r| <= 0.5 % of |V|, or if r lies between 0 and the
    asset disposal gain of the same filing (bounds included, sign respected). Conflict: XbrlError."""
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
    """B2: the candidate that replaces a contract revenue, or None. The current fact must not be proven."""
    if not fact.tag.startswith(CONTRACT_PREFIX):
        return None
    found = [c for tag in _TOTAL_CANDIDATES
             if (c := _in_filing(cf, tag, fact.end, fact.accession)) is not None and c.value > 0]   # zero or negative: never
    proven = [c for c in found if is_proven(cf, c.value, end=fact.end, accession=fact.accession)]
    if not proven or any(not within(c.value, proven[0].value) for c in proven):
        return None         # no proven candidate, or two proven candidates that differ
    # the first proven candidate that differs by more than 0.5 % from the current fact; the current fact must not be proven
    better = next((c for c in proven if not within(c.value, fact.value)), None)
    if better is None or is_proven(cf, fact.value, end=fact.end, accession=fact.accession):
        return None
    return better


def _is_doubtful(cf: px.CompanyFacts, fact: px.Fact) -> bool:
    """Contract revenue kept without proof while the same filing publishes, for the same fiscal year, a positive
    total that differs by more than 0.5 %, or that conflicts. A conflict in the proof is not a proof."""
    if not fact.tag.startswith(CONTRACT_PREFIX):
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
        if total is not None and total.value > 0 and not within(total.value, fact.value):
            return True
    return False


def is_mixed(rows: Iterable[FinancialYear]) -> bool:
    """True when ``rows`` (the years a computation really uses, no more) holds at least one total year
    (``proven_total`` or, since 0.1.38, ``statement_total``) and at least one doubtful year: the computation is null."""
    rows = list(rows)
    return any(r.revenue_method in TOTALS for r in rows) and any(r.revenue_doubtful for r in rows)


def _goods_net(cf: px.CompanyFacts, end: date, fact: px.Fact) -> px.Fact | None:
    """B3 point 1: goods sales, if no service is tagged in the filing and if gross profit + cost equals
    revenue within 0.5 % (first tagged cost)."""
    services = cf.facts.get(("us-gaap", _SERVICES), {})
    if any(f.accession == fact.accession for fl in services.values() for f in fl):
        return None
    gross = _in_filing(cf, _GROSS, end, fact.accession)
    cost = next((c for t in _COSTS if (c := _in_filing(cf, t, end, fact.accession)) is not None), None)
    if gross is None or cost is None or not within(gross.value + cost.value, fact.value):
        return None
    return fact


def _series(cf: px.CompanyFacts, tag: str, as_of: date | None) -> dict[date, px.Fact]:
    """One annual fact per fiscal year, from the oldest filing; conflict on the tag: no year."""
    try:
        return px.annual_series(cf, tag, unit="USD", policy="first_filed", as_of=as_of)
    except px.XbrlError as exc:
        if not px.is_conflict(exc):
            raise
        return {}


def _near(a: date, b: date) -> bool:
    return abs((a - b).days) < px.ANNUAL_MIN_DAYS


def _new_ends(*series: Mapping[date, px.Fact], chain_ends: Mapping[date, px.Fact]) -> list[date]:
    """Candidate fiscal year ends for B3: at least ANNUAL_MIN_DAYS from any end of the chain."""
    cands = sorted({e for s in series for e in s} - set(chain_ends))
    return [e for e in cands if not any(_near(e, c) for c in chain_ends)]


def resolve(
    cf: px.CompanyFacts, chain_facts: Mapping[date, px.Fact], *, as_of: date | None,
) -> tuple[dict[date, px.Fact], dict[date, str], set[date]]:
    """Revenue facts kept (sorted by date), method per fiscal year end and doubtful fiscal years: B2 corrects
    a contract revenue proven wrong, B3 adds the fiscal years without chain revenue."""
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
    proven_ends: set[date] = set()      # ends with at least one proven candidate, added or not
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
                conflict = True         # the other candidate is still tried: if proven, it blocks a neighbouring end
        if found:
            proven_ends.add(end)
        # a conflict, or two proven candidates that differ: no year added
        if found and not conflict and all(within(f.value, found[0][0].value) for f, _ in found):
            added[end] = found[0]
    # two PROVEN fiscal years less than ANNUAL_MIN_DAYS apart: the same fiscal year dated twice, neither is added
    for end, (fact, method) in added.items():
        if not any(o != end and _near(end, o) for o in proven_ends):
            facts[end], methods[end] = fact, method
    return dict(sorted(facts.items())), dict(sorted(methods.items())), doubtful
