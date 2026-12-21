"""Dette taguee seulement par dimension : inconnue, pas 0 (REGISTER "Serveur MCP 0.1.13 - dette taguee
seulement par dimension", D1 a D4). Faits SYNTHETIQUES uniquement (jamais data/)."""
from __future__ import annotations

import asyncio
import gzip
import json
from datetime import date
from pathlib import Path

import pytest
from mcp_helpers import call
from test_cash_and_notes import _with_assets
from test_financials_10y import _cf

from value_machine import pipeline
from value_machine.providers.fred import service as fred
from value_machine.providers.sec_edgar import instance
from value_machine.quant import financials_10y as f10
from value_machine.quant import normalizer as nz
from value_machine.quant import parser_xbrl as px

END = date(2025, 12, 31)
FILED, ACC = "2026-02-10", "k25"
SEG = (("us-gaap:StatementBusinessSegmentsAxis", "gm:FinancialServicesMember"),)
METHOD = "borrowings_only_by_dimension"


def _inst(name, value=5e9, *, end=END, start=None, unit="USD", taxonomy="us-gaap", dims=SEG):
    return instance.InstanceFact(name, taxonomy, value, unit, start, end, dims)


def _blocked(*facts):
    return nz.dimensional_borrowing(list(facts), END)


# ------------------------------------------------------------------ garde pure
def test_a_dimensional_nonzero_usd_instant_borrowing_blocks_and_the_largest_is_returned():
    small, big = _inst("LongTermDebt", 1e9), _inst("LongTermDebtNoncurrent", -7e9)
    assert _blocked(small) is small
    assert _blocked(small, big) is big and _blocked(big, small) is big


@pytest.mark.parametrize("fact", [
    _inst("LongTermDebt", dims=()),                                   # non dimensionnel : preuve de l'amendement 2
    _inst("LongTermDebt", end=date(2024, 12, 31)),                    # autre date
    _inst("LongTermDebt", start=date(2025, 1, 1)),                    # periode, pas un solde
    _inst("LongTermDebt", unit="EUR"),
    _inst("LongTermDebt", 0.0),                                       # nul
    _inst("LongTermDebt", taxonomy="http://example.com/ext"),         # extension : meme nom, autre sens
    _inst("LongTermDebtX"),                                           # nom pas exact
    _inst("DebtInstrumentFaceAmount"),                                # montant nominal : hors liste
])
def test_each_guard_lets_the_year_alone(fact):
    assert _blocked(fact) is None


def test_every_name_of_the_closed_list_blocks_and_the_list_is_closed():
    assert len(nz.DIMENSIONAL_BORROWING_NAMES) == 38
    for name in nz.DIMENSIONAL_BORROWING_NAMES:
        assert _blocked(_inst(name)) is not None, name
    assert "DebtInstrumentFaceAmount" not in nz.DIMENSIONAL_BORROWING_NAMES


@pytest.mark.parametrize("member", ["gm:LetterOfCreditMember", "us-gaap:LettersOfCreditOutstandingMember"])
def test_a_letter_of_credit_member_is_a_commitment_not_a_borrowing(member):
    assert _blocked(_inst("LineOfCredit", dims=(("us-gaap:DebtInstrumentAxis", member),))) is None
    # un seul membre de lettre de credit parmi plusieurs suffit
    assert _blocked(_inst("LineOfCredit", dims=(("us-gaap:A", "us-gaap:B"), ("us-gaap:DebtInstrumentAxis", member)))) is None


def test_an_equity_method_investee_axis_is_a_third_partys_debt():
    axis = "us-gaap:ScheduleOfEquityMethodInvestmentEquityMethodInvesteeNameAxis"
    assert _blocked(_inst("LongTermDebt", dims=((axis, "gm:JvMember"),))) is None
    assert _blocked(_inst("LongTermDebt", dims=((axis, "gm:JvMember"), *SEG))) is None
    near = "us-gaap:ScheduleOfEquityMethodInvestmentEquityMethodInvesteeNameAxisX"
    assert _blocked(_inst("LongTermDebt", dims=((near, "gm:JvMember"),))) is not None


