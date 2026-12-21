"""MCP 0.1.18 (REGISTER S22, S23) : capex lu dans la structure du tableau de flux, raisons de capex et de debt."""
from __future__ import annotations

import asyncio
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from value_machine import pipeline
from value_machine.providers.sec_edgar import calculation, instance
from value_machine.providers.sec_edgar import cash_flow_labels as cl
from value_machine.providers.sec_edgar.calculation import Arc, Role
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode
from value_machine.providers.sec_edgar.instance import InstanceFact
from value_machine.quant import capex_structure as cs
from value_machine.quant import financials_10y as f10
from value_machine.quant import normalizer as nz

END, START = date(2025, 12, 31), date(2025, 1, 1)
TOTAL = "us-gaap:NetCashProvidedByUsedInInvestingActivities"


def fact(name, value, *, start=START, end=END, unit="USD", dims=()):
    prefix, _, local = name.partition(":")
    return InstanceFact(local, prefix if prefix == "us-gaap" else "http://x/2025", value, unit, start, end, dims)


def flow(lines, total=None, extra=(), root=TOTAL):
    """lines : {nom: montant signe du tableau (sortie < 0)} -> (roles, faits)."""
    arcs = tuple(Arc(root, n, -1.0 if v < 0 else 1.0, False) for n, v in lines.items())
    facts = [fact(n, abs(v)) for n, v in lines.items()]
    return [Role("cf", arcs)], [*facts, fact(root, sum(lines.values()) if total is None else total), *extra]


def plain(names):
    """Libelle ordinaire pour chaque ligne de capex par son nom ; les autres lignes sans libelle."""
    return {n: ("Capital expenditures",) for n in names if cs.classify(n) == "capex"}


def read(lines, labels=None, **kw):
    return cs.capex(*flow(lines, **kw), END, {**plain(lines), **(labels or {})})


def judge(roles, facts, end=END):
    names = {a.child for role in roles or () for a in role.arcs}
    return cs.capex(roles, facts, end, plain(names))


NEE = {"nee:CapitalExpendituresOfPublicUtility": -5560, "nee:PaymentsToAcquireBusinessesGrossAndRelatedCapitalExpenditures": -5165,
       "nee:IndependentPowerInvestments": -6385, "us-gaap:PaymentsForProceedsFromNuclearFuel": -315,
       "nee:OtherCapitalExpenditures": -37, "nee:ProceedsfromSaleofIndependentPowerInvestments": 1163,
       "us-gaap:PaymentsToInvestInDecommissioningFund": -4160}
NEE_TOTAL = fact("nee:CapitalExpendituresIndependentPowerInvestmentsAndNuclearFuelPurchases", 17462)


# ------------------------------------------------------------------ S22.4 decision

def test_nextera_2019_published_total_without_the_acquisition():
    out = read(NEE, extra=[NEE_TOTAL])
    assert (out.value, out.method, out.note) == (12297, cs.METHOD_TOTAL, cs.NOTE_INVESTMENTS)
    assert sum(v for _, v in out.lines) == out.value and len(out.lines) == 4
    assert not any("Businesses" in n for n, _ in out.lines)


def test_an_acquisition_labelled_as_expenditure_blocks_but_is_never_counted():      # NextEra 2019, Gulf Power
    power = "nee:PaymentsToAcquireBusinessesGrossAndRelatedCapitalExpenditures"
    label = {power: ("Capital expenditures of Gulf Power",)}
    assert read(NEE, label, extra=[NEE_TOTAL]).value == 12297
    lines = {power: -5165, "us-gaap:PaymentsForCapitalImprovements": -9}
    assert read(lines).value == 9
    assert read(lines, label).unknown == cs.UNCLASSIFIED and read({power: -5165}, label).unknown == cs.UNCLASSIFIED
    assert read(lines, label, extra=[fact("x:CapitalExpendituresAll", 5174)]).value == 9


def test_published_total_without_acquisition_line():
    lines = {k: v for k, v in NEE.items() if "Businesses" not in k}
    assert read(lines, extra=[fact("nee:CapitalExpendituresAll", 12297)]).value == 12297


@pytest.mark.parametrize("extra", [
    [],                                                                        # aucun total publie
    [fact("nee:CapitalExpendituresAll", 12296)],                               # total different
    [fact("nee:CapitalExpendituresIncurredButNotYetPaid", 12297)],             # pas un paiement
    [fact("nee:TotalCapitalExpenditures", 12297)],                             # nom qui ne commence pas par...
    [fact("nee:CapitalExpendituresAll", 12297, dims=(("a", "b"),))],           # une branche
    [fact("nee:CapitalExpendituresAll", 12297, start=date(2025, 10, 1))],      # un trimestre
])
def test_a_doubtful_line_without_the_published_total_stays_unknown(extra):
    out = read(NEE, extra=extra)
    assert (out.value, out.unknown) == (None, cs.UNCLASSIFIED)


