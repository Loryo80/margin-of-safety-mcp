"""red_flags : seuils geles (REGISTER 2026-12-07), statut unknown jamais lu comme clear."""
from __future__ import annotations

import gzip
import json
import re
from datetime import date
from pathlib import Path

import pytest

from value_machine.quant import financials_10y as f10
from value_machine.quant import parser_xbrl as px
from value_machine.quant import red_flags as rf

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = Path(__file__).parent / "fixtures" / "googl_companyfacts.json.gz"
KEYS = ("revenue", "ebit", "rd_expense", "ocf", "capex", "debt", "debt_noncurrent", "current_assets",
        "current_liabilities", "diluted_shares_latest_basis", "operating_lease_liabilities")


def row(year, **v):
    base = dict.fromkeys(KEYS)
    base.update(v)
    return f10.FinancialYear(date(year, 12, 31), base)


def test_thresholds_match_the_register():
    assert (rf.DILUTION_CAGR_MAX, rf.DEBT_PAYBACK_MAX_YEARS, rf.DEBT_PAYBACK_FCF_YEARS) == (0.02, 4.0, 3)
    assert (rf.CAPEX_SURGE_MULTIPLE, rf.CAPEX_SURGE_LOOKBACK_YEARS, rf.CAPEX_SURGE_MIN_YEARS) == (1.5, 10, 5)
    assert (rf.RD_INTENSIVE_MIN, rf.RD_INTENSIVE_YEARS, rf.CURRENT_RATIO_MIN) == (0.05, 3, 2.0)
    assert (rf.AUDITOR_CHANGE_ITEM, rf.NON_RELIANCE_ITEM) == ("4.01", "4.02")
    path = ROOT / "docs" / "REGISTER.md"
    if not path.is_file():
        pytest.skip("register not published (public MCP repository): constants checked above")
    reg = path.read_text(encoding="utf-8")
    for needle in ("+2.0 %/an", "> 4 ans", "1.5 x mediane", ">= 5 annees", ">= 5 %", "< 2.0", "4.01 / 4.02"):
        assert needle in reg, needle
    assert re.search(r"Seuils red_flags \(gele 2026-12-07", reg)


# ------------------------------------------------------------------ dilution

@pytest.mark.parametrize("end_shares,status", [(100 * 1.0199 ** 4, "clear"), (100 * 1.02005 ** 4, "raised"),
                                               (90, "clear")])
def test_net_dilution(end_shares, status):
    rows = [row(2020, diluted_shares_latest_basis=100), row(2024, diluted_shares_latest_basis=end_shares)]
    assert rf.net_dilution(rows).status == status


def test_net_dilution_unknown_with_one_point():
    assert rf.net_dilution([row(2024, diluted_shares_latest_basis=1)]).status == "unknown"


# ------------------------------------------------------------------ dette / FCF

def three(debt, fcfs, **last):
    rows = [row(2022 + i, ocf=f + 10, capex=10) for i, f in enumerate(fcfs)]
    rows[-1].values.update(debt=debt, **last)
    return rows


@pytest.mark.parametrize("debt,fcfs,status,value", [
    (400, [100, 100, 100], "clear", 4.0),            # borne : 4 ans n'est pas > 4
    (401, [100, 100, 100], "raised", 4.01),
    (300, [0, 100, 200], "clear", 3.0),              # moyenne 3 ans, pas le dernier
    (0, [-5, -5, -5], "clear", 0.0),                 # aucune dette
    (10, [0, 0, 0], "raised", None),                 # dette > 0, FCF moyen <= 0
    (10, [-50, 10, 10], "raised", None),
])
def test_debt_payback(debt, fcfs, status, value):
    f = rf.debt_payback(three(debt, fcfs))
    assert f.status == status
    assert f.value == (pytest.approx(value) if value is not None else None)


def test_debt_payback_unknown_cases():
    assert rf.debt_payback(three(None, [1, 1, 1])).status == "unknown"
    rows = three(100, [1, 1, 1])
    rows[0].values["capex"] = None
    assert rf.debt_payback(rows).status == "unknown"
    assert rf.debt_payback(three(100, [1, 1])).status == "unknown"            # 2 exercices seulement


# ------------------------------------------------------------------ CapEx

def capex_rows(prior, current, start=2015, current_year=None):
    """CA = 4 : intensites exactes en binaire (0.5, 0.75...), bornes testables."""
    rows = [row(start + i, revenue=4, capex=c) for i, c in enumerate(prior)]
    rows.append(row(current_year or start + len(prior), revenue=4, capex=current))
    return rows


def test_capex_surge_boundary_is_strict():
    assert rf.capex_surge(capex_rows([2] * 5, 3)).value == 1.5
    assert rf.capex_surge(capex_rows([2] * 5, 3)).status == "clear"           # 1.5x : pas > 1.5
    f = rf.capex_surge(capex_rows([2] * 5, 3.04))
    assert (f.status, f.value) == ("raised", pytest.approx(1.52))