def test_commercial_paper_on_a_fair_value_axis_is_a_placement_but_not_on_a_debt_type_axis():
    fv = (("us-gaap:FairValueByAssetClassAxis", "us-gaap:CommercialPaperMember"),)
    st = (("us-gaap:ShortTermDebtTypeAxis", "us-gaap:CommercialPaperMember"),)
    assert _blocked(_inst("CommercialPaper", dims=fv)) is None
    assert _blocked(_inst("CommercialPaper", dims=(*SEG, *fv))) is None
    assert _blocked(_inst("CommercialPaper", dims=st)) is not None
    assert _blocked(_inst("LongTermDebt", dims=fv)) is not None          # l'exclusion ne vise que CommercialPaper
    assert _blocked(_inst("CommercialPaper", dims=(("gm:MyFairValueAxis", "x:M"),))) is not None   # commence par


def test_no_borrowings_reported_is_unchanged_by_dimensions():
    assert nz.no_borrowings_reported([_inst("LongTermDebt")], END)


# ------------------------------------------------------------------ pipeline
def _fin(*, proven_tags=True):
    cf = _cf({"Revenues": [(100, "2025-12-31", FILED, "2024-12-31", ACC, "10-K")]})
    return cf, f10.build_financials(cf, years=1, proven_tags=proven_tags)[0]


def _run(monkeypatch, cf, row, facts):
    async def fetch(cik, accession):
        return _with_assets(facts)

    monkeypatch.setattr(instance, "fetch_instance", fetch)
    asyncio.run(pipeline.zero_when_absent_in_instance(cf, 1, row))


def test_gm_like_debt_only_by_dimension_stays_unknown_with_its_method(monkeypatch):
    cf, row = _fin()
    assert row.revenue_method is not None and row.debt_method == "unavailable"
    _run(monkeypatch, cf, row, [_inst("LongTermDebt", 9e9), _inst("LongTermDebt", 4e9)])
    assert row["debt"] is None and row["debt_noncurrent"] is None
    assert row.debt.value is None and row.debt.method == METHOD
    assert (row.debt.accession, row.debt.filed) == (ACC, date(2026, 2, 10))
    assert "borrowings" not in row.zero_from_instance


def test_rules_off_the_same_instance_gives_zero_as_in_0_1_12(monkeypatch):
    cf, row = _fin(proven_tags=False)
    assert row.revenue_method is None
    _run(monkeypatch, cf, row, [_inst("LongTermDebt", 9e9)])
    assert row["debt"] == 0 and row.debt_method == "none_reported_instance"
    assert row.zero_from_instance == ("borrowings",)


@pytest.mark.parametrize("facts", [
    [_inst("LineOfCredit", dims=(("us-gaap:DebtInstrumentAxis", "gm:LetterOfCreditMember"),))],
    [_inst("LongTermDebt", dims=(("us-gaap:ScheduleOfEquityMethodInvestmentEquityMethodInvesteeNameAxis", "gm:J"),))],
    [_inst("DebtInstrumentFaceAmount")],
    [_inst("LongTermDebt", taxonomy="http://example.com/ext")],
    [_inst("CommercialPaper", dims=(("us-gaap:FairValueByAssetClassAxis", "us-gaap:CommercialPaperMember"),))],
    [],
])
def test_excluded_or_unlisted_dimensional_facts_keep_the_zero(monkeypatch, facts):
    cf, row = _fin()
    _run(monkeypatch, cf, row, facts)
    assert row["debt"] == 0 and row.debt_method == "none_reported_instance"
    assert row.zero_from_instance == ("borrowings",)


def test_a_non_dimensional_nonzero_fact_still_blocks_first_and_the_year_is_untouched(monkeypatch):
    cf, row = _fin()
    _run(monkeypatch, cf, row, [_inst("LongTermDebt", dims=()), _inst("LongTermDebt", 9e9)])
    assert row.debt_method == "unavailable"                              # preuve non dimensionnelle : inchangee


