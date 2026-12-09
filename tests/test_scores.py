"""Scores Piotroski F, Altman Z'' et Z : chiffres descriptifs, aucun classement."""
from datetime import date

import pytest

from value_machine.quant import capital as c
from value_machine.quant import financials_10y as f10
from value_machine.quant import scores as s


def _fy(year, gross_profit_method="tagged", **kw):
    return f10.FinancialYear(date(year, 12, 31), kw, gross_profit_method=gross_profit_method)


# Base a 9 points : t-2 (2022), t-1 (2023), t (2024). Actif de t (200) different de
# l'actif d'ouverture (100) pour distinguer ROA = NI(t) / A(t-1).
T2 = dict(total_assets=100.0)
T1 = dict(total_assets=100.0, net_income=5.0, ocf=8.0, debt=40.0, current_assets=150.0,
          current_liabilities=100.0, diluted_shares_latest_basis=100.0, gross_profit=40.0,
          revenue=100.0)
T0 = dict(total_assets=200.0, net_income=10.0, ocf=20.0, debt=30.0, current_assets=200.0,
          current_liabilities=100.0, diluted_shares_latest_basis=90.0, gross_profit=60.0,
          revenue=120.0)


def _p(t0=None, t1=None, t2=None, m0="tagged", m1="tagged", prev=True, prev2=True):
    a = _fy(2024, m0, **{**T0, **(t0 or {})})
    b = _fy(2023, m1, **{**T1, **(t1 or {})}) if prev else None
    cc = _fy(2022, **{**T2, **(t2 or {})}) if prev2 else None
    return s.piotroski(a, b, cc)


def test_raisons_partagees_avec_capital():
    assert s.MISSING_INPUT == c.MISSING_INPUT
    assert s.NON_POSITIVE_DENOMINATOR == c.NON_POSITIVE_DENOMINATOR
    assert s.NON_POSITIVE_MARKET_CAP == c.NON_POSITIVE_MARKET_CAP
    assert s.CRITERIA == ("roa_positive", "cfo_positive", "roa_up", "accrual", "leverage_down",
                          "current_ratio_up", "no_dilution", "gross_margin_up",
                          "asset_turnover_up")


def test_reperes_et_coefficients():
    assert (s.PIOTROSKI_REFERENCE_LOW_MAX, s.PIOTROSKI_REFERENCE_HIGH_MIN) == (1, 8)
    assert s.Z2_REFERENCE == (1.1, 2.6) and s.Z_REFERENCE == (1.81, 2.99)
    assert s.Z2_COEFFICIENTS == (6.56, 3.26, 6.72, 1.05)
    assert s.Z_COEFFICIENTS == (1.2, 1.4, 3.3, 0.6, 1.0)


def test_cas_complet_neuf_points():
    p = _p()
    assert p.score == 9 and p.reason is None and p.components_known == 9
    assert list(p.criteria) == list(s.CRITERIA)
    assert all(cr.point == 1 and cr.reason is None for cr in p.criteria.values())


def test_valeurs_comparees():
    cr = _p().criteria
    # actif d'OUVERTURE : NI(t) / A(t-1) = 10 / 100, pas 10 / 200
    assert (cr["roa_positive"].value, cr["roa_positive"].prior_value) == (pytest.approx(0.1), None)
    assert cr["cfo_positive"].value == pytest.approx(0.2)
    assert (cr["roa_up"].value, cr["roa_up"].prior_value) == (pytest.approx(0.1), pytest.approx(0.05))
    assert (cr["accrual"].value, cr["accrual"].prior_value) == (pytest.approx(0.2), pytest.approx(0.1))
    # levier(t) = 30 / ((200 + 100) / 2) ; levier(t-1) = 40 / ((100 + 100) / 2)
    assert cr["leverage_down"].value == pytest.approx(0.2)
    assert cr["leverage_down"].prior_value == pytest.approx(0.4)
    assert (cr["current_ratio_up"].value, cr["current_ratio_up"].prior_value) == (2.0, 1.5)
    assert (cr["no_dilution"].value, cr["no_dilution"].prior_value) == (90.0, 100.0)
    assert cr["gross_margin_up"].value == pytest.approx(0.5)
    assert cr["gross_margin_up"].prior_value == pytest.approx(0.4)
    assert cr["asset_turnover_up"].value == pytest.approx(1.2)
    assert cr["asset_turnover_up"].prior_value == pytest.approx(1.0)


def test_cas_complet_zero_point():
    p = _p(t0=dict(net_income=-5.0, ocf=-10.0, debt=80.0, current_assets=100.0,
                   diluted_shares_latest_basis=110.0, gross_profit=27.0, revenue=90.0))
    assert p.score == 0 and p.reason is None and p.components_known == 9
    assert all(cr.point == 0 and cr.reason is None for cr in p.criteria.values())


