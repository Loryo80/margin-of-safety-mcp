"""REGISTER S33.1 et S33.2 (0.1.25) : composantes de l'EPV et des owner earnings. Aucune valeur existante ne change."""
from __future__ import annotations

from datetime import date

import pytest

from value_machine.mcp import tools_numbers as tn
from value_machine.quant import buffett_metrics as bm
from value_machine.quant import financials_10y as f10
from value_machine.quant import valuation as v

RF = 0.0493
# META 2016-2025 lues par vm_financials le 2026-12-12 : (CA M$, ebit M$, taux d'impot normalise)
META = [(27638, 12427, 0.18382), (40653, 20203, 0.22628), (55838, 24913, 0.12811), (70697, 23986, 0.25500),
        (85965, 32671, 0.12158), (117929, 46753, 0.16737), (116609, 28944, 0.19498), (134902, 46751, 0.17563),
        (164501, 69380, 0.11750), (200966, 83276, 0.29644)]


def row(year, *, doubtful=False, method=None, **vals):
    base = {k: None for k in ("revenue", "ebit", "tax_rate_normalized", "excess_cash", "debt", "ocf", "capex", "sbc")}
    base.update(vals)
    r = f10.FinancialYear(date(year, 12, 31), base, revenue_method=method)
    r.revenue_doubtful = doubtful
    return r


def rows_of(data, start=2016):
    return [row(start + i, revenue=rv, ebit=eb, tax_rate_normalized=t, excess_cash=81592, debt=59928)
            for i, (rv, eb, t) in enumerate(data)]


@pytest.mark.parametrize("rows", [
    rows_of(META),
    rows_of(META[:4]),                                                                  # too_few_margin_years
    rows_of(META[:9]) + [row(2025, revenue=10, ebit=1, tax_rate_normalized=0.2, method="proven_total"),
                         row(2026, revenue=10, ebit=1, tax_rate_normalized=0.2, doubtful=True)],  # CA melange
])
def test_nopat_parts_matches_nopat_normalized(rows):
    p, n = v.nopat_parts(rows), v.nopat_normalized(rows)
    assert (p.value, p.reason) == (n.value, n.reason)


def test_epv_detail_recomposes_operations():
    rows = rows_of(META)
    d = tn.epv_detail_payload(rows, RF, None)
    assert d["nopat"] / d["discount_rate"] == v.epv(rows, RF).operations
    assert d["margin_years"] == 10
    assert d["revenue"] == 200966 and d["revenue_fiscal_year_end"] == "2025-12-31" and d["reason"] is None


def test_epv_detail_meta_values():
    d = tn.epv_detail_payload(rows_of(META), RF, None)
    assert d["margin_median"] == pytest.approx(0.4054, abs=1e-4)
    assert d["tax_rate_median"] == pytest.approx(0.1797, abs=1e-4)
    assert d["nopat"] / 0.0993 == pytest.approx(673026, abs=5)


def _nulls(d, reason):
    assert d.pop("reason") == reason
    assert set(d.values()) == {None}


def test_epv_detail_null_reason():
    _nulls(tn.epv_detail_payload(rows_of(META[:4]), RF, None), "too_few_margin_years")
    _nulls(tn.epv_detail_payload(rows_of(META), RF, "financial_sector_out_of_model"), "financial_sector_out_of_model")
    _nulls(tn.epv_detail_payload(rows_of(META), None, None), "missing_dgs10")


# ------------------------------------------------------------------ S33.2 : owner earnings

def oe_rows(*years):
    """(annee, CA, capex, ocf, sbc) ; les trois premiers exercices fixent la mediane capex/CA a 0,10."""
    base = [(2021, 100, 10, 30, 2), (2022, 100, 10, 30, 2), (2023, 100, 10, 30, 2)]
    return [row(y, revenue=rv, capex=cx, ocf=ocf, sbc=sbc) for y, rv, cx, ocf, sbc in [*base, *years]]


@pytest.mark.parametrize("last", [
    (2024, 200, 50, 80, 5),            # capex au-dessus de la mediane
    (2024, 200, 5, 80, 5),             # sous la mediane : min = capex
    (2024, 200, None, 80, 5),          # capex inconnu
])
def test_maint_parts_matches_maint_capex(last):
    rows = oe_rows(last)
    p, m = bm.maint_capex_parts(rows, rows[-1]), bm.maint_capex_year(rows, rows[-1])
    assert (p.value, p.reason) == (m.value, m.reason)


def test_maint_parts_mixed_revenue():
    rows = oe_rows((2024, 200, 50, 80, 5))
    rows[0].revenue_method, rows[1].revenue_doubtful = "proven_total", True
    p = bm.maint_capex_parts(rows, rows[-1])
    assert (p.value, p.reason) == (None, "mixed_revenue_definitions")


def test_oe_detail_identity():
    rows, history = oe_rows((2024, 200, 50, 80, 5))[2:], oe_rows()[:2]
    d, oe0 = v.owner_earnings_detail(rows, history), v.owner_earnings_base(rows, history)
    assert d.median_years == 4 and d.capex_to_revenue_median == pytest.approx(0.1)
    assert d.maintenance_capex == pytest.approx(20) and d.growth_capex_excluded == pytest.approx(30)
    assert d.fcf_after_sbc == 25
    assert oe0.value - d.fcf_after_sbc == pytest.approx(d.growth_capex_excluded, rel=1e-6)
    assert d.ocf - d.maintenance_capex - d.sbc == oe0.value


def test_oe_detail_capex_below_median():
    d = v.owner_earnings_detail(oe_rows((2024, 200, 5, 80, 5)))
    assert d.growth_capex_excluded == 0.0 and d.maintenance_capex == d.capex == 5


def _oe_nulls(payload, reason):
    assert payload.pop("reason") == reason
    assert set(payload.values()) == {None}


def test_oe_detail_null():
    _oe_nulls(tn.oe0_detail_payload(v.owner_earnings_detail(oe_rows((2024, 200, 50, 80, None))), None), "missing_input")
    good = v.owner_earnings_detail(oe_rows((2024, 200, 50, 80, 5)))
    _oe_nulls(tn.oe0_detail_payload(good, "financial_sector_out_of_model"), "financial_sector_out_of_model")
    out = tn.oe0_detail_payload(good, None)
    assert out["reason"] is None and out["fiscal_year_end"] == "2024-12-31" and out["growth_capex_excluded"] == pytest.approx(30)
