"""REGISTER S32 (0.1.24) : frictions du test de stress du 2026-12-12. Gardes testees avec leurs bornes."""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from value_machine.mcp import tools_numbers as tn
from value_machine.quant import quarterly


def _q(v, reason=None):
    return quarterly.QValue(v, reason, "sum_of_4_quarters" if v is not None else None, ())


def _block(fcf, sbc, sbc_reason=None, quarters=()):
    vals = {"fcf": _q(fcf), "sbc": _q(sbc, sbc_reason)}
    return quarterly.QuarterlyBlock(quarters, quarterly.Ttm(date(2025, 10, 1), date(2026, 9, 30), vals), None, ())


def _quarter(sbc):
    return quarterly.Quarter(date(2026, 1, 1), 1, date(2026, 1, 1), date(2026, 3, 31),
                             {"sbc": quarterly.QValue(sbc, None if sbc is not None else "not_reported", "reported_3m", ())}, None)


# S32.4 : SBC des 12 mois et flux libre apres SBC
def test_sbc_ttm_known_is_used_as_is():
    c = tn.ttm_check_payload(_block(100.0, 30.0), 150.0, 50.0)
    assert (c["sbc_ttm"], c["sbc_ttm_method"], c["fcf_after_sbc_ttm"]) == (30.0, "ttm", 70.0)


def test_sbc_ttm_mixed_tags_sums_the_four_quarters_and_says_so():
    qs = tuple(_quarter(v) for v in (5.0, 6.0, 7.0, 8.0))
    c = tn.ttm_check_payload(_block(100.0, None, quarterly.MIXED_TAGS, qs), 150.0, 50.0)
    assert (c["sbc_ttm"], c["sbc_ttm_method"], c["fcf_after_sbc_ttm"]) == (26.0, "sum_of_4_quarters_mixed_tags", 74.0)


def test_sbc_ttm_mixed_tags_with_a_missing_quarter_stays_null():
    qs = tuple(_quarter(v) for v in (5.0, None, 7.0, 8.0))
    c = tn.ttm_check_payload(_block(100.0, None, quarterly.MIXED_TAGS, qs), 150.0, 50.0)
    assert (c["sbc_ttm"], c["sbc_ttm_method"], c["fcf_after_sbc_ttm"]) == (None, None, None)


def test_sbc_ttm_other_reasons_never_sum():
    qs = tuple(_quarter(v) for v in (5.0, 6.0, 7.0, 8.0))
    assert tn.ttm_check_payload(_block(100.0, None, "incomplete_quarters", qs), 150.0, 50.0)["sbc_ttm"] is None


@pytest.mark.parametrize(("oe0", "fcf", "warns"), [
    (150.0, 100.0, False),        # 1,5x exactement : pas au-dessus
    (150.01, 100.0, True),
    (100.0, 100.0, False),
    (10.0, 0.0, True),            # flux apres SBC nul
    (10.0, -5.0, True),
    (-10.0, -5.0, False),         # oe0 non positif : rien a comparer
    (None, 100.0, False),
    (10.0, None, False),
])
def test_oe0_above_fcf_after_sbc_warning(oe0, fcf, warns):
    assert (tn.oe0_warnings(oe0, fcf) == [tn.OE0_ABOVE_FCF]) is warns


def test_oe0_vs_fcf_payload():
    assert tn.oe0_vs_fcf_payload(150.0, 100.0) == {"ratio": 1.5, "reason": None}
    assert tn.oe0_vs_fcf_payload(150.0, 0.0) == {"ratio": None, "reason": "non_positive_denominator"}
    assert tn.oe0_vs_fcf_payload(None, 100.0) == {"ratio": None, "reason": "missing_input"}
    assert tn.OE0_FCF_RATIO == 1.5


# S32.3 : cours du jour precedent
@pytest.mark.parametrize(("t", "price_day", "source", "warns"), [
    (date(2026, 12, 12), date(2026, 12, 11), "alpaca", False),   # samedi, vendredi servi
    (date(2026, 12, 12), date(2026, 12, 10), "alpaca", True),    # samedi, jeudi servi : vendredi manque
    (date(2026, 12, 14), date(2026, 12, 11), "alpaca", False),   # lundi, vendredi servi
    (date(2026, 12, 14), date(2026, 12, 10), "alpaca", True),
    (date(2026, 12, 15), date(2026, 12, 14), "alpaca", False),   # mardi, lundi servi
    (date(2026, 12, 15), date(2026, 12, 11), "alpaca", True),
    (date(2026, 12, 12), date(2026, 12, 10), "user_price", False),   # valeur de l'utilisateur : pas Alpaca
])
def test_price_lag_warning(t, price_day, source, warns):
    lag, w = tn.price_lag_payload(t, price_day, source)
    assert lag == (t - price_day).days and (w == [tn.PRICE_NOT_LATEST]) is warns


def test_price_lag_without_a_price_day():
    assert tn.price_lag_payload(date(2026, 12, 12), None, "alpaca") == (None, [])


