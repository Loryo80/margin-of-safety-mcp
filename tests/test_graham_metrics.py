"""graham_metrics : mesures brutes de sante, sans prix ni seuil."""
from __future__ import annotations

import gzip
import json
from datetime import date
from pathlib import Path

import pytest

from value_machine.quant import financials_10y as f10
from value_machine.quant import graham_metrics as gm
from value_machine.quant import parser_xbrl as px

FIXTURE = Path(__file__).parent / "fixtures" / "googl_companyfacts.json.gz"
KEYS = ("revenue", "ebit", "rd_expense", "excess_cash", "debt", "current_assets",
        "current_liabilities", "total_liabilities", "diluted_shares_latest_basis")


def row(year, eps_split_factor=None, **v):
    base = dict.fromkeys(KEYS)
    base.update(v)
    return f10.FinancialYear(date(year, 12, 31), base, eps_split_factor=eps_split_factor)


def test_net_cash_is_provisional_and_none_when_debt_unknown():
    r = gm.net_cash(row(2024, excess_cash=100, debt=30))
    assert (r.value, r.provisional) == (70, not f10.DEBT_DEFINITION_FROZEN)
    assert gm.net_cash(row(2024, excess_cash=100)).value is None


def test_current_ratio():
    assert gm.current_ratio(row(2024, current_assets=300, current_liabilities=150)).value == 2
    assert gm.current_ratio(row(2024, current_assets=300, current_liabilities=0)).reason == "non_positive_denominator"
    assert gm.current_ratio(row(2024, current_assets=300)).reason == "missing_input"


def test_ncav_and_per_share():
    r = row(2024, current_assets=300, total_liabilities=500, preferred_stock=0, diluted_shares_latest_basis=10)
    assert gm.ncav(r).value == -200
    assert gm.ncav_per_share(r).value == -20
    assert gm.ncav_per_share(row(2024, current_assets=1, total_liabilities=0, preferred_stock=0,
                                 diluted_shares_latest_basis=0)).reason == "non_positive_denominator"


def test_ncav_deducts_preferred():
    r = row(2024, current_assets=600, total_liabilities=400, preferred_stock=50)
    assert gm.ncav(r).value == 150
    assert gm.ncav(row(2024, current_assets=600, total_liabilities=400, preferred_stock=0)).value == 200
    none = gm.ncav(row(2024, current_assets=600, total_liabilities=400))
    assert none.value is None and none.reason == "missing_input"


def test_rd_to_revenue():
    assert gm.rd_to_revenue(row(2024, rd_expense=15, revenue=100)).value == pytest.approx(0.15)
    assert gm.rd_to_revenue(row(2024, rd_expense=15, revenue=0)).reason == "non_positive_denominator"


def test_continuity_counts_missing_years_separately():
    rows = [row(2021, ebit=10), row(2022, ebit=None), row(2023, ebit=5)]
    c = gm.ebit_continuity(rows)
    assert (c.positive, c.negative_or_zero, c.missing, c.all_known_positive) == (2, 0, 1, False)


def test_continuity_zero_ebit_is_not_positive():
    c = gm.ebit_continuity([row(2021, ebit=10), row(2022, ebit=0)])
    assert (c.negative_or_zero, c.all_known_positive) == (1, False)


def test_continuity_all_positive():
    assert gm.ebit_continuity([row(2021, ebit=10), row(2022, ebit=1)]).all_known_positive is True
    assert gm.ebit_continuity([]).all_known_positive is False


# ------------------------------------------------------------------ au prix (REGISTER amendement G)

def _three(eps=(2, 4, 3), factors=(2, 1, 1), **last):
    base = dict(eps_diluted=eps[2], equity=1000, current_assets=600, current_liabilities=200,
                total_liabilities=400, preferred_stock=0, excess_cash=300, debt=100)
    return [row(2023, factors[0], eps_diluted=eps[0]), row(2024, factors[1], eps_diluted=eps[1]),
            row(2025, factors[2], **{**base, **last})]


def test_pe_uses_mean_diluted_eps_latest_split_basis():
    # BPA 2, 4, 3 ; facteurs 2, 1, 1 (derniere ligne 1) -> ajustes 1, 4, 3 ; moyenne 8/3 ; 40 / (8/3) = 15
    assert gm.pe_graham(_three(), 40.0).value == pytest.approx(15.0)
    # derniere ligne a 2 : facteurs 4, 2, 2 -> ratio 2, 1, 1 -> memes BPA ajustes 1, 4, 3 (regle du ratio)
    assert gm.pe_graham(_three(factors=(4, 2, 2)), 40.0).value == pytest.approx(15.0)
    # seuls les 3 DERNIERS exercices comptent
    rows = [row(2022, 1, eps_diluted=-10_000)] + _three()
    assert gm.pe_graham(rows, 40.0).value == pytest.approx(15.0)
    assert gm.pe_graham(list(reversed(_three())), 40.0).value == pytest.approx(15.0)