def test_lines_are_summed_and_acquisitions_and_investments_left_out():
    out = read({"us-gaap:PaymentsForConstructionInProcess": -15, "us-gaap:PaymentsToAcquireOtherProductiveAssets": -310,
                "us-gaap:PaymentsToAcquireBusinessesNetOfCashAcquired": -900, "us-gaap:PaymentsToAcquireInvestments": -40,
                "us-gaap:ProceedsFromSaleOfProductiveAssets": 12})
    assert (out.value, out.method, out.note) == (325, cs.METHOD_LINES, None)
    assert dict(out.lines) == {"us-gaap:PaymentsForConstructionInProcess": 15, "us-gaap:PaymentsToAcquireOtherProductiveAssets": 310}


def test_a_mixed_line_is_counted_with_a_note():
    out = read({"psx:CapitalExpendituresAndInvestments": -2233, "us-gaap:PaymentsToAcquireBusinessesNetOfCashAcquired": -3498})
    assert (out.value, out.method, out.note) == (2233, cs.METHOD_LINES, cs.NOTE_INVESTMENTS)


def test_no_capex_line_is_never_zero():
    out = read({"us-gaap:PaymentsToAcquireShortTermInvestments": -3438, "us-gaap:PaymentsForProceedsFromOtherInvestingActivities": -46})
    assert (out.value, out.unknown) == (None, "no_capex_line")


def test_only_doubtful_lines_are_unclassified():
    assert read({"us-gaap:PaymentsToAcquireRealEstate": -5}).unknown == cs.UNCLASSIFIED


def test_only_doubtful_lines_equal_to_a_published_total_are_still_unknown():
    assert read({"us-gaap:PaymentsToAcquireRealEstate": -5}, extra=[fact("x:CapitalExpendituresAll", 5)]).value is None


@pytest.mark.parametrize("name", ["us-gaap:PaymentsForCapitalImprovements", "x:CapitalExpendituresAndInvestments"])
def test_a_capex_line_that_brings_cash_in_is_unknown(name):
    assert read({name: 7, "us-gaap:PaymentsToAcquireMachineryAndEquipment": -20}).unknown == cs.UNCLASSIFIED


def test_a_zero_doubtful_line_does_not_block():
    assert read({"us-gaap:PaymentsForCapitalImprovements": -20, "x:PaymentsToAcquireVessels": 0}).value == 20


# ------------------------------------------------------------------ S22.2 preuve de la somme

@pytest.mark.parametrize(("off", "known"), [(0, True), (100, True), (101, False), (-101, False)])
def test_the_sum_must_match_the_published_total(off, known):
    lines = {"us-gaap:PaymentsForCapitalImprovements": -1_000_000}
    assert (read(lines, total=-1_000_000 + off).value is not None) is known


def test_continuing_operations_total():
    out = read({"us-gaap:PaymentsForCapitalImprovements": -9}, root=TOTAL + "ContinuingOperations")
    assert out.value == 9


@pytest.mark.parametrize("days", [330, 390])
def test_only_facts_of_the_fiscal_year(days):
    roles, facts = flow({"us-gaap:PaymentsForCapitalImprovements": -9})
    facts = [fact("us-gaap:" + f.name, f.value, start=END - timedelta(days=days)) for f in facts]
    assert judge(roles, facts, END).value is None


def test_a_role_without_proof_is_ignored_and_proven_roles_must_agree():
    good, facts = flow({"us-gaap:PaymentsForCapitalImprovements": -9})
    parent_only = Role("parent", (Arc(TOTAL, "x:Other", 1.0, False),))
    assert judge([parent_only, *good], facts, END).value == 9
    other = Role("other", (Arc(TOTAL, "us-gaap:PaymentsForConstructionInProcess", -1.0, False),
                           Arc(TOTAL, "us-gaap:PaymentsToAcquireInvestments", -1.0, False)))
    more = [*facts, fact("us-gaap:PaymentsForConstructionInProcess", 4), fact("us-gaap:PaymentsToAcquireInvestments", 5)]
    assert judge([*good, other], more, END).unknown == cs.UNCLASSIFIED
    silent = Role("silent", (Arc(TOTAL, "us-gaap:PaymentsToAcquireLoansReceivable", -1.0, False),))
    loans = [*facts, fact("us-gaap:PaymentsToAcquireLoansReceivable", 9)]
    assert judge([silent, *good], loans, END).unknown == cs.UNCLASSIFIED


