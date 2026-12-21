"""Dette en billets, tresorerie hors part bloquee, garde des titres (REGISTER "Serveur MCP 0.1.13", B4 a B6).

Faits synthetiques en M$ aux montants reels (ORCL 2025, CVX 2025, SBUX 2025, DIS 2026, NEE 2025).
"""
from __future__ import annotations

import asyncio
from datetime import date

import pytest
from test_financials_10y import _cf

from value_machine import pipeline
from value_machine.providers.sec_edgar import calculation, instance
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode
from value_machine.quant import financials_10y as f10
from value_machine.quant import normalizer as nz

END = date(2025, 12, 31)
FILED, ACC = "2026-02-10", "k25"
LATER_FILED, LATER_ACC = "2027-02-10", "k26"
LTN, CHECK = "LongTermNotesPayable", "DebtLongtermAndShorttermCombinedAmount"
TOTAL_CASH = "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"
RCC, RCN = "RestrictedCashCurrent", "RestrictedCashNoncurrent"


def _bal(**by_tag):
    """tag -> valeur (ou liste de faits (val, end, filed, accn)) du bilan 2025 ; renvoie les entrees de _cf."""
    out = {}
    for tag, v in by_tag.items():
        facts = v if isinstance(v, list) else [(v, "2025-12-31", FILED, ACC)]
        out[tag] = [(val, end, filed, None, accn, "10-K") for val, end, filed, accn in facts]
    return out


def _orcl(**changes):
    """Oracle 2025 : billets 85 297, courant 7 271, controle 92 568, location-financement 2 934 (courant 257,
    non courant tague 2 700 : faux, 2 677 dans le 10-K suivant), papier commercial detenu a l'actif 11 712."""
    tags = {LTN: 85_297, "DebtCurrent": 7_271, CHECK: 92_568, "FinanceLeaseLiability": 2_934,
            "FinanceLeaseLiabilityCurrent": 257, "FinanceLeaseLiabilityNoncurrent": 2_700,
            "CommercialPaperAtCarryingValue": 11_712, "Liabilities": 1}
    tags.update(changes)
    return _bal(**{t: v for t, v in tags.items() if v is not None})


def _notes(tags, accession=ACC, filed=date(2026, 2, 10)):
    return nz.notes_payable_debt(_cf(tags), END, accession, filed)


def _by_year(tags, *, proven_tags=True):
    ends = {END: (ACC, date.fromisoformat(FILED))}
    return nz.debt_by_year(_cf(tags), ends, proven_tags=proven_tags)[END]


# ------------------------------------------------------------------ B4 : dette, voie 4

def test_oracle_2025_notes_plus_current_plus_total_finance_lease():
    d = _notes(_orcl())
    assert (d.value, d.method) == (95_502, "notes_payable_checked")
    assert (d.accession, d.filed, d.assumed_zero) == (ACC, date(2026, 2, 10), ())
    assert d.noncurrent == 85_297 + (2_934 - 257)
    assert d.components == ((LTN, 85_297), ("DebtCurrent", 7_271), ("FinanceLeaseLiability", 2_934))
    assert sum(v for _, v in d.components) == d.value


def test_the_noncurrent_lease_tag_is_never_read():
    """2 700 (faux) ou 2 677 dans le 10-K suivant : la valeur n'en depend pas."""
    tags = _orcl(FinanceLeaseLiabilityNoncurrent=[(2_700, "2025-12-31", FILED, ACC),
                                                  (2_677, "2025-12-31", LATER_FILED, LATER_ACC)])
    assert _notes(tags).value == 95_502
    assert _notes(_orcl(FinanceLeaseLiabilityNoncurrent=None)).noncurrent == 85_297 + 2_677


def test_noncurrent_is_unknown_when_the_current_lease_is_not_tagged():
    d = _notes(_orcl(FinanceLeaseLiabilityCurrent=None))
    assert d.value == 95_502 and d.noncurrent is None


def test_commercial_paper_held_as_an_asset_is_never_read():
    d = _notes(_orcl())
    assert d.value == 95_502
    assert all(name != "CommercialPaperAtCarryingValue" for name, _ in d.components)


def test_no_control_total_means_no_value():
    assert _notes(_orcl(**{CHECK: None})) is None
    assert _by_year(_orcl(**{CHECK: None})).method == "unavailable"


def test_a_wrong_control_total_means_no_value():
    assert _notes(_orcl(**{CHECK: 92_568 * 1.0051})) is None
    assert _by_year(_orcl(**{CHECK: 92_568 * 1.0051})).value is None


def test_control_total_within_half_a_percent_is_accepted():
    d = _notes(_orcl(**{CHECK: 92_568 * 1.0049}))
    assert d is not None and d.value == 95_502
    assert _notes(_orcl(**{CHECK: 92_568 * 0.9951})) is not None


def test_notes_without_debt_current_use_notes_payable_current_plus_short_term_paper():
    tags = _orcl(DebtCurrent=None, NotesPayableCurrent=6_771, CommercialPaper=500, **{CHECK: 85_297 + 6_771 + 500})
    d = _notes(tags)
    assert d.value == 85_297 + 6_771 + 500 + 2_934
    assert d.components == ((LTN, 85_297), ("NotesPayableCurrent", 6_771), ("CommercialPaper", 500),
                            ("FinanceLeaseLiability", 2_934))
    assert sum(v for _, v in d.components) == d.value


