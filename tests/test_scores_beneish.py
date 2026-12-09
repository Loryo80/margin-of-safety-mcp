"""M-score de Beneish : 8 indices et score descriptifs, aucun classement (REGISTER 0.1.9)."""
from datetime import date

import pytest

from value_machine.quant import financials_10y as f10
from value_machine.quant import scores as s


def _fy(year, gp_m="tagged", dep_m="depreciation", sga_m="tagged", rec_m="accounts_receivable", **kw):
    return f10.FinancialYear(date(year, 12, 31), kw, gross_profit_method=gp_m,
                             depreciation_method=dep_m, sga_method=sga_m, receivables_method=rec_m)


# t-1 (2023) et t (2024), valeurs rondes ; chaque indice distinct des autres
P = dict(revenue=100.0, receivables=10.0, gross_profit=40.0, current_assets=50.0, ppe_net=30.0,
         total_assets=100.0, depreciation=10.0, sga=20.0, current_liabilities=20.0, debt=20.0,
         net_income=5.0, ocf=8.0)
T = dict(revenue=120.0, receivables=15.0, gross_profit=42.0, current_assets=50.0, ppe_net=40.0,
         total_assets=125.0, depreciation=12.0, sga=27.0, current_liabilities=25.0, debt=40.0,
         net_income=10.0, ocf=4.0)

NULL7 = ("dsri", "gmi", "aqi", "sgi", "depi", "sgai", "lvgi")


def _b(t=None, p=None, tm=None, pm=None, prev=True):
    a = _fy(2024, **(tm or {}), **{**T, **(t or {})})
    b = _fy(2023, **(pm or {}), **{**P, **(p or {})}) if prev else None
    return s.beneish(a, b)


def test_constantes():
    assert s.BENEISH_INDICES == ("dsri", "gmi", "aqi", "sgi", "depi", "sgai", "lvgi", "tata")
    assert s.BENEISH_INTERCEPT == -4.84
    assert s.BENEISH_COEFFICIENTS == {"dsri": 0.920, "gmi": 0.528, "aqi": 0.404, "sgi": 0.892,
                                      "depi": 0.115, "sgai": -0.172, "lvgi": -0.327,
                                      "tata": 4.679}
    assert s.BENEISH_REFERENCE == -1.78


def test_beneish_complete():
    m = s.beneish(_fy(2024, **T), _fy(2023, **P))
    assert list(m.indices) == list(s.BENEISH_INDICES)
    ix = m.indices
    assert all(i.reason is None for i in ix.values())
    # creances 10 -> 15, CA 100 -> 120
    assert ix["dsri"].value == pytest.approx((15 / 120) / (10 / 100))
    assert (ix["dsri"].current, ix["dsri"].prior) == (pytest.approx(0.125), pytest.approx(0.1))
    assert ix["gmi"].value == pytest.approx((40 / 100) / (42 / 120))
    # actifs mous : 1 - (CA courant + immobilisations) / actif
    assert ix["aqi"].value == pytest.approx((1 - 90 / 125) / (1 - 80 / 100))
    assert (ix["aqi"].current, ix["aqi"].prior) == (pytest.approx(0.28), pytest.approx(0.2))
    assert ix["sgi"].value == pytest.approx(120 / 100)
    assert (ix["sgi"].current, ix["sgi"].prior) == (120.0, 100.0)
    assert ix["depi"].value == pytest.approx((10 / 40) / (12 / 52))
    assert ix["sgai"].value == pytest.approx((27 / 120) / (20 / 100))
    assert (ix["sgai"].current, ix["sgai"].prior) == (pytest.approx(0.225), pytest.approx(0.2))
    assert ix["lvgi"].value == pytest.approx(((25 + 40) / 125) / ((20 + 20) / 100))
    assert (ix["lvgi"].current, ix["lvgi"].prior) == (pytest.approx(0.52), pytest.approx(0.4))
    assert ix["tata"].value == pytest.approx((10 - 4) / 125)
    assert (ix["tata"].current, ix["tata"].prior) == (None, None)
    expected = (-4.84 + 0.920 * ((15 / 120) / (10 / 100)) + 0.528 * ((40 / 100) / (42 / 120))
                + 0.404 * ((1 - 90 / 125) / (1 - 80 / 100)) + 0.892 * (120 / 100)
                + 0.115 * ((10 / 40) / (12 / 52)) - 0.172 * ((27 / 120) / (20 / 100))
                - 0.327 * (((25 + 40) / 125) / ((20 + 20) / 100)) + 4.679 * ((10 - 4) / 125))
    assert m.score == pytest.approx(expected, abs=1e-12)
    assert m.reason is None and m.components_known == 8


