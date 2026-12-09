"""Allocation du capital : ratios annuels et rendements au prix, sans seuil."""
from datetime import date

import pytest

from value_machine.quant import capital as c
from value_machine.quant import financials_10y as f10


def _r(**kw):
    return f10.FinancialYear(date(2024, 12, 31), kw)


def test_payout_ratio():
    r = c.payout_ratio(_r(dividends_paid=30, net_income=100))
    assert r.value == pytest.approx(0.3) and r.reason is None


def test_payout_zero_dividende_est_une_valeur():
    assert c.payout_ratio(_r(dividends_paid=0, net_income=100)).value == 0


@pytest.mark.parametrize("kw", [dict(dividends_paid=None, net_income=100),
                                dict(dividends_paid=30, net_income=None), dict()])
def test_payout_entree_manquante(kw):
    r = c.payout_ratio(_r(**kw))
    assert r.value is None and r.reason == c.MISSING_INPUT


@pytest.mark.parametrize("ni", [0, -5])
def test_payout_denominateur_non_positif(ni):
    r = c.payout_ratio(_r(dividends_paid=30, net_income=ni))
    assert r.value is None and r.reason == c.NON_POSITIVE_DENOMINATOR


def test_shareholder_return_to_fcf():
    r = c.shareholder_return_to_fcf(_r(dividends_paid=30, buybacks=50, ocf=200, capex=100))
    assert r.value == pytest.approx(0.8)


def test_dividende_inconnu_n_est_pas_zero():
    r = c.shareholder_return_to_fcf(_r(dividends_paid=None, buybacks=50, ocf=200, capex=100))
    assert r.value is None and r.reason == c.MISSING_INPUT


@pytest.mark.parametrize("field", ["buybacks", "ocf", "capex"])
def test_autres_entrees_manquantes(field):
    kw = dict(dividends_paid=30, buybacks=50, ocf=200, capex=100)
    kw[field] = None
    assert c.shareholder_return_to_fcf(_r(**kw)).reason == c.MISSING_INPUT


@pytest.mark.parametrize("capex", [200, 250])
def test_fcf_non_positif(capex):
    r = c.shareholder_return_to_fcf(_r(dividends_paid=30, buybacks=50, ocf=200, capex=capex))
    assert r.value is None and r.reason == c.NON_POSITIVE_DENOMINATOR


def test_buybacks_to_fcf():
    r = c.buybacks_to_fcf(_r(dividends_paid=None, buybacks=50, ocf=200, capex=100))
    assert r.value == pytest.approx(0.5) and r.reason is None


def test_buybacks_to_fcf_zero_est_une_valeur():
    assert c.buybacks_to_fcf(_r(buybacks=0, ocf=200, capex=100)).value == 0


@pytest.mark.parametrize("field", ["buybacks", "ocf", "capex"])
def test_buybacks_to_fcf_entree_manquante(field):
    kw = dict(buybacks=50, ocf=200, capex=100)
    kw[field] = None
    r = c.buybacks_to_fcf(_r(**kw))
    assert r.value is None and r.reason == c.MISSING_INPUT


@pytest.mark.parametrize("capex", [200, 250])
def test_buybacks_to_fcf_fcf_non_positif(capex):
    r = c.buybacks_to_fcf(_r(buybacks=50, ocf=200, capex=capex))
    assert r.value is None and r.reason == c.NON_POSITIVE_DENOMINATOR


def test_capital_return():
    x = c.capital_return(_r(dividends_paid=30, buybacks=50), 1000.0, None)
    assert x.basis == "last_fiscal_year" == c.BASIS
    assert x.fiscal_year_end == date(2024, 12, 31)
    assert x.dividend_yield.value == pytest.approx(0.03)
    assert x.buyback_yield.value == pytest.approx(0.05)
    assert x.shareholder_yield.value == pytest.approx(0.08)


def test_shareholder_yield_manquant_si_un_manque():
    x = c.capital_return(_r(dividends_paid=None, buybacks=50), 1000.0, None)
    assert x.dividend_yield.reason == c.MISSING_INPUT
    assert x.buyback_yield.value == pytest.approx(0.05)
    assert x.shareholder_yield.value is None
    assert x.shareholder_yield.reason == c.MISSING_INPUT


def test_capitalisation_inconnue():
    x = c.capital_return(_r(dividends_paid=30, buybacks=50), None, "no_price")
    for q in (x.dividend_yield, x.buyback_yield, x.shareholder_yield):
        assert q.value is None and q.reason == "no_price"


@pytest.mark.parametrize("cap", [0.0, -5.0])
def test_capitalisation_non_positive(cap):
    x = c.capital_return(_r(dividends_paid=30, buybacks=50), cap, None)
    for q in (x.dividend_yield, x.buyback_yield, x.shareholder_yield):
        assert q.value is None and q.reason == "non_positive_market_cap" == c.NON_POSITIVE_MARKET_CAP


def test_capitalisation_inconnue_prime_sur_montant_inconnu():
    x = c.capital_return(_r(dividends_paid=None, buybacks=50), None, "no_price")
    assert x.dividend_yield.reason == "no_price"
    assert x.buyback_yield.reason == "no_price"
    assert x.shareholder_yield.reason == "no_price"