def test_notes_payable_current_without_short_term_paper_counts_zero_and_is_listed():
    d = _notes(_orcl(DebtCurrent=None, NotesPayableCurrent=7_271))
    assert d.value == 95_502 and "ShortTermBorrowings|CommercialPaper" in d.assumed_zero


def test_no_current_component_means_no_value():
    assert _notes(_orcl(DebtCurrent=None, CommercialPaper=500)) is None
    assert _notes(_orcl(DebtCurrent=None, CommercialPaper=500, **{CHECK: 85_297})) is None   # meme si le controle colle


def test_no_finance_lease_counts_zero_and_is_listed():
    d = _notes(_orcl(FinanceLeaseLiability=None, FinanceLeaseLiabilityCurrent=None,
                     FinanceLeaseLiabilityNoncurrent=None))
    assert d.value == 85_297 + 7_271 and d.assumed_zero == ("FinanceLeaseLiability",)
    assert d.noncurrent == 85_297
    assert d.components[-1] == ("FinanceLeaseLiability", 0.0)


def _no_total(**parts):
    """Billets 1 000, courant 100, controle 1 100, aucun total de location-financement."""
    return _bal(**{LTN: 1_000, "DebtCurrent": 100, CHECK: 1_100, "Liabilities": 1, **parts})


@pytest.mark.parametrize("parts", [{"FinanceLeaseLiabilityCurrent": 50, "FinanceLeaseLiabilityNoncurrent": 400},
                                   {"FinanceLeaseLiabilityCurrent": 50},
                                   {"FinanceLeaseLiabilityNoncurrent": 400}])
def test_lease_parts_tagged_without_the_total_mean_no_value(parts):
    assert _notes(_no_total(**parts)) is None
    assert _by_year(_no_total(**parts)).method == "unavailable"


def test_zero_lease_parts_without_the_total_keep_the_assumed_zero():
    d = _notes(_no_total(FinanceLeaseLiabilityCurrent=0, FinanceLeaseLiabilityNoncurrent=0))
    assert d.value == 1_100 and d.assumed_zero == ("FinanceLeaseLiability",)
    assert _notes(_no_total()).value == 1_100


def test_the_noncurrent_lease_tag_is_not_read_when_the_total_is_tagged_even_in_conflict():
    tags = _orcl(FinanceLeaseLiabilityNoncurrent=[(2_700, "2025-12-31", FILED, ACC), (9, "2025-12-31", FILED, ACC)])
    assert _notes(tags).value == 95_502


def test_a_conflict_on_the_noncurrent_lease_tag_read_without_the_total_gives_none():
    tags = _no_total(FinanceLeaseLiabilityNoncurrent=[(400, "2025-12-31", FILED, ACC), (500, "2025-12-31", FILED, ACC)])
    assert _notes(tags) is None


def test_without_long_term_notes_there_is_no_value():
    assert _notes(_orcl(**{LTN: None})) is None


def test_existing_routes_come_first_and_keep_their_value():
    tags = _orcl(LongTermDebtNoncurrent=80_000)
    d = _by_year(tags)
    # S29.11.1 (0.1.21) : 80 000 + 7 271 ne concorde avec aucun total publie (92 568) -> DebtCurrent non prouvee
    assert (d.value, d.method, d.note) == (80_000 + 2_934, "excl_finance_leases", "current_debt_unproven")


def test_a_later_filing_comes_before_the_notes_route():
    tags = {**_orcl(), **_bal(LongTermDebtNoncurrent=[(70_000, "2025-12-31", LATER_FILED, LATER_ACC)]),
            "Liabilities": [(1, "2025-12-31", FILED, None, ACC, "10-K"),
                            (1, "2025-12-31", LATER_FILED, None, LATER_ACC, "10-K")]}
    d = _by_year(tags)
    assert d.method == "excl_finance_leases_later_filing" and d.value == 70_000 and d.accession == LATER_ACC


def test_the_notes_route_reads_the_original_filing_only():
    tags = {**_bal(**{LTN: [(85_297, "2025-12-31", LATER_FILED, LATER_ACC)],
                      "DebtCurrent": [(7_271, "2025-12-31", LATER_FILED, LATER_ACC)],
                      CHECK: [(92_568, "2025-12-31", LATER_FILED, LATER_ACC)]}),
            "Liabilities": [(1, "2025-12-31", FILED, None, ACC, "10-K"),
                            (1, "2025-12-31", LATER_FILED, None, LATER_ACC, "10-K")]}
    assert _by_year(tags).method == "unavailable"


@pytest.mark.parametrize("tag", [LTN, "DebtCurrent", CHECK, "NotesPayableCurrent", "FinanceLeaseLiability",
                                 "FinanceLeaseLiabilityCurrent"])
def test_a_conflict_on_a_new_tag_leaves_the_debt_unavailable(tag):
    tags = _orcl(**{tag: [(1_000, "2025-12-31", FILED, ACC), (2_000, "2025-12-31", FILED, ACC)]})
    if tag == "NotesPayableCurrent":
        tags.pop("DebtCurrent")                                # la part courante vient alors de NotesPayableCurrent
    d = _by_year(tags)
    assert d.value is None and d.method == "unavailable" and d.accession == ACC