def test_unreadable_structures():
    roles, facts = flow({"us-gaap:PaymentsForCapitalImprovements": -9})
    assert judge(None, facts, END).unknown == "no_structure"
    assert judge([], facts, END).value is None
    assert judge([Role("cf", (Arc(TOTAL, roles[0].arcs[0].child, None, False),))], facts, END).value is None
    twice = [*facts, fact("us-gaap:PaymentsForCapitalImprovements", 8)]
    assert judge(roles, twice, END).value is None
    assert judge(roles, [f for f in facts if not f.name.startswith("Net")], END).value is None


# ------------------------------------------------------------------ S22.3 classes

@pytest.mark.parametrize(("name", "kind"), [
    *((f"us-gaap:{n}", "capex") for n in sorted(cs.CAPEX_LINES)),
    ("us-gaap:PaymentsToAcquireOilAndGasProperty", "doubtful"), ("us-gaap:PaymentsToAcquireBusinessesGross", "acquisition"),
    ("us-gaap:PaymentsToAcquireInterestInSubsidiariesAndAffiliates", "acquisition"),
    ("us-gaap:PaymentsToAcquireRealEstateHeldForInvestment", "doubtful"), ("us-gaap:PaymentsToAcquireEquipmentOnLease", "doubtful"),
    ("us-gaap:PaymentsForProceedsFromProductiveAssets", "doubtful"), ("us-gaap:PaymentsToAcquireLand", "doubtful"),
    ("us-gaap:PaymentsToAcquireBuildings", "doubtful"), ("us-gaap:PaymentsToDevelopSoftware", "other"),
    ("us-gaap:PaymentsToAcquireIntangibleAssets", "other"), ("us-gaap:PaymentsForProceedsFromOtherInvestingActivities", "other"),
    ("us-gaap:PaymentsToInvestInDecommissioningFund", "other"), ("us-gaap:PaymentsForProceedsFromRemovalCosts", "other"),
    ("nee:PaymentsToAcquireBusinessesGrossAndRelatedCapitalExpenditures", "acquisition"),
    ("nee:IndependentPowerInvestments", "doubtful"), ("nee:CapitalExpendituresOfFPL", "capex"),
    ("psx:CapitalExpendituresAndInvestments", "mixed"), ("cop:PaymentToAcquireProductiveAssetsAndInvestments", "mixed"),
    ("cmft:PaymentsForInvestmentInRealEstateAssetsAndCapitalExpenditures", "doubtful"),
    ("vc:PaymentsToAcquirePropertyPlantEquipmentAndIntangibleAssets", "capex"),
    ("dte:PlantAndEquipmentExpendituresUtility", "capex"), ("x:PaymentsForNetworkPropertyAndEquipment", "capex"),
    ("pfg:PaymentsToAcquirePropertyPlantAndEquipmentNet", "doubtful"), ("ci:PaymentsForProceedsFromPropertyPlantAndEquipment", "doubtful"),
    ("titn:PaymentsToAcquirePropertyAndEquipmentExcludingRentalFleet", "doubtful"),
    ("uri:PaymentsToAcquirePropertyAndEquipmentAvailableForOperatingLease", "doubtful"),
    ("tko:PaymentsToAcquirePropertyPlantAndEquipmentAndOther", "doubtful"), ("x:LoansToOthers", "other"), ("x:Anything", "doubtful"),
])
def test_classes(name, kind):
    assert cs.classify(name) == kind


def test_the_prior_year_column_is_ignored():
    roles, facts = flow({"us-gaap:PaymentsForCapitalImprovements": -9})
    before = [fact("us-gaap:" + f.name, f.value * 2, start=date(2024, 1, 1), end=date(2024, 12, 31)) for f in facts]
    assert judge(roles, [*before, *facts], END).value == 9


def test_a_published_total_that_already_leaves_the_acquisition_out():
    assert read(NEE, extra=[fact("nee:CapitalExpendituresAll", 12297)]).value == 12297


def test_oil_property_is_an_acquisition_only_beside_drilling():
    buy, drill = "us-gaap:PaymentsToAcquireOilAndGasProperty", "us-gaap:PaymentsToExploreAndDevelopOilAndGasProperties"
    assert read({buy: -5938, drill: -3523}).value == 3523
    assert read({buy: -5938, "us-gaap:PaymentsToAcquireMachineryAndEquipment": -5}).value is None
    assert read({buy: -5938, drill: 0, "us-gaap:PaymentsToAcquireMachineryAndEquipment": -5}).value is None


# ------------------------------------------------------------------ branchement

def _row(capex=None, **kw):
    return f10.FinancialYear(END, {"capex": capex}, original=SimpleNamespace(accession="A", filed=date(2026, 2, 1)), **kw)