def test_capex_surge_excludes_the_current_year_from_its_median():
    # precedentes : mediane 1.5 ; avec l'annee courante (6) elle passerait a 2
    assert rf.capex_surge(capex_rows([1, 1, 1, 2, 2, 2], 6)).value == pytest.approx(4.0)


def test_capex_surge_needs_five_prior_years_within_ten():
    assert rf.capex_surge(capex_rows([1] * 4, 4)).status == "unknown"
    assert rf.capex_surge(capex_rows([1] * 5, 4, start=2013, current_year=2024)).status == "unknown"  # 2013 = y-11
    assert rf.capex_surge(capex_rows([1] * 5, 4, start=2014, current_year=2024)).status == "raised"   # 2014 = y-10


def test_capex_surge_median_not_mean():
    f = rf.capex_surge(capex_rows([10, 10, 10, 50, 50], 16))
    assert (f.status, f.value) == ("raised", pytest.approx(1.6))


# ------------------------------------------------------------------ R&D, EBIT, current ratio, Graham

@pytest.mark.parametrize("rd,status", [((5, 5, 5), "raised"), ((4.99, 5, 5), "clear"), ((4, 5, 5.9), "clear"), ((0, 0, 15.1), "raised"), ((0, 0, 14.9), "clear")])
def test_rd_intensive_three_year_mean(rd, status):
    rows = [row(2020, revenue=100, rd_expense=90)] + [row(2021 + i, revenue=100, rd_expense=x)
                                                      for i, x in enumerate(rd)]
    assert rf.rd_intensive(rows).status == status


def test_rd_intensive_needs_three_years():
    rows = [row(2023, revenue=100, rd_expense=9), row(2024, revenue=100, rd_expense=9)]
    assert rf.rd_intensive(rows).status == "unknown"


def test_rd_intensive_unknown_when_a_year_is_missing():
    rows = [row(2022, revenue=100, rd_expense=9), row(2023, revenue=100), row(2024, revenue=100, rd_expense=9)]
    assert rf.rd_intensive(rows).status == "unknown"


def test_ebit_discontinuity_raises_on_unknown_years_too():
    assert rf.ebit_discontinuity([row(2023, ebit=1), row(2024, ebit=2)]).status == "clear"
    assert rf.ebit_discontinuity([row(2023, ebit=1), row(2024, ebit=0)]).status == "raised"
    assert rf.ebit_discontinuity([row(2023, ebit=1), row(2024)]).status == "raised"


def test_ebit_discontinuity_unknown_when_no_year_is_known():       # REGISTER 0.1.20, S28.3 (Nike)
    flag = rf.ebit_discontinuity([row(2023), row(2024)])
    assert flag.status == "unknown" and flag.value is None and "2 unknown" in flag.detail
    assert rf.ebit_discontinuity([row(2023, ebit=-1), row(2024)]).status == "raised"       # une annee connue : regle gelee


@pytest.mark.parametrize("ca,cl,status", [(200, 100, "clear"), (199, 100, "raised"), (1, 0, "unknown"),
                                          (None, 1, "unknown")])
def test_low_current_ratio(ca, cl, status):
    assert rf.low_current_ratio([row(2024, current_assets=ca, current_liabilities=cl)]).status == status


@pytest.mark.parametrize("lt,status", [(100, "clear"), (101, "raised"), (None, "unknown")])
def test_debt_exceeds_ncav(lt, status):
    rows = [row(2024, debt_noncurrent=lt, current_assets=300, current_liabilities=200)]
    assert rf.debt_exceeds_ncav(rows).status == status


def test_debt_exceeds_ncav_uses_noncurrent_debt_not_total():
    rows = [row(2024, debt=1000, debt_noncurrent=50, current_assets=300, current_liabilities=200)]
    assert rf.debt_exceeds_ncav(rows).status == "clear"


# ------------------------------------------------------------------ 8-K

FILINGS = [
    {"form": "8-K", "filing_date": "2020-03-01", "items": "2.02,9.01"},
    {"form": "8-K", "filing_date": "2021-05-01", "items": "4.01, 9.01"},
    {"form": "8-K/A", "filing_date": "2022-05-01", "items": "4.02"},
    {"form": "10-K", "filing_date": "2022-06-01", "items": "4.01"},           # pas un 8-K
    {"form": "8-K", "filing_date": "2019-01-01", "items": "4.02"},            # hors fenetre
    {"form": "8-K", "filing_date": "2023-01-01", "items": "14.01"},           # pas 4.01
]
W = (date(2020, 1, 1), date(2024, 2, 1))


def test_8k_items_in_window():
    a, n = rf.regulatory_8k(FILINGS, *W, history_complete=True)
    assert (a.status, a.value, n.status, n.value) == ("raised", 1.0, "raised", 1.0)
    assert "2021-05-01" in a.detail and "2022-05-01" in n.detail


