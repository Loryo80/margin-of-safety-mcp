"""Tendances par moities : mesures descriptives, aucun seuil."""
from datetime import date
from types import SimpleNamespace

import pytest

from value_machine.quant import financials_10y as f10
from value_machine.quant import trends as t


def _tr(values):
    """trend() sur des exercices consecutifs (fins au 31 decembre, une par annee)."""
    return t.trend(values, [date(2010 + i, 12, 31) for i in range(len(values))])


def test_dix_valeurs_croissantes():
    r = _tr(list(range(1, 11)))
    assert (r.first_half_median, r.last_half_median, r.change) == (3, 8, 5)
    assert (r.declines, r.pairs_compared, r.n_known, r.n_years) == (0, 9, 10, 10)
    assert r.reason is None


def test_n_impair_exclut_la_valeur_du_milieu():
    r = _tr([10, 1, 99, 2, 20])
    assert r.first_half_median == 5.5
    assert r.last_half_median == 11


def test_trou_coupe_les_paires():
    r = _tr([5, None, 4, 3, 6])
    assert r.n_known == 4
    assert r.n_years == 5
    assert r.pairs_compared == 2
    assert r.declines == 1


def test_egalite_n_est_pas_une_baisse():
    assert _tr([2, 2, 1, 1]).declines == 1


@pytest.mark.parametrize("vals", [[1, 2, 3], [1, None, 2, None, 3]])
def test_moins_de_quatre_valeurs_connues(vals):
    r = _tr(vals)
    assert r.n_known == 3
    assert r.reason == t.INSUFFICIENT_YEARS
    assert r.first_half_median is None and r.last_half_median is None
    assert r.change is None and r.declines is None and r.pairs_compared is None


def test_min_known_est_quatre():
    assert t.MIN_KNOWN == 4


def _row(y, revenue, ebit=None):
    return f10.FinancialYear(date(y, 12, 31), {"revenue": revenue, "ebit": ebit})


def test_cagr_dix_exercices():
    c = t.revenue_cagr([_row(2014, 100), _row(2024, 200)])
    assert c.value == pytest.approx(2 ** 0.1 - 1)
    assert c.reason is None
    assert (c.period_from, c.period_to) == (date(2014, 12, 31), date(2024, 12, 31))


def test_cagr_ignore_les_bords_inconnus():
    rows = [_row(2013, None), _row(2014, 100), _row(2019, 150), _row(2024, 200), _row(2025, None)]
    c = t.revenue_cagr(rows)
    assert c.value == pytest.approx(2 ** 0.1 - 1)
    assert (c.period_from, c.period_to) == (date(2014, 12, 31), date(2024, 12, 31))


def test_cagr_une_seule_valeur():
    c = t.revenue_cagr([_row(2023, None), _row(2024, 100)])
    assert c.value is None and c.reason == t.INSUFFICIENT_YEARS


def test_cagr_base_non_positive():
    assert t.revenue_cagr([_row(2014, 0), _row(2024, 200)]).reason == t.NON_POSITIVE_BASE
    assert t.revenue_cagr([_row(2014, -5), _row(2024, 200)]).reason == t.NON_POSITIVE_BASE
    c = t.revenue_cagr([_row(2014, 100), _row(2024, -1)])
    assert c.reason == t.NON_POSITIVE_BASE and c.value is None


def test_cagr_dernier_nul_est_permis():
    assert t.revenue_cagr([_row(2014, 100), _row(2024, 0)]).value == -1.0


def test_operating_margin():
    assert t.operating_margin(_row(2024, 200, 50)) == 0.25
    assert t.operating_margin(_row(2024, None, 50)) is None
    assert t.operating_margin(_row(2024, 200, None)) is None
    assert t.operating_margin(_row(2024, 0, 50)) is None
    assert t.operating_margin(_row(2024, -10, 50)) is None