def _run(monkeypatch, row, facts, roles, labels="plain"):
    calls = []

    async def fetch(cik, accession):
        calls.append(accession)
        if isinstance(facts, Exception):
            raise facts
        return facts

    async def calc(cik, accession):
        if isinstance(roles, Exception):
            raise roles
        return roles

    monkeypatch.setattr(instance, "fetch_instance", fetch)
    async def labelled(cik, accession):
        if isinstance(labels, Exception):
            raise labels
        read_labels.append(accession)
        return labels if labels != "plain" else plain({a.child for role in roles for a in role.arcs})

    read_labels = []
    monkeypatch.setattr(calculation, "fetch_calculation", calc)
    monkeypatch.setattr(cl, "fetch_labels", labelled)
    asyncio.run(pipeline.capex_from_cash_flow_structure(1, row))
    assert len(read_labels) <= 1
    return calls


def test_the_row_is_filled(monkeypatch):
    roles, facts = flow({"psx:CapitalExpendituresAndInvestments": -2233})
    row = _row()
    assert _run(monkeypatch, row, facts, roles, {"psx:X": ("y",)}) == ["A"]
    assert (row["capex"], row.capex_method, row.capex_note) == (2233, cs.METHOD_LINES, cs.NOTE_INVESTMENTS)
    assert row.capex_lines == (("psx:CapitalExpendituresAndInvestments", 2233),) and f10.capex_reason(row) is None


def test_a_known_capex_is_never_read_again(monkeypatch):
    roles, facts = flow({"us-gaap:PaymentsForCapitalImprovements": -9})
    for known in (5.0, 0.0):
        row = _row(known, capex_method="tagged", sources={"capex": SimpleNamespace(tag="PaymentsToAcquirePropertyPlantAndEquipment")})
        assert _run(monkeypatch, row, facts, roles) == [] and row["capex"] == known and row.capex_method == "tagged"


def test_reasons_when_unknown(monkeypatch):
    row = _row()
    _run(monkeypatch, row, *reversed(flow({"us-gaap:PaymentsToAcquireRealEstate": -9})))
    assert f10.capex_reason(row) == "unclassified_lines" and row.capex_method is None
    row = _row()
    _run(monkeypatch, row, *reversed(flow({"us-gaap:PaymentsToAcquireLoansReceivable": -9})))
    assert f10.capex_reason(row) == "not_reported"
    for facts in (None, EdgarError(ErrorCode.PARSE_FAILED, "x")):
        row = _row()
        _run(monkeypatch, row, facts, None)
        assert row["capex"] is None and f10.capex_reason(row) == "not_reported"


NOT_SERVED = [ErrorCode.UPSTREAM_ERROR, ErrorCode.TIMEOUT, ErrorCode.NO_RESULTS]
REFUSED = [ErrorCode.RATE_LIMITED, ErrorCode.IDENTITY_REJECTED]


@pytest.mark.parametrize("code", NOT_SERVED)
def test_a_file_the_sec_does_not_serve_leaves_only_capex_unknown(monkeypatch, code):      # pgol-20201231_cal.xml
    _, facts = flow({"us-gaap:PaymentsForCapitalImprovements": -9})
    for f, r in ((facts, EdgarError(code, "x")), (EdgarError(code, "x"), None)):
        row = _row()
        _run(monkeypatch, row, f, r)
        assert row["capex"] is None and f10.capex_reason(row) == "source_unavailable"


@pytest.mark.parametrize("code", REFUSED)
def test_a_refused_request_stays_an_error(monkeypatch, code):
    with pytest.raises(EdgarError):
        _run(monkeypatch, _row(), [], EdgarError(code, "x"))


def _securities(monkeypatch, code):
    async def calc(cik, accession):
        raise EdgarError(code, "x")

    monkeypatch.setattr(calculation, "fetch_calculation", calc)
    row = _row(sources={"cash": SimpleNamespace(tag="Cash")}, excess_cash_reason="unclassified_securities")
    asyncio.run(pipeline.securities_from_balance_structure(1, row, []))
    return row


@pytest.mark.parametrize("code", NOT_SERVED)
def test_securities_structure_not_served(monkeypatch, code):
    row = _securities(monkeypatch, code)
    assert (row["excess_cash"], row.excess_cash_reason, row.structure_unknown) == (None, "source_unavailable", "source_unavailable")


@pytest.mark.parametrize("code", REFUSED)
def test_securities_structure_refused_stays_an_error(monkeypatch, code):
    with pytest.raises(EdgarError):
        _securities(monkeypatch, code)