def test_8k_absence_is_clear_only_with_complete_history():
    clean = [FILINGS[0]]
    assert {f.status for f in rf.regulatory_8k(clean, *W, history_complete=True)} == {"clear"}
    assert {f.status for f in rf.regulatory_8k(clean, *W, history_complete=False)} == {"unknown"}
    assert {f.status for f in rf.regulatory_8k(None, *W, history_complete=True)} == {"unknown"}


def test_8k_window_bounds_are_inclusive():
    f = [{"form": "8-K", "filing_date": "2020-01-01", "items": "4.01"},
         {"form": "8-K", "filing_date": "2024-02-01", "items": "4.02"}]
    a, n = rf.regulatory_8k(f, *W, history_complete=True)
    assert (a.status, n.status) == ("raised", "raised")


# ------------------------------------------------------------------ rapport

def test_report_unknown_is_never_clear():
    rep = rf.red_flags([row(2024)])
    assert "ebit_discontinuity" not in rep.raised                      # S28.3 : aucune annee connue -> unknown
    assert {"ebit_discontinuity", "net_dilution", "debt_payback", "capex_surge", "rd_intensive", "low_current_ratio",
            "debt_exceeds_ncav", "auditor_change", "non_reliance", "operating_lease_commitments"} == set(rep.unknown)


def test_report_needs_rows():
    with pytest.raises(ValueError):
        rf.red_flags([])


def test_googl_report_is_computed_without_error():
    """Valeurs Alphabet rapportees telles quelles (pas d'attente choisie sur le resultat)."""
    cf = px.load_company_facts(json.loads(gzip.decompress(FIXTURE.read_bytes())))
    rep = rf.red_flags(f10.build_financials(cf))
    assert rep.fiscal_year_end == date(2025, 12, 31)
    assert len(rep.flags) == 10
    assert rep["auditor_change"].status == "unknown"                         # 8-K non fournis
    assert all(f.status != "unknown" for f in rep.flags if f.name not in ("auditor_change", "non_reliance"))


def test_8k_window_extends_to_the_analysis_date():
    rows = [row(2024)]
    late = [{"form": "8-K", "filing_date": "2025-09-01", "items": "4.02"}]
    assert rf.red_flags(rows, filings=late, filings_history_complete=True)["non_reliance"].status == "clear"
    rep = rf.red_flags(rows, filings=late, filings_history_complete=True, filings_until=date(2025, 9, 1))
    assert rep["non_reliance"].status == "raised"


def test_capex_surge_prior_window_counts_fiscal_years():
    from datetime import date as _d

    from value_machine.quant import financials_10y as _f10
    from value_machine.quant import red_flags as _rf
    ends = [_d(2015, 1, 3)] + [_d(2015 + k, 12, 31) for k in range(10)]
    rows = [_f10.FinancialYear(e, {"capex": 10.0, "revenue": 100.0}) for e in ends]
    rows[-1] = _f10.FinancialYear(ends[-1], {"capex": 30.0, "revenue": 100.0})
    f = _rf.capex_surge(rows)
    assert "10 prior years" in f.detail and f.status == "raised"



def test_capex_surge_reads_prior_years_from_history():
    """Correctif #1 : une fenetre courte devient evaluable grace a l'historique de mediane."""
    full = capex_rows([1] * 6, 4)
    assert rf.capex_surge(full[-2:]).status == "unknown"
    f = rf.capex_surge(full[-2:], history=full[:-2])
    assert f.status == "raised" and f.value == pytest.approx(4.0)


# ------------------------------------------------------------------ baux (ASC 842)

def lease_row(end, value):
    base = dict.fromkeys(KEYS)
    base["operating_lease_liabilities"] = value
    return f10.FinancialYear(end, base)


PRE_ASC842 = "pre_asc842_possible"


def test_lease_detail_label():
    d = rf.lease_commitments([lease_row(date(2019, 12, 31), 5.0)]).detail
    assert d == ("operating lease liabilities on the balance sheet; excludes leases not yet commenced "
                 "and purchase commitments (excluded from debt)")
    assert "REGISTER" not in d


@pytest.mark.parametrize("end,value,suffix", [
    (date(2018, 6, 30), 0.0, True),
    (date(2019, 12, 31), 0.0, False),
    (date(2018, 6, 30), 5.0, False),
    (date(2019, 12, 14), 0.0, True),     # ouvert le 2018-12-15 : borne incluse
    (date(2019, 12, 15), 0.0, False),    # ouvert le 2018-12-16 : norme applicable
])
def test_lease_pre_asc842_reason(end, value, suffix):
    f = rf.lease_commitments([lease_row(end, value)])
    assert (PRE_ASC842 in f.detail) is suffix
    assert (f.name, f.status, f.value) == ("operating_lease_commitments", "info", value)
    if suffix:
        assert f.detail.endswith("; pre_asc842_possible: the standard may not have applied to this fiscal year")


def test_lease_unknown_has_no_suffix():
    f = rf.lease_commitments([lease_row(date(2018, 6, 30), None)])
    assert f.status == "unknown" and PRE_ASC842 not in f.detail