def test_pe_missing_and_non_positive():
    assert gm.pe_graham(_three()[1:], 40.0).reason == "missing_input"          # 2 exercices seulement
    rows = _three()
    rows[0].values["eps_diluted"] = None
    assert gm.pe_graham(rows, 40.0).reason == "missing_input"
    rows = _three()
    rows[1].eps_split_factor = None
    assert gm.pe_graham(rows, 40.0).reason == "missing_input"
    rows = _three()
    rows[2].eps_split_factor = None
    assert gm.pe_graham(rows, 40.0).reason == "missing_input"
    assert gm.pe_graham(_three(eps=(2, 4, -6), factors=(1, 1, 1)), 40.0).reason == "non_positive_earnings"
    assert gm.pe_graham(_three(), None).reason == "missing_price"


def test_pb_and_product():
    a = gm.at_price(_three(), 1500, 40.0)
    assert a.pb.value == pytest.approx(1.5)
    assert a.pe_x_pb.value == pytest.approx(22.5)
    assert gm.at_price(_three(equity=0), 1500, 40.0).pb.reason == "non_positive_book"
    b = gm.at_price(_three(equity=-5), 1500, 40.0)
    assert b.pb.reason == "non_positive_book" and b.pe_x_pb.value is None
    assert gm.at_price(_three(equity=None), 1500, 40.0).pb.reason == "missing_input"


def test_ncav_and_net_cash_to_cap():
    a = gm.at_price(_three(), 100, 40.0)
    assert a.ncav.value == 200 and a.ncav_to_cap.value == pytest.approx(2.0)
    assert a.net_cash.value == 200 and a.net_cash_to_cap.value == pytest.approx(2.0)
    assert a.current_ratio.value == pytest.approx(3.0)
    assert a.fiscal_year_end == date(2025, 12, 31)
    neg = gm.at_price(_three(total_liabilities=900), 100, 40.0)
    assert neg.ncav_to_cap.value == pytest.approx(-3.0)                       # negatif affiche, pas masque
    none = gm.at_price(_three(), None, 40.0)
    assert none.ncav.value == 200 and none.ncav_to_cap.reason == "missing_market_cap"
    assert none.net_cash_to_cap.reason == "missing_market_cap"
    zero = gm.at_price(_three(), 0, 40.0)                                           # pas de division par zero
    assert zero.ncav_to_cap.reason == zero.net_cash_to_cap.reason == "missing_market_cap"
    assert gm.at_price(_three(total_liabilities=None), 100, 40.0).ncav_to_cap.reason == "missing_input"


def test_at_price_uses_last_fiscal_year_whatever_the_order():
    rows = _three()
    a = gm.at_price(list(reversed(rows)), 100, 40.0)
    assert a.fiscal_year_end == date(2025, 12, 31) and a.ncav.value == 200


def test_references_are_published_constants_only():
    assert (gm.NCAV_TO_CAP_REFERENCE, gm.PE_X_PB_REFERENCE, gm.PE_YEARS) == (1.5, 22.5, 3)


# ------------------------------------------------------------------ vm flags (REGISTER G8)

def test_graham_table_one_line_per_year_with_reasons():
    from value_machine import cli
    rows = [row(2022, ebit=0)] + _three()
    rows[1].values.update(current_assets=50, current_liabilities=0, ebit=None)
    rows[2].values.update(ebit=-1)
    rows[3].values.update(ebit=10, rd_expense=15, revenue=100, diluted_shares_latest_basis=10)
    out = cli.graham_table(rows)
    assert all(line.isascii() for line in out)
    body = [ln for ln in out if ln.startswith("FY")]
    assert [ln[:6] for ln in body] == ["FY2022", "FY2023", "FY2024", "FY2025"]  # ordre chronologique
    assert "non_positive_denominator" in body[1]                              # current ratio, CL = 0
    assert body[3].split()[1:] == ["200", "3", "200", "20", "0.15"]          # cash net, CR, NCAV, /action, R&D/CA
    assert "Continuite EBIT : 1 positif(s), 2 nul(s) ou negatif(s), 1 manquant(s)" in out[-1]
    assert "tous positifs : non" in out[-1]