def test_the_notes_route_does_not_take_over_all_zero_filings(monkeypatch):
    """Billets, part courante et controle a 0 : la preuve d'absence de l'instance garde la part non courante."""
    tags = _bal(**{LTN: 0, "DebtCurrent": 0, CHECK: 0, "FinanceLeaseLiability": 100,
                   "FinanceLeaseLiabilityNoncurrent": 80, "Liabilities": 1})
    assert _notes(tags) is None
    out = {}
    for on in (False, True):
        cf, row = _fin(tags, proven_tags=on)
        assert row.debt_method == "unavailable"

        async def fetch(cik, accession):
            return _with_assets([])

        monkeypatch.setattr(instance, "fetch_instance", fetch)
        asyncio.run(pipeline.zero_when_absent_in_instance(cf, 1, row))
        out[on] = (row["debt"], row["debt_noncurrent"], row.debt_method)
    assert out[True] == out[False] == (100, 80, "none_reported_instance")


def test_rules_off_the_notes_route_is_not_tried():
    assert _by_year(_orcl(), proven_tags=False).method == "unavailable"
    assert _by_year(_orcl()).value == 95_502


def _fin(tags, *, proven_tags=True):
    cf = _cf({"Revenues": [(100, "2025-12-31", FILED, "2024-12-31", ACC, "10-K")], **tags})
    return cf, f10.build_financials(cf, years=1, proven_tags=proven_tags)[0]


def test_build_financials_carries_the_notes_debt_and_rules_off_reproduce_0_1_12():
    _, row = _fin(_orcl())
    assert row["debt"] == 95_502 and row.debt_method == "notes_payable_checked"
    assert row["debt_noncurrent"] == 85_297 + 2_677
    _, off = _fin(_orcl(), proven_tags=False)
    assert off["debt"] is None and off.debt_method == "unavailable"


def test_nothing_later_in_the_pipeline_overwrites_or_adds_to_the_notes_debt(monkeypatch):
    cf, row = _fin({**_orcl(FinanceLeaseLiabilityCurrent=None),
                    **_bal(CashAndCashEquivalentsAtCarryingValue=10, ShortTermInvestments=5)})
    assert row["excess_cash"] == 15 and row["debt_noncurrent"] is None
    reads = []

    async def fetch(cik, accession):
        reads.append(accession)
        return _with_assets([instance.InstanceFact(n, "us-gaap", v, "USD", None, END, ()) for n, v in (
            ("LongTermDebtNoncurrent", 777.0), ("FinanceLeaseLiability", 2_934.0),
            ("FinanceLeaseLiabilityCurrent", 257.0), ("FinanceLeaseLiabilityNoncurrent", 2_677.0))])

    async def no_structure(cik, accession):
        return None

    monkeypatch.setattr(instance, "fetch_instance", fetch)
    monkeypatch.setattr(calculation, "fetch_calculation", no_structure)
    asyncio.run(pipeline.zero_when_absent_in_instance(cf, 1, row))
    asyncio.run(pipeline.cash_from_total(cf, 1, row))
    assert reads == []                                     # ni dette ni titres ni tresorerie a prouver
    asyncio.run(pipeline.complete_last_year_from_instance(1, row))
    assert reads == [ACC]                                  # seule la part non courante est completee
    assert row["debt"] == 95_502 and row.debt.method == "notes_payable_checked"
    assert row.debt.components[-1] == ("FinanceLeaseLiability", 2_934)
    assert row["debt_noncurrent"] == 85_297 + 2_677


# ------------------------------------------------------------------ B5 : tresorerie

def _with_assets(facts):
    """0.1.38 D1: a real filing prints its balance sheet, so the instance carries ``Assets`` at each date."""
    if facts is None:                       # absent instance stays absent
        return None
    facts = list(facts)
    ends = {f.end for f in facts if f.start is None} or {END}
    return facts + [instance.InstanceFact("Assets", "us-gaap", 1e9, "USD", None, e, ()) for e in sorted(ends)]


def _inst(name, value, *, start=None, end=END, taxonomy="us-gaap", unit="USD", dims=()):
    return instance.InstanceFact(name, taxonomy, value, unit, start, end, dims)


def _cash_row(tags, *, proven_tags=True):
    return _fin(_bal(**tags), proven_tags=proven_tags)


def _run_cash(monkeypatch, cf, row, facts, calls=None):
    async def fetch(cik, accession):
        if calls is not None:
            calls.append((cik, accession))
        if isinstance(facts, Exception):
            raise facts
        return _with_assets(facts)

    monkeypatch.setattr(instance, "fetch_instance", fetch)
    asyncio.run(pipeline.cash_from_total(cf, 1, row))


def test_cvx_2025_both_parts_tagged_need_no_instance(monkeypatch):
    cf, row = _cash_row({TOTAL_CASH: 7_285, RCC: 174, RCN: 818})
    assert row["cash"] is None
    calls = []
    _run_cash(monkeypatch, cf, row, [], calls)
    assert row["cash"] == 7_285 - 174 - 818 == 6_293 and row.cash_method == "total_minus_restricted"
    assert row.sources["cash"].tag == TOTAL_CASH and row.sources["cash"].accession == ACC
    assert calls == []


def test_sbux_2025_untagged_parts_count_zero_when_the_instance_has_no_other_fact(monkeypatch):
    cf, row = _cash_row({TOTAL_CASH: 3_220})
    calls = []
    facts = [_inst(TOTAL_CASH, 3_220), _inst("RestrictedCashCurrent", 0),
             _inst("CashAndCashEquivalentsAtCarryingValue", 3_000),
             # variation de periode (flux) : pas de la tresorerie bloquee
             _inst("RestrictedCashAndCashEquivalentsPeriodIncreaseDecreaseIncludingExchangeRateEffect", 40,
                   start=date(2025, 1, 1)),
             _inst("RestrictedCashAndCashEquivalentsAtCarryingValue", 90, end=date(2024, 12, 31)),
             _inst("OtherRestrictedCash", 5, unit="EUR"),
             _inst("OtherRestrictedCash", 6, dims=(("us-gaap:AxisA", "us-gaap:MemberA"),))]
    _run_cash(monkeypatch, cf, row, facts, calls)
    assert row["cash"] == 3_220 and row.cash_method == "total_minus_restricted"
    assert calls == [(1, ACC)]


