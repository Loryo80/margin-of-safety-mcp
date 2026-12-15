"""REGISTER 0.1.21, S29.11 : preuve de DebtCurrent par la structure, emplacement de la location-financement."""
from __future__ import annotations

import asyncio
from datetime import date

import pytest
from test_financials_10y import _cf

from value_machine import pipeline
from value_machine.providers.sec_edgar import calculation, instance
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode
from value_machine.quant import financials_10y as f10

FILED, ACC = "2026-02-10", "k25"
G = "http://fasb.org/us-gaap/2025"


def _xml(*facts):
    body = "".join(f'<us-gaap:FinanceLeaseLiability{k}StatementOfFinancialPositionExtensibleList contextRef="{c}">{v}'
                   f'</us-gaap:FinanceLeaseLiability{k}StatementOfFinancialPositionExtensibleList>' for k, c, v in facts)
    return (f'<xbrl xmlns="http://www.xbrl.org/2003/instance" xmlns:us-gaap="{G}" xmlns:ext="http://x.com/2025">'
            f'{body}</xbrl>').encode()


@pytest.mark.parametrize("facts, out", [
    ((("Current", "c1", f"{G}#DebtCurrent"), ("Noncurrent", "c1", f"{G}#LongTermDebtNoncurrent")),
     {"current": ("DebtCurrent",), "noncurrent": ("LongTermDebtNoncurrent",)}),
    ((("", "c1", f"{G}#LongTermDebtNoncurrent {G}#DebtCurrent"),),
     {"total": ("DebtCurrent", "LongTermDebtNoncurrent")}),
    ((("Current", "c1", f"{G}#DebtCurrent"), ("Current", "c2", f"{G}#DebtCurrent")), {"current": ("DebtCurrent",)}),
    ((("Current", "c1", f"{G}#DebtCurrent"), ("Current", "c2", f"{G}#OtherLiabilitiesCurrent")), {"current": None}),
    ((("Current", "c1", "http://x.com/2025#FinanceLeaseObligationsCurrent"),),
     {"current": ("ext:FinanceLeaseObligationsCurrent",)}),
    ((("Current", "c1", "us-gaap:DebtCurrent"),), {"current": ("DebtCurrent",)}),
    ((), {}),
])
def test_parse_lease_locations(facts, out):
    assert instance.parse_lease_locations(_xml(*facts)) == out


def test_parse_lease_locations_unreadable_xml_is_none():
    assert instance.parse_lease_locations(b"<not xml") is None


# ------------------------------------------------------------------ etape du pipeline

def _row(tags, *, later=False):
    entries = {"Revenues": [(100, "2025-12-31", FILED, "2024-12-31", ACC, "10-K")]}
    entries |= {t: [(v, "2025-12-31", FILED, None, ACC, "10-K")] for t, v in tags.items()}
    cf = _cf(entries)
    row = f10.build_financials(cf, years=1)[0]
    if later:
        import dataclasses
        row.debt = dataclasses.replace(row.debt, method=row.debt.method + "_later_filing")
    return cf, row


def _arc(parent):
    return calculation.Role("r", (calculation.Arc(parent, "us-gaap:DebtCurrent", 1.0, False),))


def _run(monkeypatch, cf, row, *, roles=None, locations=None, fail=None):
    calls = []

    async def calc(cik, accession):
        calls.append("calc")
        if fail in ("calc", "calc_unreadable"):
            raise EdgarError(ErrorCode.UPSTREAM_ERROR if fail == "calc" else ErrorCode.PARSE_FAILED, "x")
        return roles

    async def leases(cik, accession):
        calls.append("leases")
        if fail == "leases":
            raise EdgarError(ErrorCode.PARSE_FAILED, "x")
        return locations

    monkeypatch.setattr(calculation, "fetch_calculation", calc)
    monkeypatch.setattr(instance, "fetch_lease_locations", leases)
    asyncio.run(pipeline.prove_debt_in_filing(cf, 1, row))
    return calls


UNPROVEN = {"LongTermDebtNoncurrent": 100, "LongTermDebtCurrent": 10, "DebtCurrent": 30}


def test_rows_start_unproven_without_a_matching_total():
    _, row = _row(UNPROVEN)
    assert (row["debt"], row.debt.note) == (110, "current_debt_unproven")


def test_structure_proves_the_current_debt(monkeypatch):
    cf, row = _row(UNPROVEN)
    calls = _run(monkeypatch, cf, row, roles=[_arc("us-gaap:LiabilitiesCurrent")])
    assert (row["debt"], row.debt.note, calls) == (130, None, ["calc"])
    assert row.values["debt_noncurrent"] == row.debt.noncurrent == 100


def test_structure_without_the_arc_changes_nothing(monkeypatch):
    cf, row = _row(UNPROVEN)
    before = row.debt
    _run(monkeypatch, cf, row, roles=[_arc("us-gaap:ShortTermBorrowings")])
    assert row.debt == before and row["debt"] == 110


@pytest.mark.parametrize("fail", ["calc_unreadable", "leases"])
def test_a_read_error_never_fails_and_keeps_the_value(monkeypatch, fail):
    cf, row = _row(UNPROVEN | {"FinanceLeaseLiability": 7, "FinanceLeaseLiabilityCurrent": 2})
    _run(monkeypatch, cf, row, roles=[_arc("us-gaap:LiabilitiesCurrent")],
         locations={"current": ("LongTermDebtCurrent",), "noncurrent": ("LongTermDebtNoncurrent",)}, fail=fail)
    assert row["debt"] == (137 if fail == "leases" else 110)


