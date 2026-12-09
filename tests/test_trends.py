"""Tendances par moities : mesures descriptives, aucun seuil."""
from datetime import date
from types import SimpleNamespace

import pytest

from value_machine.quant import financials_10y as f10
from value_machine.quant import trends as t


def test_dix_valeurs_croissantes():
    r = t.trend(list(range(1, 11)))
    assert (r.first_half_median, r.last_half_median, r.change) == (3, 8, 5)
    assert (r.declines, r.pairs_compared, r.n_known, r.n_years) == (0, 9, 10, 10)
    assert r.reason is None


def test_n_impair_exclut_la_valeur_du_milieu():
    r = t.trend([10, 1, 99, 2, 20])
    assert r.first_half_median == 5.5
    assert r.last_half_median == 11


def test_trou_coupe_les_paires():
    r = t.trend([5, None, 4, 3, 6])
    assert r.n_known == 4
    assert r.n_years == 5
    assert r.pairs_compared == 2
    assert r.declines == 1


def test_egalite_n_est_pas_une_baisse():
    assert t.trend([2, 2, 1, 1]).declines == 1


@pytest.mark.parametrize("vals", [[1, 2, 3], [1, None, 2, None, 3]])
def test_moins_de_quatre_valeurs_connues(vals):
    r = t.trend(vals)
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