def test_an_extension_restricted_cash_fact_blocks(monkeypatch):
    cf, row = _cash_row({TOTAL_CASH: 3_220})
    ext = _inst("RestrictedCashHeldInTrust", 12, taxonomy="http://www.example.com/20251231")
    _run_cash(monkeypatch, cf, row, [ext])
    assert row["cash"] is None and row.cash_method is None


def test_one_part_tagged_the_other_must_be_proven_absent(monkeypatch):
    cf, row = _cash_row({TOTAL_CASH: 7_285, RCC: 174})
    _run_cash(monkeypatch, cf, row, [_inst(RCC, 174), _inst(RCN, 818)])
    assert row["cash"] is None                               # la part non taguee existe dans l'instance
    cf, row = _cash_row({TOTAL_CASH: 7_285, RCC: 174})
    _run_cash(monkeypatch, cf, row, [_inst(RCC, 174), _inst(TOTAL_CASH, 7_285)])
    assert row["cash"] == 7_285 - 174


def test_unreadable_or_absent_instance_leaves_cash_unknown(monkeypatch):
    for facts in (None, EdgarError(ErrorCode.PARSE_FAILED, "xml illisible")):
        cf, row = _cash_row({TOTAL_CASH: 3_220})
        _run_cash(monkeypatch, cf, row, facts)
        assert row["cash"] is None and row.cash_method is None


def test_other_instance_errors_propagate(monkeypatch):
    cf, row = _cash_row({TOTAL_CASH: 3_220})
    with pytest.raises(EdgarError):
        _run_cash(monkeypatch, cf, row, EdgarError(ErrorCode.UPSTREAM_ERROR, "SEC down"))


def test_known_cash_is_unchanged_and_no_instance_is_read(monkeypatch):
    cf, row = _cash_row({TOTAL_CASH: 3_220, "CashAndCashEquivalentsAtCarryingValue": 3_000})
    calls = []
    _run_cash(monkeypatch, cf, row, [], calls)
    assert row["cash"] == 3_000 and row.cash_method == "tagged" and calls == []


def test_cash_in_conflict_is_left_alone(monkeypatch):
    cf, row = _cash_row({TOTAL_CASH: 7_285, RCC: 174, RCN: 818})
    row.conflicts = ("cash",)
    _run_cash(monkeypatch, cf, row, [])
    assert row["cash"] is None


@pytest.mark.parametrize("tag", [TOTAL_CASH, RCC, RCN])
def test_a_conflict_on_a_new_cash_tag_keeps_the_issuer_and_the_cash_unknown(monkeypatch, tag):
    tags = {TOTAL_CASH: 7_285, RCC: 174, RCN: 818}
    tags[tag] = [(1, "2025-12-31", FILED, ACC), (2, "2025-12-31", FILED, ACC)]
    cf, row = _cash_row(tags)
    _run_cash(monkeypatch, cf, row, [])
    assert row["cash"] is None and "cash" in row.conflicts


def test_a_subtotal_excess_cash_does_not_change(monkeypatch):
    cf, row = _cash_row({TOTAL_CASH: 3_220, "CashCashEquivalentsAndShortTermInvestments": 9_000})
    assert row["excess_cash"] == 9_000
    _run_cash(monkeypatch, cf, row, [])
    assert row["cash"] == 3_220 and row["excess_cash"] == 9_000


def test_a_subtotal_excess_cash_wins_even_when_securities_are_tagged(monkeypatch):
    cf, row = _cash_row({TOTAL_CASH: 3_220, "CashCashEquivalentsAndShortTermInvestments": 9_000,
                         "ShortTermInvestments": 800})
    assert row["excess_cash"] == 9_000
    _run_cash(monkeypatch, cf, row, [])
    assert row["cash"] == 3_220 and row["excess_cash"] == 9_000


def test_excess_cash_follows_the_existing_rule_once_cash_is_found(monkeypatch):
    cf, row = _cash_row({TOTAL_CASH: 3_220, "ShortTermInvestments": 800})
    _run_cash(monkeypatch, cf, row, [])
    assert row["excess_cash"] == 4_020 and row.excess_cash_reason is None
    cf, row = _cash_row({TOTAL_CASH: 3_220})                 # titres inconnus : la preuve d'absence decide
    _run_cash(monkeypatch, cf, row, [])
    assert row["cash"] == 3_220 and row["excess_cash"] is None and row.excess_cash_reason == "not_reported"
    asyncio.run(pipeline.zero_when_absent_in_instance(cf, 1, row))
    assert row["excess_cash"] == 3_220 and row.excess_cash_reason is None


def test_cash_method_is_tagged_when_the_chain_has_cash_and_none_when_rules_are_off():
    _, row = _cash_row({"CashAndCashEquivalentsAtCarryingValue": 3_000})
    assert row.cash_method == "tagged"
    _, row = _cash_row({"CashAndCashEquivalentsAtCarryingValue": 3_000}, proven_tags=False)
    assert row.cash_method is None
    _, row = _cash_row({})
    assert row.cash_method is None


