"""financials_10y : total actif, benefices non distribues, marge brute et cout des ventes
(REGISTER 0.1.8, point 1)."""
from __future__ import annotations

from datetime import date

import pytest
from test_financials_10y import _cf

from value_machine.quant import financials_10y as f10
from value_machine.quant import parser_xbrl as px

E1, E2 = "2024-12-31", "2025-12-31"
F1, F2 = ("2025-02-10", "2024-01-01", "k24"), ("2026-02-10", "2025-01-01", "k25")
REV = {"Revenues": [(90, E1, *F1), (100, E2, *F2)]}
BASE = {**REV,
        "OperatingIncomeLoss": [(20, E1, *F1), (25, E2, *F2)],
        "NetCashProvidedByUsedInOperatingActivities": [(30, E1, *F1), (35, E2, *F2)],
        "LiabilitiesCurrent": [(40, E1, "2025-02-10", None, "k24"), (45, E2, "2026-02-10", None, "k25")]}


def _flow(tag, *vals):
    """Une valeur annuelle par exercice (E1, E2), chacune dans son 10-K d'origine."""
    return {tag: [(v, e, *f) for v, (e, f) in zip(vals, ((E1, F1), (E2, F2)))]}


def _instant(tag, *vals):
    """Un solde de cloture par exercice (E1, E2), chacun dans son 10-K d'origine."""
    return {tag: [(v, e, f[0], None, f[2]) for v, (e, f) in zip(vals, ((E1, F1), (E2, F2)))]}


def test_score_fields_and_concepts():
    assert f10.SCORE_FIELDS == ("total_assets", "retained_earnings", "gross_profit", "cost_of_revenue")
    assert f10.CONCEPTS["total_assets"] == (["Assets"], "USD", "instant")
    assert f10.CONCEPTS["retained_earnings"] == (["RetainedEarningsAccumulatedDeficit"], "USD", "instant")
    assert f10.CONCEPTS["gross_profit"] == (["GrossProfit"], "USD", "flow")
    assert f10.CONCEPTS["cost_of_revenue"] == (["CostOfRevenue", "CostOfGoodsAndServicesSold"], "USD", "flow")
    for name in f10.SCORE_FIELDS:
        assert name in f10._ISOLATED_CONFLICT_FIELDS
    # comportement 0.1.7 inchange
    assert f10._ISOLATED_CONFLICT_FIELDS[:3] == ("preferred_stock", *f10.CAPITAL_FIELDS)
    assert f10.capital_reason is f10.field_reason


def test_new_fields_read_point_in_time():
    cf = _cf({**REV, **_instant("Assets", 500, 600), **_instant("RetainedEarningsAccumulatedDeficit", 50, 70),
              **_flow("GrossProfit", 40, 45), **_flow("CostOfRevenue", 50, 55)})
    rows = f10.build_financials(cf, years=2)
    assert [(r["total_assets"], r["retained_earnings"], r["gross_profit"], r["cost_of_revenue"]) for r in rows] == \
        [(500, 50, 40, 50), (600, 70, 45, 55)]
    for r in rows:
        assert r.sources["total_assets"].tag == "Assets"
        assert r.sources["retained_earnings"].tag == "RetainedEarningsAccumulatedDeficit"
        assert r.sources["gross_profit"].tag == "GrossProfit"
        assert r.sources["cost_of_revenue"].tag == "CostOfRevenue"
        for name in f10.SCORE_FIELDS:
            assert f10.field_reason(r, name) is None
        assert r.conflicts == ()
    assert rows[1].sources["total_assets"].filed == date(2026, 2, 10)
    # as_of : le 10-K FY2025 n'est pas encore depose, un actif FY2024 tague plus tard non plus
    late = _cf({**REV, "Assets": [(600, E2, "2026-02-10", None, "k25"), (500, E1, "2026-02-10", None, "k25")]})
    [r] = f10.build_financials(late, years=1, as_of=date(2025, 6, 30))
    assert r.fiscal_year_end == date(2024, 12, 31)
    assert r["total_assets"] is None and f10.field_reason(r, "total_assets") == "not_reported"
    assert f10.build_financials(late, years=2)[0]["total_assets"] == 500


def test_absent_fields_are_null_not_reported():
    rows = f10.build_financials(_cf(REV), years=2)
    for r in rows:
        for name in f10.SCORE_FIELDS:
            assert r[name] is None and name not in r.sources
            assert f10.field_reason(r, name) == "not_reported"
        assert r.gross_profit_method is None


def test_gross_profit_tagged():
    cf = _cf({**REV, **_flow("GrossProfit", 40, 45), **_flow("CostOfRevenue", 1, 2)})
    rows = f10.build_financials(cf, years=2)
    assert [(r["gross_profit"], r.gross_profit_method) for r in rows] == [(40, "tagged"), (45, "tagged")]
    assert all(r.sources["gross_profit"].tag == "GrossProfit" for r in rows)