@pytest.mark.parametrize("name, t0", [
    ("roa_up", dict(net_income=5.0)),                              # 0.05 == 0.05
    ("current_ratio_up", dict(current_assets=150.0)),              # 1.5 == 1.5
    ("gross_margin_up", dict(gross_profit=48.0)),                  # 0.4 == 0.4
    ("asset_turnover_up", dict(revenue=100.0, gross_profit=50.0)),  # 1.0 == 1.0
    ("leverage_down", dict(total_assets=100.0, debt=40.0)),        # 0.4 == 0.4
    ("accrual", dict(ocf=10.0)),                                   # 0.1 == 0.1
])
def test_egalite_stricte_vaut_zero(name, t0):
    cr = _p(t0=t0).criteria[name]
    assert cr.point == 0 and cr.reason is None
    assert cr.value == pytest.approx(cr.prior_value)


def test_no_dilution_egalite_vaut_un():
    cr = _p(t0=dict(diluted_shares_latest_basis=100.0)).criteria["no_dilution"]
    assert cr.point == 1


@pytest.mark.parametrize("name, t0", [("roa_positive", dict(net_income=0.0)),
                                      ("cfo_positive", dict(ocf=0.0))])
def test_zero_n_est_pas_positif(name, t0):
    cr = _p(t0=t0).criteria[name]
    assert cr.point == 0 and cr.value == 0


def test_dette_nulle_deux_ans_vaut_un():
    cr = _p(t0=dict(debt=0.0), t1=dict(debt=0.0)).criteria["leverage_down"]
    assert cr.point == 1 and cr.value == 0 and cr.prior_value == 0


def test_dette_nulle_sans_t_moins_2_vaut_un():
    cr = _p(t0=dict(debt=0.0), t1=dict(debt=0.0), prev2=False).criteria["leverage_down"]
    assert cr.point == 1 and cr.reason is None
    assert cr.value == 0 and cr.prior_value is None


@pytest.mark.parametrize("t2", [dict(total_assets=0.0), dict(total_assets=-5.0),
                                dict(total_assets=None)])
def test_dette_nulle_actif_t_moins_2_invalide_vaut_un(t2):
    cr = _p(t0=dict(debt=0.0), t1=dict(debt=0.0), t2=t2).criteria["leverage_down"]
    assert cr.point == 1 and cr.reason is None
    assert cr.value == 0 and cr.prior_value is None


def test_dette_nulle_t_mais_inconnue_t_moins_1():
    cr = _p(t0=dict(debt=0.0), t1=dict(debt=None)).criteria["leverage_down"]
    assert cr.point is None and cr.reason == s.MISSING_INPUT


def test_dette_nulle_un_an_seulement_suit_la_regle_stricte():
    assert _p(t0=dict(debt=0.0)).criteria["leverage_down"].point == 1    # 0 < 0.4
    assert _p(t1=dict(debt=0.0)).criteria["leverage_down"].point == 0    # 0.2 > 0


@pytest.mark.parametrize("t0, t1", [(dict(debt=None), None), (None, dict(debt=None))])
def test_dette_inconnue_une_annee(t0, t1):
    cr = _p(t0=t0, t1=t1).criteria["leverage_down"]
    assert cr.point is None and cr.reason == s.MISSING_INPUT


def test_sans_exercice_precedent():
    p = _p(prev=False, prev2=False)
    assert p.score is None and p.reason == s.INCOMPLETE and p.components_known == 0
    for name in s.CRITERIA:
        cr = p.criteria[name]
        assert cr.point is None and cr.reason == s.MISSING_PRIOR_YEAR, name


def test_sans_t_moins_2():
    p = _p(prev2=False)
    assert p.components_known == 6 and p.score is None and p.reason == s.INCOMPLETE
    for name in ("roa_up", "leverage_down", "asset_turnover_up"):
        cr = p.criteria[name]
        assert cr.point is None and cr.reason == s.MISSING_PRIOR_YEAR, name
    for name in ("roa_positive", "cfo_positive", "accrual", "current_ratio_up",
                 "no_dilution", "gross_margin_up"):
        assert p.criteria[name].point == 1, name


def test_methodes_de_marge_brute_differentes():
    p = _p(m0="revenue_minus_cost", m1="tagged")
    cr = p.criteria["gross_margin_up"]
    assert cr.point is None and cr.reason == s.MIXED_METHODS
    assert p.score is None and p.reason == s.INCOMPLETE and p.components_known == 8


def test_meme_methode_repli_compare():
    p = _p(m0="revenue_minus_cost", m1="revenue_minus_cost")
    assert p.criteria["gross_margin_up"].point == 1 and p.score == 9


def test_huit_criteres_connus_score_null():
    p = _p(t0=dict(diluted_shares_latest_basis=None))
    assert p.criteria["no_dilution"].reason == s.MISSING_INPUT
    assert p.score is None and p.reason == s.INCOMPLETE and p.components_known == 8


def test_actif_d_ouverture_non_positif():
    p = _p(t1=dict(total_assets=0.0))
    for name in ("roa_positive", "cfo_positive", "roa_up", "accrual", "leverage_down",
                 "asset_turnover_up"):
        assert p.criteria[name].reason == s.NON_POSITIVE_DENOMINATOR, name
    assert p.criteria["current_ratio_up"].point == 1