def _parse_failed(*_):
    return EdgarError(ErrorCode.PARSE_FAILED, "xml illisible")


def _cvx_report(cr_install, error, *, rules_on=True):
    cr_install(_bal(**{LTN: 0, "LongTermDebtNoncurrent": 100, TOTAL_CASH: 7_285, RCC: 174, RCN: 818}), error)
    return asyncio.run(pipeline.company_report("x", years=1, proven_tags=rules_on)).rows[-1]


def test_gained_cash_with_an_unreadable_instance_keeps_the_issuer(cr):
    row = _cvx_report(cr, _parse_failed())
    assert row["cash"] == 6_293 and row.cash_method == "total_minus_restricted"
    assert row["excess_cash"] is None and row.excess_cash_reason == "not_reported"
    assert row["debt"] == 100


def test_two_step_gained_cash_then_unreadable_instance(monkeypatch):
    cf, row = _cash_row({TOTAL_CASH: 7_285, RCC: 174, RCN: 818})
    _run_cash(monkeypatch, cf, row, [])
    _run_zero(monkeypatch, cf, row, _parse_failed())
    assert row["cash"] == 6_293 and row["excess_cash"] is None and row.excess_cash_reason == "not_reported"
    assert row.zero_from_instance == ()


def test_rules_off_an_unreadable_instance_raises_as_in_0_1_12_and_rules_on_keeps_the_issuer(cr):
    cr({**_orcl(), **_bal(CashAndCashEquivalentsAtCarryingValue=1_000)}, _parse_failed())
    with pytest.raises(EdgarError) as exc:
        asyncio.run(pipeline.company_report("x", years=1, proven_tags=False))
    assert exc.value.code == ErrorCode.PARSE_FAILED
    row = asyncio.run(pipeline.company_report("x", years=1)).rows[-1]      # regle uniforme : tresorerie deja connue
    assert row["cash"] == 1_000 and row["excess_cash"] is None


def test_rules_off_with_the_same_facts_returns_with_cash_unknown(cr):
    row = _cvx_report(cr, _parse_failed(), rules_on=False)
    assert row["cash"] is None and row.cash_method is None


def test_network_errors_after_a_gained_cash_still_raise(cr):
    with pytest.raises(EdgarError) as exc:
        _cvx_report(cr, EdgarError(ErrorCode.UPSTREAM_ERROR, "SEC down"))
    assert exc.value.code == ErrorCode.UPSTREAM_ERROR


def test_network_error_in_the_second_step_raises_even_after_a_gained_cash(monkeypatch):
    cf, row = _cash_row({TOTAL_CASH: 7_285, RCC: 174, RCN: 818})
    _run_cash(monkeypatch, cf, row, [])
    with pytest.raises(EdgarError) as exc:
        _run_zero(monkeypatch, cf, row, EdgarError(ErrorCode.UPSTREAM_ERROR, "SEC down"))
    assert exc.value.code == ErrorCode.UPSTREAM_ERROR


def test_gained_notes_debt_with_an_unreadable_instance_keeps_the_issuer(monkeypatch):
    _, row = _fin(_orcl(FinanceLeaseLiabilityCurrent=None))
    assert row.debt_method == "notes_payable_checked" and row["debt_noncurrent"] is None

    async def boom(cik, accession):
        raise _parse_failed()

    monkeypatch.setattr(instance, "fetch_instance", boom)
    asyncio.run(pipeline.complete_last_year_from_instance(1, row))
    assert row["debt"] == 95_502 and row["debt_noncurrent"] is None


def _boom(monkeypatch, error):
    async def boom(cik, accession):
        raise error

    monkeypatch.setattr(instance, "fetch_instance", boom)


@pytest.mark.parametrize("on", [True, False])
def test_complete_last_year_unreadable_instance_follows_the_rules_switch(monkeypatch, on):
    _, row = _fin(_bal(LongTermDebtNoncurrent=100, FinanceLeaseLiability=9), proven_tags=on)
    assert row["debt_noncurrent"] is None and row.debt_method == "excl_finance_leases"
    _boom(monkeypatch, _parse_failed())
    if on:
        asyncio.run(pipeline.complete_last_year_from_instance(1, row))
        assert row["debt"] == 109 and row["debt_noncurrent"] is None
    else:
        with pytest.raises(EdgarError):
            asyncio.run(pipeline.complete_last_year_from_instance(1, row))


@pytest.mark.parametrize("on", [True, False])
def test_complete_last_year_network_error_always_raises(monkeypatch, on):
    _, row = _fin(_bal(LongTermDebtNoncurrent=100, FinanceLeaseLiability=9), proven_tags=on)
    _boom(monkeypatch, EdgarError(ErrorCode.UPSTREAM_ERROR, "SEC down"))
    with pytest.raises(EdgarError) as exc:
        asyncio.run(pipeline.complete_last_year_from_instance(1, row))
    assert exc.value.code == ErrorCode.UPSTREAM_ERROR


def _added_year_rows(on):
    """2014 de chaine, 2013 ajoutee par B3 (CA prouve) ; aucune balise de dette : dette inconnue a prouver."""
    from test_revenue_proof import EBIT, OPEX, REG, RFC, _a

    cf = _cf({RFC: [_a(100, 2014, "2015-02-27", "k14")], REG: [_a(15_136, 2013, "2014-02-27", "k13")],
              OPEX: [_a(11_895, 2013, "2014-02-27", "k13")], EBIT: [_a(3_241, 2013, "2014-02-27", "k13")]})
    return cf, f10.build_financials(cf, years=5, proven_tags=on)