def test_gross_profit_fallback_same_filing():
    cf = _cf({**REV, **_flow("CostOfRevenue", 54, 60)})
    rows = f10.build_financials(cf, years=2)
    assert [(r["gross_profit"], r.gross_profit_method) for r in rows] == \
        [(36, "revenue_minus_cost"), (40, "revenue_minus_cost")]
    for r in rows:
        src = r.sources["gross_profit"]
        assert src.tag == "CostOfRevenue" and src.accession == r.sources["revenue"].accession
        assert f10.field_reason(r, "gross_profit") is None


def test_gross_profit_fallback_refuses_other_filing():
    # CA FY2025 dans k25 ; cout FY2025 tague seulement dans un depot posterieur (k26)
    cf = _cf({**REV, "CostOfRevenue": [(54, E1, *F1), (60, E2, "2027-02-10", "2025-01-01", "k26")]})
    rows = f10.build_financials(cf, years=2)
    assert rows[1]["cost_of_revenue"] == 60                    # le champ lui-meme reste lu
    assert rows[1]["gross_profit"] is None and rows[1].gross_profit_method is None
    assert "gross_profit" not in rows[1].sources
    assert f10.field_reason(rows[1], "gross_profit") == "not_reported"
    assert (rows[0]["gross_profit"], rows[0].gross_profit_method) == (36, "revenue_minus_cost")


def test_cost_chain_second_tag():
    cf = _cf({**REV, **_flow("CostOfGoodsAndServicesSold", 54, 60)})
    rows = f10.build_financials(cf, years=2)
    assert [r["cost_of_revenue"] for r in rows] == [54, 60]
    assert [(r["gross_profit"], r.gross_profit_method) for r in rows] == \
        [(36, "revenue_minus_cost"), (40, "revenue_minus_cost")]
    assert all(r.sources["gross_profit"].tag == "CostOfGoodsAndServicesSold" for r in rows)


def test_fallback_never_overrides_tagged_gross_profit():
    # FY2024 tague, FY2025 non : methode par exercice
    cf = _cf({**REV, "GrossProfit": [(41, E1, *F1)], **_flow("CostOfRevenue", 54, 60)})
    rows = f10.build_financials(cf, years=2)
    assert [(r["gross_profit"], r.gross_profit_method) for r in rows] == \
        [(41, "tagged"), (40, "revenue_minus_cost")]


_CONFLICTS = {
    "total_assets": ("Assets", "instant"),
    "retained_earnings": ("RetainedEarningsAccumulatedDeficit", "instant"),
    "gross_profit": ("GrossProfit", "flow"),
    "cost_of_revenue": ("CostOfRevenue", "flow"),
}


@pytest.mark.parametrize("name", list(_CONFLICTS))
def test_conflict_on_new_field_is_isolated(name):
    tag, kind = _CONFLICTS[name]
    start = (lambda s: s) if kind == "flow" else (lambda s: None)
    clean = f10.build_financials(_cf(BASE), years=2)
    # FY2024 sain, FY2025 : un tag, deux valeurs pour la meme periode dans le meme depot
    conflict = {tag: [(3, E1, "2025-02-10", start("2024-01-01"), "k24"),
                      (4, E2, "2026-02-10", start("2025-01-01"), "k25"),
                      (5, E2, "2026-02-10", start("2025-01-01"), "k25")]}
    rows = f10.build_financials(_cf({**BASE, **conflict}), years=2)
    assert len(rows) == 2
    for r, c in zip(rows, clean):
        assert r[name] is None and name not in r.sources
        assert name in r.conflicts
        assert f10.field_reason(r, name) == "tag_conflict"
        assert r.fiscal_year_end == c.fiscal_year_end
        assert r.values == c.values
        assert r.sources == c.sources
        assert r.gross_profit_method is None
        assert r.known_at == c.known_at
    with pytest.raises(px.XbrlError, match="^conflict"):
        f10.build_financials(_cf({**BASE, **conflict}), years=1, amendment5=False)


def test_cost_conflict_leaves_tagged_gross_profit():
    cf = _cf({**REV, "GrossProfit": [(41, E1, *F1)],
              "CostOfRevenue": [(54, E1, *F1), (60, E2, *F2), (61, E2, *F2)]})
    rows = f10.build_financials(cf, years=2)
    assert [(r["gross_profit"], r.gross_profit_method) for r in rows] == [(41, "tagged"), (None, None)]
    assert all("cost_of_revenue" in r.conflicts for r in rows)
    assert f10.field_reason(rows[1], "gross_profit") == "not_reported"


def test_negative_retained_earnings_kept():
    cf = _cf({**REV, **_instant("RetainedEarningsAccumulatedDeficit", -120, -80)})
    rows = f10.build_financials(cf, years=2)
    assert [r["retained_earnings"] for r in rows] == [-120, -80]
    assert all(f10.field_reason(r, "retained_earnings") is None for r in rows)
