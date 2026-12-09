"""financials_10y : dividendes verses et rachats d'actions par exercice (REGISTER 0.1.7, points 1-2)."""
from __future__ import annotations

from datetime import date

import pytest
from test_financials_10y import _cf

from value_machine.quant import financials_10y as f10
from value_machine.quant import parser_xbrl as px

E1, E2 = "2024-12-31", "2025-12-31"
REV = {"Revenues": [(90, E1, "2025-02-10", "2024-01-01", "k24"), (100, E2, "2026-02-10", "2025-01-01", "k25")]}
BASE = {**REV,
        "OperatingIncomeLoss": [(20, E1, "2025-02-10", "2024-01-01", "k24"), (25, E2, "2026-02-10", "2025-01-01", "k25")],
        "NetCashProvidedByUsedInOperatingActivities": [(30, E1, "2025-02-10", "2024-01-01", "k24"),
                                                       (35, E2, "2026-02-10", "2025-01-01", "k25")],
        "PaymentsForRepurchaseOfCommonStock": [(7, E1, "2025-02-10", "2024-01-01", "k24"),
                                               (8, E2, "2026-02-10", "2025-01-01", "k25")]}


def _flow(tag, *vals):
    """Une valeur annuelle par exercice (E1, E2), chacune dans son 10-K d'origine."""
    return {tag: [(v, e, f, s, a) for v, (e, f, s, a) in zip(
        vals, ((E1, "2025-02-10", "2024-01-01", "k24"), (E2, "2026-02-10", "2025-01-01", "k25")))]}


def test_capital_fields_and_concepts():
    assert f10.CAPITAL_FIELDS == ("dividends_paid", "buybacks")
    assert f10.CONCEPTS["dividends_paid"] == (["PaymentsOfDividendsCommonStock", "PaymentsOfDividends"], "USD", "flow")
    assert f10.CONCEPTS["buybacks"] == (["PaymentsForRepurchaseOfCommonStock", "PaymentsForRepurchaseOfEquity"],
                                        "USD", "flow")


def test_dividends_and_buybacks_read_like_other_flows():
    cf = _cf({**REV, **_flow("PaymentsOfDividendsCommonStock", 3, 4), **_flow("PaymentsForRepurchaseOfEquity", 7, 8)})
    rows = f10.build_financials(cf, years=2)
    assert [(r["dividends_paid"], r["buybacks"]) for r in rows] == [(3, 7), (4, 8)]
    for r in rows:
        assert r.sources["dividends_paid"].tag == "PaymentsOfDividendsCommonStock"
        assert r.sources["buybacks"].tag == "PaymentsForRepurchaseOfEquity"
        assert f10.capital_reason(r, "dividends_paid") is None
        assert f10.capital_reason(r, "buybacks") is None
        assert r.conflicts == ()
    assert rows[1].sources["dividends_paid"].filed == date(2026, 2, 10)


def test_second_tag_of_the_chain_is_read():
    cf = _cf({**REV, **_flow("PaymentsOfDividends", 3, 4)})
    rows = f10.build_financials(cf, years=2)
    assert [r["dividends_paid"] for r in rows] == [3, 4]
    assert rows[0].sources["dividends_paid"].tag == "PaymentsOfDividends"


def test_absent_is_null_not_reported():
    rows = f10.build_financials(_cf(REV), years=2)
    for r in rows:
        assert r["dividends_paid"] is None and r["buybacks"] is None
        assert "dividends_paid" not in r.sources and "buybacks" not in r.sources
        assert f10.capital_reason(r, "dividends_paid") == "not_reported"
        assert f10.capital_reason(r, "buybacks") == "not_reported"
        assert "dividends_paid" not in r.zero_from_instance and "buybacks" not in r.zero_from_instance
        assert r.zero_from_instance == ()