# S32.5 : dette datee
def _rows(fy):
    return [SimpleNamespace(fiscal_year_end=date.fromisoformat(fy))]


def test_debt_age_flags_a_debt_older_than_the_latest_10q():
    out, w = tn.debt_age_payload(_rows("2026-06-30"), {"period_end": "2026-09-30"})
    assert out == {"debt_as_of": "2026-06-30", "debt_older_than_latest_10q": True,
                   "debt_older_than_latest_10q_reason": None} and w == []     # revue : pas d'avertissement


@pytest.mark.parametrize("q", [{"period_end": "2026-06-30"}, {"period_end": "2026-03-31"}, None, {"period_end": None}])
def test_debt_age_quiet_when_the_10q_is_not_newer(q):
    out, w = tn.debt_age_payload(_rows("2026-06-30"), q)
    assert out["debt_older_than_latest_10q"] is False and w == []


def test_debt_age_without_rows():
    assert tn.debt_age_payload([], {"period_end": "2026-09-30"})[1] == []


# S32.8 : charge d'interets dans la forme concise
def test_interest_expense_is_a_concise_field_with_a_reason():
    assert "interest_expense" in tn.CONCISE_FIELDS and "interest_expense" in tn.ROW_REASON_FIELDS
    assert len(tn.CONCISE_FIELDS) <= 18


# S32.10 : dette relue du dernier 10-Q
def _fact(tag, value, end, acc, form):
    from value_machine.quant import parser_xbrl as px
    return px.Fact(tag, "USD", value, None, end, date(2026, 10, 30), form, acc, 2027, "Q1")


def _cf(facts):
    from value_machine.quant import parser_xbrl as px
    return px.CompanyFacts("1", "X", {("us-gaap", t): {"USD": tuple(fl)} for t, fl in facts.items()})


def test_quarter_view_keeps_only_the_quarter_filing_and_reads_it_as_annual():
    q_end = date(2026, 9, 30)
    cf = _cf({"LongTermDebtNoncurrent": [_fact("LongTermDebtNoncurrent", 100.0, q_end, "q-acc", "10-Q"),
                                         _fact("LongTermDebtNoncurrent", 70.0, date(2026, 6, 30), "k-acc", "10-K")]})
    view = tn._quarter_view(cf, "q-acc")
    kept = view.facts[("us-gaap", "LongTermDebtNoncurrent")]["USD"]
    assert [(f.accession, f.form, f.value) for f in kept] == [("q-acc", "10-K", 100.0)]
    original = cf.facts[("us-gaap", "LongTermDebtNoncurrent")]["USD"]
    assert len(original) == 2 and original[0].form == "10-Q"             # l'original n'est pas modifie


def _patched(monkeypatch, value, assumed_zero):
    from types import SimpleNamespace as NS
    monkeypatch.setattr(tn._nz, "debt_in_filing", lambda *a, **k: NS(value=value, method="m" if value else "unavailable",
                                                                    assumed_zero=assumed_zero))
    return NS(period_end=date(2026, 9, 30), accession="q-acc", filed=date(2026, 10, 30))


@pytest.mark.parametrize(("res_value", "debt_10k", "change", "pct"), [
    (150.0, 100.0, 50.0, 0.5), (80.0, 100.0, -20.0, -0.2), (150.0, 0.0, 150.0, None), (150.0, None, None, None),
    (None, 100.0, None, None),
])
def test_debt_10q_payload_change_and_percent(monkeypatch, res_value, debt_10k, change, pct):
    out = tn.debt_10q_payload(_cf({}), _patched(monkeypatch, res_value, ()), debt_10k)
    assert (out["value"], out["change_vs_10k"], out["change_vs_10k_pct"]) == (res_value, change, pct)
    assert (out["reason"] is None) is (res_value is not None) and out["change_reason"] is None


def test_debt_10q_change_is_not_comparable_when_the_lease_is_zero_in_the_10q_only(monkeypatch):
    q = _patched(monkeypatch, 150.0, ("FinanceLeaseLiability",))
    out = tn.debt_10q_payload(_cf({}), q, 100.0)                     # revue 0.1.24 : META
    assert (out["change_vs_10k"], out["change_vs_10k_pct"], out["change_reason"]) == (None, None, "finance_lease_not_in_10q")
    assert out["value"] == 150.0 and out["assumed_zero"] == ["FinanceLeaseLiability"]
    same = tn.debt_10q_payload(_cf({}), q, 100.0, ("FinanceLeaseLiability",))   # zero aussi au 10-K : comparable
    assert (same["change_vs_10k"], same["change_reason"]) == (50.0, None)


def test_debt_10q_payload_without_a_quarter_is_null():
    from types import SimpleNamespace as NS
    assert tn.debt_10q_payload(_cf({}), None, 1.0) is None
    assert tn.debt_10q_payload(_cf({}), NS(period_end=None, accession="a", filed=date(2026, 1, 1)), 1.0) is None