@pytest.mark.parametrize(("kw", "reason"), [
    ({"debt": nz.DebtResult(None, "unavailable")}, "not_reported"),
    ({"debt": nz.DebtResult(None, "unavailable"), "borrowings_unclassified": True}, "unclassified_borrowings"),
    ({"debt": nz.DebtResult(None, "components_disagree_with_total")}, "components_disagree_with_total"),
    ({"debt": nz.DebtResult(None, nz.DIMENSIONAL_DEBT_METHOD)}, "borrowings_only_by_dimension"),
    ({"debt": nz.DebtResult(None, "unavailable"), "borrowings_unclassified": True, "conflicts": ("debt",)}, "tag_conflict"),
    ({}, "not_reported"),
])
def test_debt_reason(kw, reason):
    assert f10.debt_reason(f10.FinancialYear(END, {"debt": None}, **kw)) == reason
    assert f10.debt_reason(f10.FinancialYear(END, {"debt": 0.0}, **kw)) is None


@pytest.mark.parametrize(("name", "flagged"), [("LongTermDebt", True), ("InventoryNet", False)])
def test_borrowings_seen_but_not_totalled(monkeypatch, name, flagged):
    async def fetch(cik, accession):
        return [InstanceFact(name, "us-gaap", 5.0, "USD", None, END),
                InstanceFact("Assets", "us-gaap", 9.0, "USD", None, END)]    # 0.1.38 D1: balance sheet printed

    monkeypatch.setattr(instance, "fetch_instance", fetch)
    monkeypatch.setattr(nz, "debt_in_filing", lambda *a, **k: nz.DebtResult(0.0, "none_reported_instance"))
    row = f10.FinancialYear(END, {"debt": None, "cash": None, "excess_cash": None}, revenue_method="chain",
                            debt=nz.DebtResult(None, "unavailable", "A", date(2026, 2, 1)),
                            original=SimpleNamespace(accession="A", filed=date(2026, 2, 1)))
    asyncio.run(pipeline.zero_when_absent_in_instance(None, 1, row))
    assert row.borrowings_unclassified is flagged and (row["debt"] is None) is flagged


# ------------------------------------------------------------------ S23.2 classe d'un libelle imprime

@pytest.mark.parametrize(("text", "kind"), [
    ("Capital expenditures", "capex"), ("Purchases of property, equipment, and intangible assets", "capex"),
    ("Purchase of fixed and intangible assets", "capex"), ("Purchase of tangible and intangible assets", "capex"),
    ("Acquisition of property and equipment", "capex"), ("Acquisitions of property, plant and equipment", "capex"),
    ("Acquisition of fixed assets", "capex"), ("Purchases of laboratory and other equipment", "capex"),
    ("Property additions and dry hole costs", "capex"), ("Capital expenditures on existing real estate", "capex"),
    ("Purchases of premises and equipment", "capex"), ("Nuclear fuel purchases", "capex"), ("Purchase of toolings", "capex"),
    ("Development of Oil and Natural Gas Properties", "capex"), ("Drilling costs", "capex"),
    ("Additions of land and buildings", "capex"), ("Utility plant", "capex"), ("Purchases of property and other equipment", "capex"),
    ("Purchases of equipment and other property", "capex"),
    ("Purchases of equipment, other property", "capex"), ("Acquisition of land, buildings and equipment", "capex"),
    ("Other property and equipment", "partial"), ("Investment in other Fixed Assets", "partial"),
    ("Purchase of corporate office equipment, software, and furniture", "partial"),
    ("Capital expenditures - non-real estate assets", "partial"), ("Increase in non real estate assets", "partial"),
    ("Purchase of computer equipment", "partial"), ("Corporate fixed assets", "partial"), ("Purchase of office equipment", "partial"),
    ("Asset acquisitions", "acquisition"), ("Acquisition of assets, net", "acquisition"), ("GoUSA asset purchase", "acquisition"),
    ("Acquisition of hotel properties, net of cash acquired", "acquisition"), ("Purchases of businesses", "acquisition"),
    ("Deconsolidation of subsidiaries", "acquisition"),
    ("Cash paid for capitalized market approval intangibles", "other"), ("Purchase of intangible assets", "other"),
    ("Acquisition of intangible assets", "other"), ("Patents and trademarks", "other"), ("Capitalized software", "other"), ("Additions to software", "other"),
    ("Purchases of securities", "other"), ("Digital assets", "other"),
    ("Capital and intangible asset expenditures", "capex"),                                                     # Helen of Troy (S26.1)
    ("Investment in non-real estate investments", "doubtful"), ("Purchases of non-real estate property", "partial"),
    ("Purchase of software", "other"),
    ("Purchases of investments", "doubtful"), ("Independent power and other investments", "doubtful"),           # NextEra
    ("Purchases of other assets", "doubtful"), ("Property and licenses", "doubtful"),
    ("Capitalized software development costs", "doubtful"), ("Additions to real estate", "doubtful"), ("Purchase of property", "doubtful"),
    ("Acquisitions of land and buildings and improvements", "doubtful"), ("Acquisition of land", "doubtful"),
    ("Property acquisition, development, and tenant asset expenditures", "doubtful"), ("Acquisition of vessels", "doubtful"),
    ("Capital expenditures and acquisitions", "doubtful"), ("Proceeds from sale of equipment", "doubtful"),
    ("Additions to buildings, improvements and leasing costs", "doubtful"), ("Purchase of equipment loans", "doubtful"),
    ("Purchase of businesses and equipment", "doubtful"), ("Deposits paid for assets", "doubtful"),
    ("Investments in real estate", "doubtful"), ("Investments in development in-process", "doubtful"), ("Midstream", "doubtful"),
])
def test_label_classes(text, kind):
    assert cs.label_class((text,)) == cs.label_class((text.upper(),)) == kind