def test_as_of_hides_later_filing():
    # dividende FY2024 tague seulement dans le 10-K FY2025 (depose 2026-02-10)
    cf = _cf({**REV, "PaymentsOfDividends": [(3, E1, "2026-02-10", "2024-01-01", "k25"),
                                             (4, E2, "2026-02-10", "2025-01-01", "k25")]})
    [r] = f10.build_financials(cf, years=1, as_of=date(2025, 6, 30))
    assert r.fiscal_year_end == date(2024, 12, 31)
    assert r["dividends_paid"] is None and f10.capital_reason(r, "dividends_paid") == "not_reported"
    later = f10.build_financials(cf, years=2)
    assert later[0]["dividends_paid"] == 3


@pytest.mark.parametrize("name,tag", [("dividends_paid", "PaymentsOfDividends"),
                                      ("dividends_paid", "PaymentsOfDividendsCommonStock"),
                                      ("buybacks", "PaymentsForRepurchaseOfEquity")])
def test_tag_conflict_on_new_field_is_isolated(name, tag):
    clean = f10.build_financials(_cf(BASE if name == "dividends_paid" else REV), years=2)
    # exercice FY2024 sain, FY2025 : deux valeurs pour la meme periode dans le meme depot
    conflict = {tag: [(3, E1, "2025-02-10", "2024-01-01", "k24"),
                      (4, E2, "2026-02-10", "2025-01-01", "k25"), (5, E2, "2026-02-10", "2025-01-01", "k25")]}
    base = BASE if name == "dividends_paid" else REV
    rows = f10.build_financials(_cf({**base, **conflict}), years=2)
    assert len(rows) == 2
    for r, c in zip(rows, clean):
        assert r[name] is None and name not in r.sources
        assert name in r.conflicts
        assert f10.capital_reason(r, name) == "tag_conflict"
        assert r.fiscal_year_end == c.fiscal_year_end
        assert {k: v for k, v in r.values.items() if k != name} == {k: v for k, v in c.values.items() if k != name}
        assert {k: v for k, v in r.sources.items() if k != name} == {k: v for k, v in c.sources.items() if k != name}
        assert r.known_at == c.known_at
    other = "buybacks" if name == "dividends_paid" else "dividends_paid"
    assert f10.capital_reason(rows[0], other) == ("not_reported" if name == "buybacks" else None)


def test_preferred_and_capital_conflicts_are_both_recorded_preferred_first():
    cf = _cf({**REV,
              "PreferredStockValue": [(1, E2, "2026-02-10", None, "k25"), (2, E2, "2026-02-10", None, "k25")],
              "PaymentsForRepurchaseOfCommonStock": [(4, E2, "2026-02-10", "2025-01-01", "k25"),
                                                     (5, E2, "2026-02-10", "2025-01-01", "k25")]})
    rows = f10.build_financials(cf, years=2)
    assert [r.conflicts for r in rows] == [("preferred_stock", "buybacks")] * 2


def test_conflict_is_not_swallowed_without_amendment5():
    cf = _cf({**REV, "PaymentsOfDividends": [(4, E2, "2026-02-10", "2025-01-01", "k25"),
                                             (5, E2, "2026-02-10", "2025-01-01", "k25")]})
    with pytest.raises(px.XbrlError, match="^conflict"):
        f10.build_financials(cf, years=1, amendment5=False)


def test_non_conflict_xbrl_error_on_capital_chain_is_not_swallowed(monkeypatch):
    real = px.resolve_chain

    def fake(cf_, tags, **k):
        if "PaymentsOfDividends" in tags:
            raise px.XbrlError("unknown policy 'x'")
        return real(cf_, tags, **k)
    monkeypatch.setattr(px, "resolve_chain", fake)
    with pytest.raises(px.XbrlError, match="unknown policy"):
        f10.build_financials(_cf(REV), years=1)


def test_negative_tagged_amount_kept_as_is():
    cf = _cf({**REV, **_flow("PaymentsOfDividends", -3, -4), **_flow("PaymentsForRepurchaseOfCommonStock", -7, 0)})
    rows = f10.build_financials(cf, years=2)
    assert [(r["dividends_paid"], r["buybacks"]) for r in rows] == [(-3, -7), (-4, 0)]
    assert f10.capital_reason(rows[1], "buybacks") is None          # 0 tague = valeur connue