def _zero_all(monkeypatch, cf, rows, error):
    _boom(monkeypatch, error)
    for r in rows:
        asyncio.run(pipeline.zero_when_absent_in_instance(cf, 1, r))


def test_added_and_chain_rows_with_an_unreadable_instance_keep_the_issuer_when_rules_are_on(monkeypatch):
    cf, rows = _added_year_rows(True)
    assert [r.revenue_method for r in rows] == ["proven_total", "chain"]          # 2013 ajoutee, 2014 de chaine
    assert all(r.debt_method == "unavailable" and r.debt.accession for r in rows)
    _zero_all(monkeypatch, cf, rows, _parse_failed())
    for r in rows:
        assert r["debt"] is None and r.zero_from_instance == ()


def test_unreadable_instance_raises_with_the_rules_off(monkeypatch):
    cf, rows = _added_year_rows(False)
    with pytest.raises(EdgarError) as exc:
        _zero_all(monkeypatch, cf, rows, _parse_failed())
    assert exc.value.code == ErrorCode.PARSE_FAILED


@pytest.mark.parametrize("on", [True, False])
def test_network_error_raises_in_zero_when_absent_in_both_modes(monkeypatch, on):
    cf, rows = _added_year_rows(on)
    with pytest.raises(EdgarError) as exc:
        _zero_all(monkeypatch, cf, rows, EdgarError(ErrorCode.UPSTREAM_ERROR, "SEC down"))
    assert exc.value.code == ErrorCode.UPSTREAM_ERROR


# ------------------------------------------------------------------ B6 : titres courants

def test_restricted_cash_names_stop_counting_as_securities_with_the_rules_on():
    dis = [_inst("RestrictedCashAndInvestmentsCurrent", 55)]
    assert nz.no_securities_reported(dis, END, proven_tags=True) is True
    assert nz.no_securities_reported(dis, END) is False                      # regles coupees : comme en 0.1.12
    assert nz.no_securities_reported(dis, END, proven_tags=False) is False


def test_only_names_that_start_with_restricted_cash_are_released():
    for name in ("RestrictedInvestmentsCurrent", "OtherRestrictedCashAndInvestmentsCurrent",
                 "AvailableForSaleDebtSecuritiesAmortizedCostBasis", "ShortTermInvestments"):
        assert nz.no_securities_reported([_inst(name, 4_181)], END, proven_tags=True) is False
    mixed = [_inst("RestrictedCashAndInvestmentsCurrent", 55), _inst("MarketableSecuritiesCurrent", 3)]
    assert nz.no_securities_reported(mixed, END, proven_tags=True) is False


def _sec_row(*, proven_tags=True):
    return _fin(_bal(CashAndCashEquivalentsAtCarryingValue=1_000), proven_tags=proven_tags)


def _run_zero(monkeypatch, cf, row, facts):
    async def fetch(cik, accession):
        if isinstance(facts, Exception):
            raise facts
        return _with_assets(facts)

    async def no_structure(cik, accession):
        return None

    monkeypatch.setattr(instance, "fetch_instance", fetch)
    monkeypatch.setattr(calculation, "fetch_calculation", no_structure)
    asyncio.run(pipeline.zero_when_absent_in_instance(cf, 1, row))


def test_dis_2026_restricted_cash_and_investments_alone_prove_no_securities(monkeypatch):
    cf, row = _sec_row()
    assert row["excess_cash"] is None and row.excess_cash_reason == "not_reported"
    _run_zero(monkeypatch, cf, row, [_inst("RestrictedCashAndInvestmentsCurrent", 55)])
    assert row["excess_cash"] == 1_000 and row["short_term_securities"] == 0.0
    assert row.excess_cash_reason is None and "short_term_securities" in row.zero_from_instance


def test_dis_with_the_rules_off_stays_blocked(monkeypatch):
    cf, row = _sec_row(proven_tags=False)
    _run_zero(monkeypatch, cf, row, [_inst("RestrictedCashAndInvestmentsCurrent", 55)])
    assert row["excess_cash"] is None


def test_nee_2025_unclassified_securities_leave_excess_cash_unknown(monkeypatch):
    cf, row = _sec_row()
    _run_zero(monkeypatch, cf, row, [_inst("AvailableForSaleDebtSecuritiesAmortizedCostBasis", 4_181)])
    assert row["excess_cash"] is None and row.excess_cash_reason == "unclassified_securities"


def test_restricted_investments_current_always_blocks(monkeypatch):
    cf, row = _sec_row()
    _run_zero(monkeypatch, cf, row, [_inst("RestrictedInvestmentsCurrent", 9)])
    assert row["excess_cash"] is None and row.excess_cash_reason == "unclassified_securities"


def test_unreadable_instance_keeps_the_reason_not_reported(monkeypatch):
    cf, row = _sec_row()
    _run_zero(monkeypatch, cf, row, None)
    assert row["excess_cash"] is None and row.excess_cash_reason == "not_reported"


def test_reason_is_none_when_excess_cash_is_known_and_not_reported_without_cash():
    _, row = _cash_row({"CashAndCashEquivalentsAtCarryingValue": 1, "ShortTermInvestments": 2})
    assert row["excess_cash"] == 3 and row.excess_cash_reason is None
    _, row = _cash_row({})
    assert row["cash"] is None and row.excess_cash_reason == "not_reported"