def test_several_labels_must_agree():
    assert cs.label_class(("Capital expenditures", "Purchase of equipment")) == "capex"
    assert cs.label_class(("Capital expenditures", "Asset acquisitions")) == "doubtful"
    assert cs.label_class(()) is None and cs.label_class(None) is None


@pytest.mark.parametrize(("name", "text", "kind"), [
    ("us-gaap:PaymentsForCapitalImprovements", "Market approval intangibles", "other"),         # Nuvation 2025
    ("us-gaap:PaymentsToAcquireOtherProductiveAssets", "Acquisition of assets, net", "acquisition"),     # Lantheus 2024
    ("us-gaap:PaymentsForCapitalImprovements", None, "doubtful"), ("us-gaap:PaymentsForCapitalImprovements", "Midstream", "doubtful"),
    ("us-gaap:PaymentsForProceedsFromProductiveAssets", "Purchases of property and equipment", "capex"),
    ("us-gaap:PaymentsToAcquireRealEstate", "Acquisition of real estate", "acquisition"), ("x:Anything", None, "doubtful"),
    ("x:Anything", "Other property and equipment", "capex"), ("us-gaap:PaymentsToAcquireInvestments", None, "other"),
    ("us-gaap:PaymentsToAcquireInvestments", "Midstream", "other"), ("us-gaap:PaymentsToAcquireInvestments", "Capital expenditures", "capex"),
    ("us-gaap:PaymentsToAcquireBusinessesGross", "Midstream", "acquisition"),
    ("us-gaap:PaymentsToAcquireBusinessesGross", "Capital expenditures", "conflict"),
    ("psx:CapitalExpendituresAndInvestments", "Purchases of investments", "mixed"),
])
def test_line_class_by_name_and_label(name, text, kind):
    assert cs.line_class(name, {name: (text,)} if text else {}) == kind


def test_an_intangible_line_is_left_out_of_the_sum():                          # Nuvation 2025
    approval = "us-gaap:PaymentsForCapitalImprovements"
    out = read({approval: -8000, "us-gaap:PaymentsToAcquireMachineryAndEquipment": -354}, {approval: ("Market approval intangibles",)})
    assert (out.value, len(out.lines)) == (354, 1)


# ------------------------------------------------------------------ S23.4 balises de repli

FALLBACK = "us-gaap:PaymentsToAcquireProductiveAssets"
IMPROVE = "us-gaap:PaymentsForCapitalImprovements"


def _fallback(monkeypatch, text, lines, *, value=3.0, tag=FALLBACK, roles=None, labels=None):
    row = _row(value, capex_method="tagged", sources={"capex": SimpleNamespace(tag=tag.split(":")[1]), "ocf": 1})
    found, facts = flow(lines)
    if labels is None:
        labels = {**plain(lines), **({tag: (text,)} if text else {})}
        if not text:
            labels.pop(tag, None)
    calls = _run(monkeypatch, row, facts, found if roles is None else roles, labels)
    return row, calls


@pytest.mark.parametrize("tag", [FALLBACK, "us-gaap:PaymentsToAcquireOtherPropertyPlantAndEquipment"])
def test_a_fallback_confirmed_by_its_label_is_kept_without_reading_more(monkeypatch, tag):
    row, calls = _fallback(monkeypatch, "Capital expenditures", {tag: -3, IMPROVE: -60}, tag=tag)
    assert (row["capex"], row.capex_method, row.capex_note, calls) == (3.0, "tagged", None, []) and "capex" in row.sources


@pytest.mark.parametrize("value", [3.0, 0.0])
def test_a_fallback_acquisition_is_replaced(monkeypatch, value):               # Ryan Specialty 2025
    row, _ = _fallback(monkeypatch, "Asset acquisitions", {FALLBACK: -3, IMPROVE: -68}, value=value)
    assert (row["capex"], row.capex_method, row.capex_note) == (68, cs.METHOD_LINES, None)
    assert row.capex_lines == ((IMPROVE, 68),) and "capex" not in row.sources and "ocf" in row.sources