def test_a_real_tagged_debt_is_never_affected(monkeypatch):
    cf = _cf({"Revenues": [(100, "2025-12-31", FILED, "2024-12-31", ACC, "10-K")],
              "LongTermDebtNoncurrent": [(70, "2025-12-31", FILED, None, ACC, "10-K")],
              "LongTermDebtCurrent": [(30, "2025-12-31", FILED, None, ACC, "10-K")]})
    row = f10.build_financials(cf, years=1)[0]
    before = (row["debt"], row.debt_method)
    assert before[0] == 100
    _run(monkeypatch, cf, row, [_inst("LongTermDebt", 9e9)])
    assert (row["debt"], row.debt_method) == before


def test_the_securities_branch_of_the_same_function_still_works(monkeypatch):
    cf = _cf({"Revenues": [(100, "2025-12-31", FILED, "2024-12-31", ACC, "10-K")],
              "CashAndCashEquivalentsAtCarryingValue": [(40, "2025-12-31", FILED, None, ACC, "10-K")]})
    row = f10.build_financials(cf, years=1)[0]
    assert row["cash"] == 40 and row["excess_cash"] is None
    _run(monkeypatch, cf, row, [_inst("LongTermDebt", 9e9)])
    assert row.debt_method == METHOD and row["debt"] is None
    assert row["short_term_securities"] == 0 and row["excess_cash"] == 40
    assert row.zero_from_instance == ("short_term_securities",)


def test_the_method_survives_the_noncurrent_completion(monkeypatch):
    cf, row = _fin()
    _run(monkeypatch, cf, row, [_inst("LongTermDebt", 9e9)])
    asyncio.run(pipeline.complete_last_year_from_instance(1, row))
    assert row.debt.method == METHOD and row["debt"] is None and row["debt_noncurrent"] is None


# ------------------------------------------------------------------ de bout en bout (outils MCP)
_GOOGL = Path(__file__).parent / "fixtures" / "googl_companyfacts.json.gz"
_ENDS = [date(y, 12, 31) for y in range(2012, 2027)]


@pytest.fixture
def gm_like(googl_offline, monkeypatch):
    """GOOGL sans aucune balise de dette ; l'instance de chaque depot porte un emprunt a segment."""
    raw = json.loads(gzip.decompress(_GOOGL.read_bytes()))
    for tag in (*nz.DEBT_TAGS, "LongTermDebt"):
        raw["facts"]["us-gaap"].pop(tag, None)
    cf = px.load_company_facts(raw)

    async def facts(cik):
        return cf

    async def fetch(cik, accession):
        return _with_assets([_inst("LongTermDebt", 9e9, end=e) for e in _ENDS])

    monkeypatch.setattr(pipeline, "company_facts", facts)
    monkeypatch.setattr(instance, "fetch_instance", fetch)
    return fetch


async def test_vm_financials_reports_the_debt_as_unknown_with_the_method(gm_like):
    r = await call("vm_financials", {"ticker": "GOOGL", "as_of": "2025-06-30"})
    assert not r.is_error
    rows = r.structured_content["rows"]
    assert rows and all(x["debt"] is None and x["debt_method"] == METHOD for x in rows)
    assert all(x["debt_components"] is None for x in rows)


async def test_vm_valuation_epv_equity_is_null_naming_debt_but_operations_are_computed(gm_like, monkeypatch):
    async def obs(series, t):
        return (4.0, date(2026, 1, 2))
    monkeypatch.setattr(fred, "observation_before", obs)
    for n in ("ALPACA_API_KEY", "ALPACA_SECRET_KEY"):
        monkeypatch.delenv(n, raising=False)
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30"})).structured_content
    assert s["epv"]["equity"] is None and s["epv"]["operations"] is not None
    assert "debt" in s["epv"]["missing_inputs"] and s["epv"]["reason"] == "missing_balance_sheet"