def test_trends_lit_les_roic_et_ignore_l_ordre():
    years = range(2015, 2025)
    rows = [_row(y, 100 + i, 10 + i) for i, y in enumerate(years)]
    by_year = {
        date(y, 12, 31): SimpleNamespace(
            roic_total=SimpleNamespace(value=0.1 * (i + 1)),
            roic_ex_cash=SimpleNamespace(value=None if i < 7 else 0.5),
        )
        for i, y in enumerate(years)
    }
    buffett = SimpleNamespace(by_year=by_year)
    a = t.trends(rows, buffett)
    b = t.trends(list(reversed(rows)), buffett)
    assert a == b
    assert a.revenue.n_known == 10 and a.revenue.change == 5
    assert a.operating_margin.n_known == 10
    assert a.roic_total.first_half_median == pytest.approx(0.3)
    assert a.roic_total.last_half_median == pytest.approx(0.8)
    assert a.roic_ex_cash.n_known == 3
    assert a.roic_ex_cash.reason == t.INSUFFICIENT_YEARS
    assert a.revenue_cagr.period_to == date(2024, 12, 31)


# ------------------------------------------------------------------ paires consecutives (0.1.7 point 4, conformite 0.1.13)

def _ends(*years):
    return [date(y, 12, 31) for y in years]


def test_pairs_skip_a_gap_between_fiscal_years():
    ends = _ends(2010, 2011, 2012, 2018, 2019)
    r = t.trend([10, 9, 8, 1, 2], ends)                    # la baisse 8 -> 1 enjambe 2012 -> 2018
    assert (r.declines, r.pairs_compared) == (2, 3)
    assert (r.n_years, r.n_known, r.change) == (5, 5, _tr([10, 9, 8, 1, 2]).change)
    assert _tr([10, 9, 8, 1, 2]).pairs_compared == 4        # annees consecutives : aucune coupure


def test_52_53_week_years_and_full_windows_are_unchanged():
    ends = [date(2021, 1, 3), date(2022, 1, 9), date(2023, 1, 1), date(2023, 12, 31)]   # 371, 357, 364 jours
    vals = [5, 4, 3, 6]
    assert t.trend(vals, ends) == _tr(vals)
    full = _ends(*range(2015, 2025))
    assert t.trend(list(range(10, 0, -1)), full) == _tr(list(range(10, 0, -1)))


def _rows_and_buffett(years):
    rows = [f10.FinancialYear(date(y, 12, 31), {"revenue": 100.0 - 10 * i, "ebit": 10.0 - 2 * i})
            for i, y in enumerate(years)]
    by_year = {r.fiscal_year_end: SimpleNamespace(roic_total=SimpleNamespace(value=r["ebit"]),
                                                  roic_ex_cash=SimpleNamespace(value=r["ebit"] + 1))
               for r in rows}
    return rows, SimpleNamespace(by_year=by_year)


def test_all_four_trends_skip_pairs_across_a_gap():
    rows, buffett = _rows_and_buffett([2010, 2011, 2012, 2018, 2019])         # tout baisse
    tr = t.trends(rows, buffett)
    for name in ("revenue", "operating_margin", "roic_total", "roic_ex_cash"):
        m = getattr(tr, name)
        assert (m.n_years, m.n_known, m.pairs_compared, m.declines) == (5, 5, 3, 3), name
    rows, buffett = _rows_and_buffett(list(range(2015, 2020)))                # sans trou : 4 paires
    assert all(getattr(t.trends(rows, buffett), n).pairs_compared == 4
               for n in ("revenue", "operating_margin", "roic_total", "roic_ex_cash"))


def test_pair_across_a_change_of_year_end_is_still_compared():
    ends = [date(2015, 12, 31), date(2016, 12, 31), date(2018, 3, 31), date(2019, 3, 31)]   # 455 jours : un exercice
    r = t.trend([4, 3, 2, 1], ends)
    assert (r.declines, r.pairs_compared) == (3, 3)