def test_a_partial_line_is_completed(monkeypatch):                             # Permian Resources 2025
    tag, drill = "us-gaap:PaymentsToAcquireOtherPropertyPlantAndEquipment", "us-gaap:PaymentsToExploreAndDevelopOilAndGasProperties"
    row, _ = _fallback(monkeypatch, "Purchases of other property and equipment", {tag: -3, drill: -1966}, tag=tag)
    assert row["capex"] == 1969


@pytest.mark.parametrize(("text", "reason"), [("Other property and equipment", "partial_line"),
                                              ("Asset acquisitions", "not_capex_line"), ("Patents and trademarks", "not_capex_line")])
def test_a_refused_fallback_that_cannot_be_read_becomes_unknown(monkeypatch, text, reason):
    row, _ = _fallback(monkeypatch, text, {FALLBACK: -3, "x:PaymentsToAcquireVessels": -60})
    assert (row["capex"], row.capex_method, row.capex_lines, f10.capex_reason(row)) == (None, None, (), reason)
    assert "capex" not in row.sources


def test_a_partial_line_that_is_the_whole_capex_is_kept(monkeypatch):
    row, _ = _fallback(monkeypatch, "Other property and equipment", {FALLBACK: -3, "us-gaap:PaymentsToAcquireBusinessesGross": -60})
    assert (row["capex"], row.capex_method, row.capex_note) == (3.0, "tagged", None) and "capex" in row.sources


@pytest.mark.parametrize("text", ["Purchases of other assets", None])
def test_a_doubtful_or_missing_line_is_kept_with_a_note(monkeypatch, text):
    row, _ = _fallback(monkeypatch, text, {FALLBACK: -3})
    assert (row["capex"], row.capex_method, row.capex_note) == (3.0, "tagged", cs.NOTE_UNCONFIRMED)


def test_a_fallback_that_is_not_on_the_statement_is_read_there(monkeypatch):   # Hims & Hers 2025
    row, _ = _fallback(monkeypatch, None, {IMPROVE: -226}, value=242.6)
    assert (row["capex"], row.capex_note) == (226, None)


@pytest.mark.parametrize("code", NOT_SERVED)
def test_labels_not_served(monkeypatch, code):
    row, calls = _fallback(monkeypatch, None, {FALLBACK: -3}, labels=EdgarError(code, "x"))
    assert (row["capex"], row.capex_note, calls) == (3.0, cs.NOTE_UNCONFIRMED, [])
    row = _row()
    roles, facts = flow({IMPROVE: -9})
    _run(monkeypatch, row, facts, roles, EdgarError(code, "x"))
    assert f10.capex_reason(row) == "source_unavailable"


@pytest.mark.parametrize("code", REFUSED)
def test_labels_refused_stay_an_error(monkeypatch, code):
    with pytest.raises(EdgarError):
        _fallback(monkeypatch, None, {FALLBACK: -3}, labels=EdgarError(code, "x"))


def test_without_readable_labels_nothing_is_gained(monkeypatch):
    row = _row()
    roles, facts = flow({IMPROVE: -9})
    _run(monkeypatch, row, facts, roles, None)
    assert row["capex"] is None and f10.capex_reason(row) == "not_reported"


def test_labels_are_not_fetched_when_they_cannot_help(monkeypatch):
    roles, facts = flow({IMPROVE: -9}, total=-50)
    _run(monkeypatch, _row(), facts, roles, AssertionError("fetched"))


# ------------------------------------------------------------------ 0.1.19, S26 : capex retire ou gonfle a tort

def test_bxp_other_investing_line_is_left_out():                                 # BXP 2025 : 3 538 000 $ de trop en 0.1.18
    other = "us-gaap:PaymentsForProceedsFromOtherInvestingActivities"
    lines = {"bxp:PaymentsForRealEstateDevelopment": -683_750_000, "bxp:PaymentsForRecurringCapitalExpenditures": -216_687_000,
             "bxp:PaymentsForTenantImprovements": -338_808_000, other: -3_538_000}
    out = read(lines, {n: ("Capital expenditures",) for n in list(lines)[:3]} | {other: ("Investment in non-real estate investments",)})
    assert out.value == 683_750_000 + 216_687_000 + 338_808_000 == 1_239_245_000


def _only(lines, qname, **kw):
    roles, facts = flow(lines, **kw)
    return cs.only_outflow(roles, facts, END, qname)