def test_vm_flags_render_includes_graham_table():
    from types import SimpleNamespace

    from value_machine import cli
    from value_machine.quant.red_flags import RedFlagReport
    rows = _three(ebit=10)
    for r in rows:
        r.original = SimpleNamespace(filed=date(r.fiscal_year_end.year + 1, 2, 1), form="10-K")
    summ = SimpleNamespace(median=0.2, n=3, n_missing=0)
    report = SimpleNamespace(ticker="ACME", name="Acme", cik_padded="0000000001", rows=rows,
                             buffett=SimpleNamespace(roic_total=summ, roic_ex_cash=summ),
                             flags=RedFlagReport(date(2025, 12, 31), ()), filings_pages_read=())
    out = cli.render(report)
    assert out.isascii()
    assert "Mesures Graham par exercice" in out and "FY2025" in out and "Continuite EBIT" in out


def test_graham_table_order_independent_and_no_verdict():
    from value_machine import cli
    rows = _three()
    assert cli.graham_table(rows) == cli.graham_table(list(reversed(rows)))
    text = "\n".join(cli.graham_table(rows)).lower()
    for word in ("raised", "seuil", "score", "achat", "vente"):
        assert word not in text


def test_googl_report():
    cf = px.load_company_facts(json.loads(gzip.decompress(FIXTURE.read_bytes())))
    rep = gm.graham_report(f10.build_financials(cf))
    assert rep.ebit_continuity.all_known_positive is True
    y = rep.by_year[date(2025, 12, 31)]
    assert y.net_cash.value > 0 and y.current_ratio.value > 1
    assert 0.05 < y.rd_to_revenue.value < 0.25
    assert rep.provisional is (not f10.DEBT_DEFINITION_FROZEN)
    from value_machine import cli
    table = cli.graham_table(f10.build_financials(cf))
    assert sum(ln.startswith("FY") for ln in table) == len(rep.by_year) and all(ln.isascii() for ln in table)
    assert "tous positifs : oui" in table[-1]


def test_pe_needs_the_eps_factor_not_the_shares_factor():
    # A6.1 : split_factor (actions) None partout, eps_split_factor connu -> P/E calcule
    rows = _three()
    assert all(r.split_factor is None for r in rows)
    assert gm.pe_graham(rows, 40.0).value == pytest.approx(15.0)
    # l'inverse : facteur des actions connu mais pas celui du BPA -> missing_input
    rows = _three()
    for r in rows:
        r.split_factor, r.eps_split_factor = 1.0, None
    assert gm.pe_graham(rows, 40.0).reason == "missing_input"


def test_pe_zero_split_factor_among_the_three_rows_is_missing_input():
    for i in range(3):
        rows = _three()
        rows[i].eps_split_factor = 0
        assert gm.pe_graham(rows, 40.0).reason == "missing_input"
    rows = _three()
    rows[0].eps_split_factor = -1
    assert gm.pe_graham(rows, 40.0).reason == "missing_input"


def test_pe_price_zero_or_negative_and_zero_mean():
    assert gm.pe_graham(_three(), 0).reason == "missing_price"
    assert gm.pe_graham(_three(), -1.0).reason == "missing_price"
    assert gm.pe_graham(_three(eps=(1, -1, 0), factors=(1, 1, 1)), 40.0).reason == "non_positive_earnings"   # moyenne 0


def test_pe_ignores_rows_before_the_last_three_in_split_checks():
    rows = [row(2022, 0, eps_diluted=5)] + _three()
    assert gm.pe_graham(rows, 40.0).value == pytest.approx(15.0)


def test_provenance_lists_amendment5_methods():
    from types import SimpleNamespace

    from value_machine import cli
    rows = _three()
    for r in rows:
        r.original = SimpleNamespace(form="10-K")
    rows[2].net_income_method = "basic_available"
    rows[1].net_income_method = "chain"
    rows[2].liabilities_method = "total_minus_equity"
    rows[1].liabilities_method = "chain"
    rows[0].liabilities_method = "total_minus_equity_no_nci"
    rows[2].zero_from_instance = ("preferred_stock",)
    out = cli._provenance(rows)
    assert "Resultat net de repli : FY2025 basic_available" in out
    assert "Passifs reconstruits : FY2023 total_minus_equity_no_nci, FY2025 total_minus_equity" in out
    assert any("Zero sur preuve d'absence" in ln and "FY2025 preferred_stock" in ln for ln in out)
    assert not any("FY2024" in ln for ln in out)
    assert cli._provenance(rows[:1]) == ["Passifs reconstruits : FY2023 total_minus_equity_no_nci"]