def test_an_outage_never_fails_and_the_debt_rules_are_not_applied(monkeypatch):
    """0.1.31 : panne SEC (pas un fichier illisible) -> les regles S44 ne s'appliquent pas, null avec sa raison."""
    cf, row = _row(UNPROVEN | {"FinanceLeaseLiability": 7, "FinanceLeaseLiabilityCurrent": 2})
    _run(monkeypatch, cf, row, roles=[_arc("us-gaap:LiabilitiesCurrent")],
         locations={"current": ("LongTermDebtCurrent",), "noncurrent": ("LongTermDebtNoncurrent",)}, fail="calc")
    assert (row["debt"], row.debt.method) == (None, pipeline.SEC_UNAVAILABLE_DEBT)


def test_leases_already_inside_are_not_added_twice(monkeypatch):
    cf, row = _row({"LongTermDebtNoncurrent": 100, "LongTermDebtCurrent": 10, "FinanceLeaseLiability": 7,
                    "FinanceLeaseLiabilityCurrent": 2})
    calls = _run(monkeypatch, cf, row, locations={"total": ("LongTermDebtNoncurrent", "LongTermDebtCurrent")})
    assert (row["debt"], row.debt.leases_inside, calls) == (110, 7, ["leases", "calc"])
    assert row.values["debt_noncurrent"] == 100


def test_nothing_to_decide_reads_only_the_structure(monkeypatch):
    """S44.1 D4 : les lignes de dette du bilan sont controlees sur toutes les voies."""
    cf, row = _row({"LongTermDebtNoncurrent": 100, "LongTermDebtCurrent": 10})
    assert _run(monkeypatch, cf, row) == ["calc"] and row["debt"] == 110


def test_the_incl_route_never_reads_lease_locations(monkeypatch):
    cf, row = _row({"LongTermDebtAndCapitalLeaseObligations": 100, "FinanceLeaseLiabilityCurrent": 2,
                    "FinanceLeaseLiability": 9})
    assert _run(monkeypatch, cf, row) == ["calc"]


def test_a_later_filing_keeps_its_method(monkeypatch):
    cf, row = _row(UNPROVEN, later=True)
    _run(monkeypatch, cf, row, roles=[_arc("us-gaap:LiabilitiesCurrent")])
    assert (row["debt"], row.debt.method) == (130, "excl_finance_leases_later_filing")


def test_parse_lease_locations_ignores_a_same_named_extension_and_reads_any_prefix():
    xml = (f'<xbrl xmlns="http://www.xbrl.org/2003/instance" xmlns:gaap="{G}" xmlns:ext="http://x.com/2025">'
           '<ext:FinanceLeaseLiabilityCurrentStatementOfFinancialPositionExtensibleList contextRef="c1">'
           f'{G}#OtherLiabilitiesCurrent</ext:FinanceLeaseLiabilityCurrentStatementOfFinancialPositionExtensibleList>'
           '<gaap:FinanceLeaseLiabilityNoncurrentStatementOfFinancialPositionExtensibleList contextRef="c1">'
           'gaap:LongTermDebtNoncurrent</gaap:FinanceLeaseLiabilityNoncurrentStatementOfFinancialPositionExtensibleList>'
           '</xbrl>').encode()
    assert instance.parse_lease_locations(xml) == {"noncurrent": ("LongTermDebtNoncurrent",)}


def test_the_notes_route_never_reads_lease_locations(monkeypatch):
    import dataclasses
    cf, row = _row({"LongTermDebtNoncurrent": 100, "FinanceLeaseLiability": 7})
    row.debt = dataclasses.replace(row.debt, method="notes_payable_checked")
    assert _run(monkeypatch, cf, row, locations={"total": ("LongTermDebtNoncurrent",)}) == ["calc"]


def test_the_none_reported_route_is_reread_with_its_proof_of_absence(monkeypatch):
    from value_machine.quant import normalizer as nz
    cf, row = _row({"LongTermDebtCurrent": 10, "FinanceLeaseLiability": 7, "FinanceLeaseLiabilityCurrent": 2})
    row.debt = nz.debt_in_filing(cf, row.fiscal_year_end, ACC, date(2026, 2, 10), no_borrowings=True)
    row.values["debt"] = row.debt.value
    assert row["debt"] == 17
    _run(monkeypatch, cf, row, locations={"current": ("LongTermDebtCurrent",)})
    assert (row["debt"], row.debt.method, row.debt.leases_inside) == (15, "none_reported_instance", 2)


def test_fetch_lease_locations_reads_the_cached_xml_without_another_read(monkeypatch, tmp_path):
    import gzip
    monkeypatch.setenv(instance.CACHE_ENV, str(tmp_path))
    path = instance._cache_path(1, ACC)
    path.parent.mkdir(parents=True)
    path.write_bytes(gzip.compress(_xml(("Current", "c1", f"{G}#DebtCurrent"))))

    async def boom(cik, accession):
        raise AssertionError("instance read again")

    monkeypatch.setattr(instance, "fetch_instance", boom)
    assert asyncio.run(instance.fetch_lease_locations(1, ACC)) == {"current": ("DebtCurrent",)}


def test_fetch_lease_locations_without_an_instance_is_none(monkeypatch, tmp_path):
    monkeypatch.setenv(instance.CACHE_ENV, str(tmp_path))

    async def none(cik, accession):
        return None

    monkeypatch.setattr(instance, "fetch_instance", none)
    assert asyncio.run(instance.fetch_lease_locations(1, ACC)) is None