# ------------------------------------------------------------------ garde de nz.no_other_restricted_cash

def test_no_other_restricted_cash_ignores_the_total_and_the_parts_read():
    facts = [_inst(TOTAL_CASH, 100), _inst(RCC, 5)]
    assert nz.no_other_restricted_cash(facts, END) is False                  # une part non lue est "autre"
    assert nz.no_other_restricted_cash([_inst(TOTAL_CASH, 100)], END) is True
    assert nz.no_other_restricted_cash(facts, END, read=(RCC,)) is True
    assert nz.no_other_restricted_cash([*facts, _inst(RCN, 3)], END, read=(RCC,)) is False
    assert nz.no_other_restricted_cash([*facts, _inst(RCN, 0)], END, read=(RCC,)) is True


def test_no_other_restricted_cash_needs_both_words_and_a_balance_fact():
    assert nz.no_other_restricted_cash([_inst("RestrictedStockValue", 9), _inst("CashAndCashEquivalents", 9)], END)
    assert not nz.no_other_restricted_cash([_inst("RestrictedCashFoo", 9)], END)
    assert not nz.no_other_restricted_cash([_inst("CashRestrictedFoo", 9)], END)
    assert nz.no_other_restricted_cash([_inst("RestrictedCashFoo", 9, end=date(2024, 12, 31))], END)
    assert nz.no_other_restricted_cash([_inst("RestrictedCashFoo", 9, start=date(2025, 1, 1))], END)


# ------------------------------------------------------------------ company_report : regles coupees

@pytest.fixture
def cr(googl_offline, monkeypatch):
    """company_report sur un emetteur synthetique (seams de googl_offline) ; instance : aucun fait."""
    def install(tags, facts):
        cf = _cf({"Revenues": [(100, "2025-12-31", FILED, "2024-12-31", ACC, "10-K")], **tags})

        async def company_facts(cik):
            return cf

        async def fetch(cik, accession):
            if isinstance(facts, Exception):
                raise facts
            return _with_assets(facts)

        monkeypatch.setattr(pipeline, "company_facts", company_facts)
        monkeypatch.setattr(instance, "fetch_instance", fetch)
    return install


def test_company_report_reads_cash_and_debt_with_the_rules_on_and_reproduces_0_1_12_when_off(cr):
    cr({**_orcl(), **_bal(**{TOTAL_CASH: 3_220})}, [_inst(LTN, 85_297)])      # un emprunt non nul : pas de preuve d'absence
    on = asyncio.run(pipeline.company_report("x", years=1)).rows[-1]
    assert (on["cash"], on.cash_method, on["debt"], on.debt_method) == (3_220, "total_minus_restricted", 95_502,
                                                                        "notes_payable_checked")
    assert on["excess_cash"] == 3_220
    off = asyncio.run(pipeline.company_report("x", years=1, proven_tags=False)).rows[-1]
    assert off["cash"] is None and off.cash_method is None and off["excess_cash"] is None
    assert off["debt"] is None and off.debt_method == "unavailable"
    assert off.revenue_method is None


def test_company_report_rules_off_keeps_the_restricted_cash_securities_blocked(cr):
    tags = _bal(CashAndCashEquivalentsAtCarryingValue=1_000)
    cr(tags, [_inst("RestrictedCashAndInvestmentsCurrent", 55)])
    assert asyncio.run(pipeline.company_report("x", years=1)).rows[-1]["excess_cash"] == 1_000
    assert asyncio.run(pipeline.company_report("x", years=1, proven_tags=False)).rows[-1]["excess_cash"] is None


# ------------------------------------------------------------------ titres lus dans la structure du bilan (0.1.15)

CASH_TAG = "CashAndCashEquivalentsAtCarryingValue"
NOTE = ("AvailableForSaleDebtSecuritiesAmortizedCostBasis", 4_181)           # la note qui bloque NEE


def _structure(*children):
    arcs = tuple(calculation.Arc("us-gaap:AssetsCurrent", f"us-gaap:{c}", 1.0, False) for c in (CASH_TAG, "InventoryNet", *children))
    return [calculation.Role("http://x/role/BS", arcs)]


def _run_structure(monkeypatch, row_cf, facts, roles, *, structure=True):
    cf, row = row_cf
    calls = []

    async def fetch(cik, accession):
        return _with_assets(facts)

    async def fetch_calc(cik, accession):
        calls.append((cik, accession))
        if isinstance(roles, Exception):
            raise roles
        return roles

    monkeypatch.setattr(instance, "fetch_instance", fetch)
    monkeypatch.setattr(calculation, "fetch_calculation", fetch_calc)
    asyncio.run(pipeline.zero_when_absent_in_instance(cf, 1, row, structure=structure))
    return row, calls


def test_nee_balance_structure_without_securities_line_proves_zero(monkeypatch):
    facts = [_inst(*NOTE), _inst("AssetsCurrent", 1_500), _inst(CASH_TAG, 1_000), _inst("InventoryNet", 500)]
    row, calls = _run_structure(monkeypatch, _sec_row(), facts, _structure())
    assert row["excess_cash"] == 1_000 and row["short_term_securities"] == 0.0 and row.excess_cash_reason is None
    assert row.securities_method == "balance_structure_zero" and row.securities_lines == ()
    assert calls == [(1, ACC)] and "short_term_securities" not in row.zero_from_instance