def test_gmi_and_depi_put_prior_on_top():
    ix = _b().indices
    # t-1 au numerateur ; `current` reste le ratio de t
    assert ix["gmi"].value == pytest.approx(ix["gmi"].prior / ix["gmi"].current)
    assert (ix["gmi"].current, ix["gmi"].prior) == (pytest.approx(0.35), pytest.approx(0.4))
    assert ix["depi"].value == pytest.approx(ix["depi"].prior / ix["depi"].current)
    assert (ix["depi"].current, ix["depi"].prior) == (pytest.approx(12 / 52), pytest.approx(0.25))


def test_tata_uses_current_year_only():
    m = _b(prev=False)
    assert m.indices["tata"].value == pytest.approx(6 / 125)
    assert m.indices["tata"].reason is None
    for k in NULL7:
        assert m.indices[k].value is None and m.indices[k].reason == s.MISSING_PRIOR_YEAR
    assert m.score is None and m.reason == s.INCOMPLETE and m.components_known == 1


@pytest.mark.parametrize("attr,index", [("gp_m", "gmi"), ("dep_m", "depi"), ("sga_m", "sgai"),
                                        ("rec_m", "dsri")])
def test_mixed_methods(attr, index):
    other = {"gp_m": "revenue_minus_cost", "dep_m": "depreciation_and_amortization",
             "sga_m": "selling_plus_ga", "rec_m": "receivables_total"}[attr]
    m = _b(tm={attr: other})
    assert m.indices[index].value is None and m.indices[index].reason == s.MIXED_METHODS
    assert m.indices[index].current is not None and m.indices[index].prior is not None
    for k in s.BENEISH_INDICES:
        if k != index:
            assert m.indices[k].value is not None, k
    assert m.score is None and m.reason == s.INCOMPLETE and m.components_known == 7


def test_missing_input_passe_avant_mixed_methods():
    m = _b(t=dict(gross_profit=None), tm={"gp_m": None})
    assert m.indices["gmi"].reason == s.MISSING_INPUT


@pytest.mark.parametrize("t,p,nulls", [
    ({}, dict(receivables=0.0), ("dsri",)),
    ({}, dict(receivables=-5.0), ("dsri",)),
    (dict(revenue=0.0), {}, ("dsri", "gmi", "sgai")),
    (dict(gross_profit=0.0), {}, ("gmi",)),
    (dict(gross_profit=-6.0), {}, ("gmi",)),
    (dict(depreciation=0.0, ppe_net=0.0), {}, ("depi",)),
    (dict(depreciation=-50.0), {}, ("depi",)),
    ({}, dict(current_liabilities=0.0, debt=0.0), ("lvgi",)),
    ({}, dict(current_liabilities=-30.0), ("lvgi",)),
    (dict(total_assets=0.0), {}, ("aqi", "lvgi", "tata")),
    (dict(total_assets=-1.0), {}, ("aqi", "lvgi", "tata")),
    ({}, dict(current_assets=70.0, ppe_net=30.0), ("aqi",)),
    ({}, dict(revenue=0.0), ("dsri", "gmi", "sgi", "sgai")),
])
def test_non_positive_denominators(t, p, nulls):
    m = _b(t=t, p=p)
    for k in nulls:
        assert m.indices[k].value is None, k
        assert m.indices[k].reason == s.NON_POSITIVE_DENOMINATOR, k
    assert m.score is None and m.reason == s.INCOMPLETE


def test_negative_prior_gross_margin_kept():
    m = _b(p=dict(gross_profit=-20.0))
    gmi = m.indices["gmi"]
    assert gmi.reason is None and gmi.value == pytest.approx((-20 / 100) / (42 / 120))
    assert gmi.value < 0 and m.score is not None


def test_unknown_debt_nulls_lvgi():
    m = _b(t=dict(debt=None))
    assert m.indices["lvgi"].value is None and m.indices["lvgi"].reason == s.MISSING_INPUT
    assert m.score is None and m.reason == s.INCOMPLETE and m.components_known == 7


def test_yearly_scores_carries_beneish():
    out = s.yearly_scores([_fy(2024, **T)], [_fy(2023, **P)])
    assert out[0].beneish == s.beneish(_fy(2024, **T), _fy(2023, **P))
    assert out[0].beneish.components_known == 8
    gap = s.yearly_scores([_fy(2024, **T)], [_fy(2022, **P)])
    assert gap[0].beneish.indices["dsri"].reason == s.MISSING_PRIOR_YEAR
    assert gap[0].beneish.components_known == 1


def test_sgi_zero_when_current_revenue_is_zero():
    # CA(t) = 0 est le numerateur de SGI : indice 0, sans raison ; le score reste null
    m = _b(t=dict(revenue=0.0))
    sgi = m.indices["sgi"]
    assert sgi.value == 0 and sgi.reason is None
    assert (sgi.current, sgi.prior) == (0.0, 100.0)
    assert m.score is None and m.reason == s.INCOMPLETE