async def test_same_issuer_with_the_rules_off_in_the_pipeline_gives_zero(gm_like):
    rep = await pipeline.company_report("GOOGL", years=3, as_of=date(2025, 6, 30), proven_tags=False)
    assert all(r["debt"] == 0 and r.debt_method == "none_reported_instance" for r in rep.rows)


# ------------------------------------------------------------------ tour 2 : location-financement seule, format reel des membres
def _lease_cf():
    return _cf({"Revenues": [(100, "2025-12-31", FILED, "2024-12-31", ACC, "10-K")],
                "FinanceLeaseLiability": [(50, "2025-12-31", FILED, None, ACC, "10-K")],
                "FinanceLeaseLiabilityNoncurrent": [(40, "2025-12-31", FILED, None, ACC, "10-K")]})


def test_a_lease_only_debt_is_50_without_the_rules_and_unknown_with_them(googl_offline, monkeypatch):
    cf = _lease_cf()
    facts = [_inst("FinanceLeaseLiability", 50.0, dims=()), _inst("LongTermDebt", 9000.0)]

    async def company_facts(cik):
        return cf

    async def fetch(cik, accession):
        return _with_assets(facts)

    monkeypatch.setattr(pipeline, "company_facts", company_facts)
    monkeypatch.setattr(instance, "fetch_instance", fetch)
    off = asyncio.run(pipeline.company_report("x", years=1, proven_tags=False)).rows[-1]
    on = asyncio.run(pipeline.company_report("x", years=1)).rows[-1]
    assert off["debt"] == 50 and off.debt_method == "none_reported_instance"
    assert on["debt"] is None and on["debt_noncurrent"] is None and on.debt_method == METHOD


_XML = """<?xml version="1.0" encoding="utf-8"?>
<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:xbrldi="http://xbrl.org/2006/xbrldi"
 xmlns:us-gaap="http://fasb.org/us-gaap/2024" xmlns:gm="http://www.gm.com/20241231"
 xmlns:iso4217="http://www.xbrl.org/2003/iso4217">
 <xbrli:context id="c1"><xbrli:entity><xbrli:identifier scheme="http://www.sec.gov/CIK">1</xbrli:identifier>
  <xbrli:segment><xbrldi:explicitMember dimension="us-gaap:StatementBusinessSegmentsAxis">{member}</xbrldi:explicitMember>
  </xbrli:segment></xbrli:entity><xbrli:period><xbrli:instant>2025-12-31</xbrli:instant></xbrli:period></xbrli:context>
 <xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
 <us-gaap:LongTermDebt contextRef="c1" unitRef="usd" decimals="-6">9000</us-gaap:LongTermDebt>
</xbrli:xbrl>"""


def test_an_extension_member_read_by_parse_instance_blocks_the_zero(monkeypatch):
    facts = instance.parse_instance(_XML.format(member="gm:FinancialServicesMember").encode())
    assert [(f.name, f.taxonomy, f.dims) for f in facts] == [
        ("LongTermDebt", "us-gaap", (("us-gaap:StatementBusinessSegmentsAxis",
                                      "http://www.gm.com/20241231:FinancialServicesMember"),))]
    assert nz.dimensional_borrowing(facts, END).value == 9000
    cf, row = _fin()
    async def fetch(cik, accession):
        return _with_assets(facts)
    monkeypatch.setattr(instance, "fetch_instance", fetch)
    asyncio.run(pipeline.zero_when_absent_in_instance(cf, 1, row))
    assert row["debt"] is None and row.debt_method == METHOD


def test_an_extension_letter_of_credit_member_read_by_parse_instance_does_not_block():
    facts = instance.parse_instance(_XML.format(member="gm:LetterOfCreditMember").encode())
    assert facts[0].dims[0][1] == "http://www.gm.com/20241231:LetterOfCreditMember"
    assert nz.dimensional_borrowing(facts, END) is None