def test_balance_structure_reads_the_securities_line(monkeypatch):
    facts = [_inst(*NOTE), _inst("AssetsCurrent", 1_800), _inst(CASH_TAG, 1_000), _inst("InventoryNet", 500),
             _inst("HeldToMaturitySecurities", 300)]
    row, _ = _run_structure(monkeypatch, _sec_row(), facts, _structure("HeldToMaturitySecurities"))
    assert row["short_term_securities"] == 300 and row["excess_cash"] == 1_300 and row.excess_cash_reason is None
    assert row.securities_method == "balance_structure"
    assert row.securities_lines == (("us-gaap:HeldToMaturitySecurities", 300),)


def test_balance_structure_that_fails_a_check_keeps_the_unknown_and_its_reason(monkeypatch):
    facts = [_inst(*NOTE), _inst("AssetsCurrent", 1_900), _inst(CASH_TAG, 1_000), _inst("InventoryNet", 500)]
    row, calls = _run_structure(monkeypatch, _sec_row(), facts, _structure())
    assert row["excess_cash"] is None and row["short_term_securities"] is None
    assert row.excess_cash_reason == "unclassified_securities" and row.securities_method is None
    assert row.structure_unknown == "sum_mismatch" and len(calls) == 1
    row, _ = _run_structure(monkeypatch, _sec_row(), facts, None)
    assert row["excess_cash"] is None and row.structure_unknown == "no_structure"


def test_balance_structure_is_not_read_when_switched_off_or_with_the_0113_rules_off(monkeypatch):
    facts = [_inst(*NOTE), _inst("AssetsCurrent", 1_500), _inst(CASH_TAG, 1_000), _inst("InventoryNet", 500)]
    row, calls = _run_structure(monkeypatch, _sec_row(), facts, _structure(), structure=False)
    assert calls == [] and row["excess_cash"] is None and row.excess_cash_reason == "unclassified_securities"
    row, calls = _run_structure(monkeypatch, _sec_row(proven_tags=False), facts, _structure())
    assert calls == [] and row["excess_cash"] is None


def test_balance_structure_is_not_read_when_the_instance_already_proves_zero_or_the_value_is_known(monkeypatch):
    row, calls = _run_structure(monkeypatch, _sec_row(), [_inst("InventoryNet", 500)], _structure())
    assert calls == [] and row["excess_cash"] == 1_000 and row.securities_method == "none_reported_instance"
    known = _cash_row({CASH_TAG: 1_000, "ShortTermInvestments": 200})
    row, calls = _run_structure(monkeypatch, known, [_inst(*NOTE)], _structure())
    assert calls == [] and row["excess_cash"] == 1_200 and row.securities_method == "tagged"


def test_a_refused_request_on_the_structure_is_a_tool_error(monkeypatch):
    facts = [_inst(*NOTE), _inst("AssetsCurrent", 1_500), _inst(CASH_TAG, 1_000), _inst("InventoryNet", 500)]
    with pytest.raises(EdgarError):
        _run_structure(monkeypatch, _sec_row(), facts, EdgarError(ErrorCode.RATE_LIMITED, "down"))


def test_securities_method_names_the_published_subtotal_and_is_none_when_unknown():
    _, row = _cash_row({"CashCashEquivalentsAndShortTermInvestments": 900})
    assert row["excess_cash"] == 900 and row.securities_method == "cash_and_short_term"
    _, row = _cash_row({CASH_TAG: 1_000})
    assert row["excess_cash"] is None and row.securities_method is None


def test_cash_without_a_known_tag_is_unknown_and_nothing_is_fetched(monkeypatch):
    cf, row = _sec_row()
    row.sources.pop("cash")
    row, calls = _run_structure(monkeypatch, (cf, row), [_inst(*NOTE)], _structure())
    assert calls == [] and row["excess_cash"] is None and row.structure_unknown == "cash_line_missing"


@pytest.mark.parametrize("kw, seen", [({}, True), ({"balance_structure": False}, False)])
def test_company_report_passes_the_switch_down(monkeypatch, googl_offline, kw, seen):
    flags = set()

    async def zero(cf, cik, row, *, structure=True):
        flags.add(structure)
    monkeypatch.setattr(pipeline, "zero_when_absent_in_instance", zero)
    asyncio.run(pipeline.company_report("GOOGL", years=3, **kw))
    assert flags == {seen}


def test_balance_structure_zero_carries_the_note_into_the_row_and_a_read_line_does_not(monkeypatch):
    """0.1.16 (S18) : l'avertissement du zero arrive sur la ligne ; aucune valeur ne change."""
    facts = [_inst(*NOTE), _inst("AssetsCurrent", 3_000), _inst(CASH_TAG, 1_000), _inst("InventoryNet", 500),
             _inst("PrepaidExpenseAndOtherAssetsCurrent", 1_500), _inst("AvailableForSaleSecuritiesDebtSecurities", 400)]
    row, _ = _run_structure(monkeypatch, _sec_row(), facts, _structure("PrepaidExpenseAndOtherAssetsCurrent"))
    assert row["excess_cash"] == 1_000 and row.securities_method == "balance_structure_zero"
    assert row.securities_note == "possibly_in_other_lines"
    row, _ = _run_structure(monkeypatch, _sec_row(), [_inst(*NOTE), _inst("AssetsCurrent", 1_500), _inst(CASH_TAG, 1_000),
                                                      _inst("InventoryNet", 500)], _structure())
    assert row.securities_method == "balance_structure_zero" and row.securities_note is None
