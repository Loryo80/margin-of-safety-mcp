"""Conditions F1 de vm_screen (REGISTER Finder `vm screen`, F1.3, F1.8, S51.1)."""
import pytest

from value_machine.quant import screen
from value_machine.quant.red_flags import Flag

FLAGS = ("debt_payback", "net_dilution", "ebit_discontinuity")


def cond(**changes):
    kw = {"sic": "3571", "financial": False, "market_cap": 1e12, "market_cap_reason": None,
          "net_incomes": [1.0] * 10, "roic_median": 0.30, "roic_years": 10, "oe0": 1.0, "oe0_reason": None,
          "flags": {n: Flag(n, "clear", 0.0, 0.0, "d") for n in FLAGS}}
    kw.update(changes)
    return {c.id: c for c in screen.conditions(**kw)}


def test_eight_conditions_in_order_all_true_by_default():
    c = cond()
    assert list(c) == [f"F1.{i}" for i in range(1, 9)]
    assert all(v.result is True and v.reason is None and v.threshold for v in c.values())


@pytest.mark.parametrize("incomes, result, reason", [
    ([1.0] * 10, True, None),
    ([1.0] * 9 + [-1.0], True, None),
    ([1.0] * 8 + [0.0, -1.0], False, None),
    ([-1.0, -1.0, 1.0], False, None),                      # 2 pertes connues : 9 sur 10 hors d'atteinte
    ([1.0] * 9, None, "fewer_than_10_known_years"),
    ([1.0] * 9 + [None], None, "fewer_than_10_known_years"),
])
def test_f13_earnings(incomes, result, reason):
    c = cond(net_incomes=incomes)["F1.3"]
    assert (c.result, c.reason) == (result, reason)
    assert c.value == sum(1 for x in incomes if x is not None and x > 0)


@pytest.mark.parametrize("cap, result", [(300_000_000.0, True), (299_999_999.0, False), (None, None)])
def test_f12_market_cap(cap, result):
    c = cond(market_cap=cap, market_cap_reason=None if cap else "missing_price_credentials")["F1.2"]
    assert c.result is result and c.value == cap
    assert c.reason == (None if cap else "missing_price_credentials")


@pytest.mark.parametrize("median, years, result",
                         [(0.10, 5, True), (0.0999, 10, False), (0.30, 4, None), (None, 0, None)])
def test_f14_roic(median, years, result):
    c = cond(roic_median=median, roic_years=years)["F1.4"]
    assert c.result is result
    assert c.reason == (None if result is not None else "fewer_than_5_known_years")


@pytest.mark.parametrize("oe0, result", [(1.0, True), (0.0, False), (None, None)])
def test_f15_owner_earnings(oe0, result):
    c = cond(oe0=oe0, oe0_reason=None if oe0 is not None else "missing_input")["F1.5"]
    assert c.result is result and c.reason == (None if oe0 is not None else "missing_input")


@pytest.mark.parametrize("status, result", [("clear", True), ("raised", False), ("unknown", None)])
@pytest.mark.parametrize("flag, ident", list(zip(FLAGS, ("F1.6", "F1.7", "F1.8"))))
def test_flag_conditions(flag, ident, status, result):
    flags = {n: Flag(n, "clear", 0.0, 0.0, "d") for n in FLAGS}
    flags[flag] = Flag(flag, status, None if result is None else 3.0, 0.0, "why")
    c = cond(flags=flags)[ident]
    assert c.name == flag and c.result is result
    assert c.reason == ("why" if result is None else None)


def test_a_missing_flag_is_unknown():
    assert cond(flags={})["F1.6"].result is None


@pytest.mark.parametrize("sic, result",
                         [("5999", True), ("6000", False), ("6799", False), ("6800", True), (None, None)])
def test_f11_sic(sic, result):
    c = cond(sic=sic)["F1.1"]
    assert c.result is result and c.value == sic
    assert c.reason == (None if sic else "sector_unknown")


def test_financial_issuer_nulls_only_what_is_out_of_model():
    c = cond(sic="6022", financial=True)
    assert {k for k, v in c.items() if v.reason == "financial_sector_out_of_model"} == {"F1.4", "F1.5", "F1.6", "F1.8"}
    assert all(c[k].result is None and c[k].value is None for k in ("F1.4", "F1.5", "F1.6", "F1.8"))
    assert c["F1.1"].result is False and c["F1.2"].result is True and c["F1.3"].result is True


def test_a_raised_flag_without_figure_says_why():
    """Dette positive et FCF moyen <= 0 : fausse, aucune valeur ; la raison dit pourquoi (relecture du 2026-12-17)."""
    flag = screen.rf.Flag("debt_payback", "raised", None, 5.0, "debt > 0 and mean FCF <= 0")
    got = screen._flag("F1.6", "debt_payback", {"debt_payback": flag})
    assert got.result is False and got.value is None and got.reason == "debt > 0 and mean FCF <= 0"