def test_passif_courant_non_positif():
    cr = _p(t0=dict(current_liabilities=-1.0)).criteria["current_ratio_up"]
    assert cr.point is None and cr.reason == s.NON_POSITIVE_DENOMINATOR


def test_ca_non_positif():
    cr = _p(t1=dict(revenue=0.0)).criteria["gross_margin_up"]
    assert cr.point is None and cr.reason == s.NON_POSITIVE_DENOMINATOR


# ---------- yearly_scores ----------

def _row(year, **kw):
    return _fy(year, **{**T1, **kw})


def test_yearly_trou_d_un_exercice():
    rows = [_row(y) for y in (2019, 2020, 2021, 2023, 2024)]
    out = s.yearly_scores(rows, [])
    assert [y.fiscal_year_end.year for y in out] == [2019, 2020, 2021, 2023, 2024]
    by = {y.fiscal_year_end.year: y.piotroski for y in out}
    assert all(cr.reason == s.MISSING_PRIOR_YEAR for cr in by[2023].criteria.values())
    assert by[2024].criteria["roa_up"].reason == s.MISSING_PRIOR_YEAR    # t-2 = 2021, non consecutif
    assert by[2024].criteria["current_ratio_up"].point is not None
    assert by[2021].components_known == 9


def test_yearly_historique_sert_de_t1_t2():
    hist = [_fy(2022, **T2), _fy(2023, **T1)]
    out = s.yearly_scores([_fy(2024, **T0)], hist)
    assert len(out) == 1 and out[0].piotroski.score == 9
    assert out[0].altman_z2.reason == s.MISSING_INPUT     # retained_earnings absent ici


def test_yearly_ordre_indifferent():
    rows = [_fy(2022, **T2), _fy(2023, **T1), _fy(2024, **T0)]
    a = s.yearly_scores(rows, [])
    b = s.yearly_scores(list(reversed(rows)), [])
    assert a == b and a[-1].piotroski.score == 9


# ---------- Altman ----------

Z_BASE = dict(total_assets=100.0, current_assets=70.0, current_liabilities=50.0,
              retained_earnings=30.0, ebit=10.0, equity=50.0, total_liabilities=50.0,
              revenue=150.0)


def _z(**kw):
    return _fy(2024, **{**Z_BASE, **kw})


def test_altman_z2_valeurs_rondes():
    z = s.altman_z2(_z())
    assert z.score == pytest.approx(6.56 * 0.2 + 3.26 * 0.3 + 6.72 * 0.1 + 1.05 * 1.0)
    assert z.reason is None
    assert (z.x1, z.x2, z.x3, z.x4) == pytest.approx((0.2, 0.3, 0.1, 1.0))


def test_altman_z2_fonds_propres_negatifs():
    z = s.altman_z2(_z(equity=-10.0))
    assert z.x4 == pytest.approx(-0.2) and z.reason is None
    assert z.score == pytest.approx(6.56 * 0.2 + 3.26 * 0.3 + 6.72 * 0.1 + 1.05 * -0.2)


def test_altman_z2_entree_manquante_rend_les_autres_ratios():
    z = s.altman_z2(_z(retained_earnings=None))
    assert z.score is None and z.reason == s.MISSING_INPUT
    assert z.x2 is None and (z.x1, z.x3, z.x4) == pytest.approx((0.2, 0.1, 1.0))


@pytest.mark.parametrize("kw", [dict(total_assets=0.0), dict(total_assets=-5.0),
                                dict(total_liabilities=0.0)])
def test_altman_z2_denominateur_non_positif(kw):
    z = s.altman_z2(_z(**kw))
    assert z.score is None and z.reason == s.NON_POSITIVE_DENOMINATOR


def test_altman_z_au_prix():
    z = s.altman_z(_z(), 100.0, None)
    assert z.score == pytest.approx(1.2 * 0.2 + 1.4 * 0.3 + 3.3 * 0.1 + 0.6 * 2.0 + 1.0 * 1.5)
    assert z.reason is None and z.basis == c.BASIS == "last_fiscal_year"
    assert z.fiscal_year_end == date(2024, 12, 31)
    assert (z.x1, z.x2, z.x3, z.x4, z.x5) == pytest.approx((0.2, 0.3, 0.1, 2.0, 1.5))


def test_altman_z_capitalisation_inconnue():
    z = s.altman_z(_z(), None, "price_unavailable")
    assert z.score is None and z.reason == "price_unavailable" and z.x4 is None
    assert z.x5 == pytest.approx(1.5)


@pytest.mark.parametrize("cap", [0.0, -1.0])
def test_altman_z_capitalisation_non_positive(cap):
    z = s.altman_z(_z(), cap, None)
    assert z.score is None and z.reason == s.NON_POSITIVE_MARKET_CAP


def test_altman_z_entree_manquante():
    z = s.altman_z(_z(revenue=None), 100.0, None)
    assert z.score is None and z.reason == s.MISSING_INPUT and z.x5 is None