def test_only_outflow_is_the_single_nonzero_line():
    assert _only({FALLBACK: -12_685_000}, FALLBACK) == 12_685_000
    assert _only({FALLBACK: -12_685_000, IMPROVE: 0}, FALLBACK) == 12_685_000
    assert _only({FALLBACK: -5, IMPROVE: -7}, FALLBACK) is None                 # une autre sortie
    assert _only({FALLBACK: -5, "us-gaap:ProceedsFromSaleOfPropertyPlantAndEquipment": 2}, FALLBACK) is None
    assert _only({IMPROVE: -5}, FALLBACK) is None                              # la ligne cherchee n'est pas la seule
    assert _only({FALLBACK: 4}, FALLBACK) is None                              # une entree d'argent n'est pas un montant paye


def test_only_outflow_zero_needs_every_line_and_the_total_at_zero():
    assert _only({FALLBACK: 0, IMPROVE: 0}, FALLBACK) == 0.0
    assert _only({"us-gaap:PaymentsToAcquireInvestments": -100, "us-gaap:ProceedsFromSaleMaturityAndCollectionsOfInvestments": 100,
                  FALLBACK: 0}, FALLBACK) is None                              # deux flux qui se compensent


def test_only_outflow_needs_a_proven_total_and_a_structure():
    assert cs.only_outflow(None, [], END, FALLBACK) is None
    assert _only({FALLBACK: -5}, FALLBACK, total=-9) is None                    # somme differente du total publie


def test_zero_fallback_kept_when_nothing_was_invested(monkeypatch):             # NRX 2024
    row, _ = _fallback(monkeypatch, "Purchase of computer equipment", {FALLBACK: 0}, value=0.0)
    assert (row["capex"], row.capex_method, row.capex_note, row.capex_unknown) == (0.0, "tagged", None, None) and "capex" in row.sources


def test_zero_fallback_refused_when_flows_offset(monkeypatch):
    lines = {FALLBACK: 0, "us-gaap:PaymentsToAcquireInvestments": -100, "us-gaap:ProceedsFromSaleMaturityAndCollectionsOfInvestments": 100}
    row, _ = _fallback(monkeypatch, "Purchase of computer equipment", lines, value=0.0)
    assert row["capex"] is None and f10.capex_reason(row) == "partial_line"


def test_only_intangible_outflow_is_kept_with_a_note(monkeypatch):               # WM Technology 2025
    row, _ = _fallback(monkeypatch, "Capitalized software and expenditures", {FALLBACK: -12_685_000}, value=12_685_000.0)
    assert cs.NOTE_INTANGIBLES == "intangibles_only"
    assert (row["capex"], row.capex_method, row.capex_note) == (12_685_000.0, "tagged", "intangibles_only")
    assert "capex" in row.sources and f10.capex_reason(row) is None


def test_intangible_beside_another_outflow_stays_refused(monkeypatch):
    row, _ = _fallback(monkeypatch, "Capitalized software", {FALLBACK: -12, "us-gaap:PaymentsToAcquireInvestments": -3}, value=12.0)
    assert row["capex"] is None and f10.capex_reason(row) == "not_capex_line"


def test_negative_software_purchase_stays_refused(monkeypatch):                  # Crona 2021
    row, _ = _fallback(monkeypatch, "Purchase of software", {FALLBACK: 20_000}, value=-20_000.0)
    assert row["capex"] is None and f10.capex_reason(row) == "not_capex_line"


def test_acquisition_alone_stays_refused(monkeypatch):                           # Traws 2025
    row, _ = _fallback(monkeypatch, "Asset acquisitions", {FALLBACK: -3}, value=3.0)
    assert row["capex"] is None and f10.capex_reason(row) == "not_capex_line"


# ------------------------------------------------------------------ revue finale 0.1.19

@pytest.mark.parametrize("text", ["Purchases of securities", "Purchase of digital assets", "Loans to affiliates",
                                  "Premiums paid on insurance policies"])
def test_only_an_intangible_label_is_kept_as_intangibles_only(monkeypatch, text):
    row, _ = _fallback(monkeypatch, text, {FALLBACK: -5_000_000}, value=5_000_000.0)
    assert row["capex"] is None and f10.capex_reason(row) == "not_capex_line" and row.capex_note is None


@pytest.mark.parametrize("text", ["Purchase of intangible assets", "Capitalized software", "Patents and trademarks"])
def test_intangible_labels_are_still_kept(monkeypatch, text):
    row, _ = _fallback(monkeypatch, text, {FALLBACK: -5_000_000}, value=5_000_000.0)
    assert (row["capex"], row.capex_note) == (5_000_000.0, "intangibles_only")


def test_a_zero_kept_after_a_refused_label_is_not_confirmed_capex(monkeypatch):
    row, _ = _fallback(monkeypatch, "Acquisition of business", {FALLBACK: 0}, value=0.0)
    assert row["capex"] == 0.0 and row.capex_zero_proven is True
    assert pipeline.capex_confirmed(row) is False
