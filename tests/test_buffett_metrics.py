"""buffett_metrics : ROIC (2 versions + garde), Owner Earnings (2 versions), dilution."""
from __future__ import annotations

import gzip
import json
from datetime import date
from pathlib import Path

import pytest

from value_machine.quant import buffett_metrics as bm
from value_machine.quant import financials_10y as f10
from value_machine.quant import parser_xbrl as px

FIXTURE = Path(__file__).parent / "fixtures" / "googl_companyfacts.json.gz"


def row(year, **v):
    base = {k: None for k in ("revenue", "nopat", "equity", "debt", "excess_cash", "ocf", "capex", "sbc",
                              "diluted_shares_latest_basis")}
    base.update(v)
    return f10.FinancialYear(date(year, 12, 31), base)


@pytest.fixture(scope="module")
def googl_rows():
    cf = px.load_company_facts(json.loads(gzip.decompress(FIXTURE.read_bytes())))
    return f10.build_financials(cf)


# ------------------------------------------------------------------ ROIC

BALANCE = ("equity", "debt", "excess_cash")


def flat(year, **v):
    """(exercice precedent, exercice) avec le MEME bilan : capital moyen = capital de cloture."""
    r = row(year, **v)
    return row(year - 1, **{k: v.get(k) for k in BALANCE}), r


def test_roic_two_versions():
    prev, r = flat(2024, revenue=1000, nopat=100, equity=500, debt=100, excess_cash=200)
    assert bm.roic_total(r, prev).value == pytest.approx(100 / 600)
    assert bm.roic_ex_cash(r, prev).value == pytest.approx(100 / 400)


def test_roic_uses_the_average_of_opening_and_closing_capital():
    prev = row(2023, equity=300, debt=100, excess_cash=100)          # 400 / 300 ex-cash
    r = row(2024, revenue=1000, nopat=100, equity=700, debt=100, excess_cash=300)  # 800 / 500
    assert bm.roic_total(r, prev).value == pytest.approx(100 / 600)
    assert bm.roic_ex_cash(r, prev).value == pytest.approx(100 / 400)


@pytest.mark.parametrize("prev_year_end", [None, date(2022, 12, 31), date(2024, 1, 31), date(2023, 1, 10)])
def test_roic_without_the_previous_year_balance_is_none(prev_year_end):
    r = row(2024, revenue=1000, nopat=100, equity=500, debt=0, excess_cash=0)
    prev = None if prev_year_end is None else f10.FinancialYear(
        prev_year_end, {"equity": 500, "debt": 0, "excess_cash": 0})
    for fn in (bm.roic_total, bm.roic_ex_cash):
        res = fn(r, prev)
        assert (res.value, res.reason) == (None, "no_opening_balance")


def test_a_52_53_week_previous_year_is_an_opening_balance():
    r = f10.FinancialYear(date(2024, 12, 28), {"revenue": 1000, "nopat": 100, "equity": 500, "debt": 0})
    for d in (date(2023, 12, 30), date(2023, 12, 23)):        # 364 et 371 jours
        assert bm.roic_total(r, f10.FinancialYear(d, {"equity": 500, "debt": 0})).value == pytest.approx(0.2)


@pytest.mark.parametrize("equity,debt,cash,reason", [
    (-300, 100, 0, "distorted_invested_capital"),     # capitaux propres negatifs (rachats)
    (0, 0, 0, "distorted_invested_capital"),           # capital nul
    (40, 0, 0, "distorted_invested_capital"),          # 4 % du CA < 5 %
])
def test_roic_guard_returns_none_with_a_reason(equity, debt, cash, reason):
    prev, r = flat(2024, revenue=1000, nopat=100, equity=equity, debt=debt, excess_cash=cash)
    res = bm.roic_total(r, prev)
    assert res.value is None and res.reason == reason


def test_roic_guard_applies_to_the_average_not_the_closing_capital():
    prev = row(2023, equity=-100, debt=0)
    r = row(2024, revenue=1000, nopat=100, equity=180, debt=0)     # moyenne 40 = 4 % du CA
    assert bm.roic_total(r, prev).reason == "distorted_invested_capital"


def test_roic_guard_boundary_is_inclusive_at_five_percent():
    prev, r = flat(2024, revenue=1000, nopat=10, equity=50, debt=0, excess_cash=0)
    assert bm.roic_total(r, prev).value == pytest.approx(0.2)


def test_ex_cash_guard_applies_after_removing_cash():
    """Alphabet-type : beaucoup de cash -> le capital ex-cash peut devenir < 5 % du CA."""
    prev, r = flat(2024, revenue=1000, nopat=100, equity=500, debt=0, excess_cash=480)
    assert bm.roic_total(r, prev).value == pytest.approx(0.2)
    assert bm.roic_ex_cash(r, prev).reason == "distorted_invested_capital"


def test_missing_inputs_give_none_not_zero():
    prev, r = flat(2024, revenue=1000, nopat=100, equity=500)
    assert bm.roic_total(r, prev).reason == "missing_input"
    prev, r = flat(2024, revenue=1000, nopat=100, equity=500, debt=0)
    assert bm.roic_ex_cash(r, prev).reason == "missing_input"
    # bilan d'ouverture incomplet
    r = row(2024, revenue=1000, nopat=100, equity=500, debt=0, excess_cash=0)
    assert bm.roic_total(r, row(2023, equity=500)).reason == "missing_input"
    assert bm.roic_ex_cash(r, row(2023, equity=500, debt=0)).reason == "missing_input"


def test_debt_definition_is_pluggable():
    prev, r = flat(2024, revenue=1000, nopat=100, equity=500, debt=100, excess_cash=0)
    assert bm.roic_total(r, prev, debt_of=lambda _: 400).value == pytest.approx(100 / 900)


def test_results_are_provisional_while_debt_is_not_frozen():
    prev, r = flat(2024, revenue=1000, nopat=100, equity=500, debt=100, excess_cash=0)
    assert bm.roic_total(r, prev).provisional is (not f10.DEBT_DEFINITION_FROZEN)


def test_summary_stats_skip_none_and_count_them():
    s = bm.summarize([0.1, None, 0.3, 0.2])
    assert (s.mean, s.median, s.n, s.n_missing) == (pytest.approx(0.2), pytest.approx(0.2), 3, 1)
    assert s.stdev == pytest.approx(0.1)
    assert bm.summarize([None, None]).mean is None


# ------------------------------------------------------------------ Owner Earnings

def test_fcf_ex_sbc_conservative():
    assert bm.fcf_ex_sbc_conservative(row(2024, ocf=100, capex=30, sbc=10)) == 60
    assert bm.fcf_ex_sbc_conservative(row(2024, ocf=100, capex=30)) is None


def test_maintenance_capex_uses_the_trailing_median_only():
    """Point-in-Time : la mediane CapEx/CA de l'annee Y n'utilise que les annees <= Y."""
    rows = [
        row(2021, revenue=100, capex=5, ocf=20, sbc=1),     # 5 %
        row(2022, revenue=100, capex=7, ocf=20, sbc=1),     # 7 %
        row(2023, revenue=100, capex=50, ocf=60, sbc=1),    # 50 % (explosion CapEx)
        row(2024, revenue=100, capex=60, ocf=70, sbc=1),    # 60 % : futur pour 2023
    ]
    oe = bm.owner_earnings_maint_est(rows)
    # 2023 : mediane(5, 7, 50) = 7 % -> CapEx maint 7 -> 60 - 7 - 1
    assert oe[date(2023, 12, 31)] == pytest.approx(52)
    # 2021 : une seule annee -> mediane = 5 % = CapEx total
    assert oe[date(2021, 12, 31)] == pytest.approx(14)


def test_maintenance_capex_never_exceeds_total_capex():
    rows = [row(2021, revenue=100, capex=50, ocf=60, sbc=0), row(2022, revenue=100, capex=10, ocf=60, sbc=0)]
    # 2022 : mediane(50 %, 10 %) = 30 % -> 30 > CapEx total 10 -> min = 10
    assert bm.owner_earnings_maint_est(rows)[date(2022, 12, 31)] == pytest.approx(50)


def test_maintenance_capex_window_is_ten_years():
    """2000-2004 a 90 %, 2005-2010 a 10 %, 2011 a 80 %. Fenetre 2002-2011 : mediane 10 %
    -> OE 2011 = 100 - 10 = 90. Avec 12 ans, la mediane serait 45 % -> 55."""
    pct = {**{y: 90 for y in range(2000, 2005)}, **{y: 10 for y in range(2005, 2011)}, 2011: 80}
    rows = [row(y, revenue=100, capex=pct[y], ocf=100, sbc=0) for y in range(2000, 2012)]
    assert bm.MAINT_CAPEX_WINDOW_YEARS == 10
    assert bm.owner_earnings_maint_est(rows)[date(2011, 12, 31)] == pytest.approx(90)


# ------------------------------------------------------------------ dilution

def test_net_dilution_over_the_window():
    rows = [row(2015, diluted_shares_latest_basis=100.0), row(2020, diluted_shares_latest_basis=None),
            row(2025, diluted_shares_latest_basis=90.0)]
    d = bm.net_dilution(rows)
    assert d.change == pytest.approx(-0.10)
    assert d.cagr == pytest.approx((0.9) ** (1 / 10) - 1)
    assert (d.first_year, d.last_year) == (2015, 2025)


def test_net_dilution_needs_two_points():
    assert bm.net_dilution([row(2025, diluted_shares_latest_basis=90.0)]).change is None


# ------------------------------------------------------------------ Alphabet

def test_googl_report(googl_rows):
    rep = bm.buffett_report(googl_rows)
    last = rep.by_year[date(2025, 12, 31)]
    assert last.roic_total.value is not None and last.roic_ex_cash.value is not None
    assert last.roic_ex_cash.value > last.roic_total.value            # cash net important
    assert rep.dilution.change < 0                                    # rachats nets 2016-2025
    assert rep.roic_ex_cash.n + rep.roic_ex_cash.n_missing == 10
    first = rep.by_year[min(rep.by_year)]
    assert first.roic_total.reason == "no_opening_balance"          # 10 lignes -> 9 ROIC


def test_googl_eleven_rows_give_ten_roics():
    cf = px.load_company_facts(json.loads(gzip.decompress(FIXTURE.read_bytes())))
    opening, *rows = f10.build_financials(cf, years=11)
    rep = bm.buffett_report(rows, opening=opening)
    assert (rep.roic_total.n, rep.roic_total.n_missing) == (10, 0)


@pytest.mark.parametrize("revenue,equity", [(0, 0), (0, -10), (-100, 0)])
def test_roic_guard_with_zero_or_negative_revenue(revenue, equity):
    prev, r = flat(2024, revenue=revenue, nopat=5, equity=equity, debt=0, excess_cash=0)
    assert bm.roic_total(r, prev).reason == "distorted_invested_capital"


def test_report_is_flagged_provisional_while_debt_is_not_frozen(googl_rows, monkeypatch):
    assert bm.buffett_report(googl_rows).provisional is False
    monkeypatch.setattr(f10, "DEBT_DEFINITION_FROZEN", False)
    rep = bm.buffett_report(googl_rows)
    assert rep.provisional is True
    assert rep.by_year[date(2025, 12, 31)].roic_total.provisional is True


def test_opening_row_feeds_the_first_roic_but_no_summary():
    opening = row(2022, equity=500, debt=0, excess_cash=0, diluted_shares_latest_basis=1000)
    rows = [row(2023, revenue=1000, nopat=100, equity=500, debt=0, excess_cash=0, diluted_shares_latest_basis=100),
            row(2024, revenue=1000, nopat=100, equity=500, debt=0, excess_cash=0, diluted_shares_latest_basis=100)]
    rep = bm.buffett_report(rows, opening=opening)
    assert set(rep.by_year) == {date(2023, 12, 31), date(2024, 12, 31)}
    assert (rep.roic_total.n, rep.roic_total.n_missing) == (2, 0)
    assert rep.dilution.change == 0                                     # l'ouverture n'entre pas
    assert bm.buffett_report(rows).roic_total.n_missing == 1


# ---------------------------------------------------------------- H3-A3 : exercices, pas annees civiles

def _fy(end, **vals):
    from value_machine.quant import financials_10y as _f10
    return _f10.FinancialYear(end, dict(vals))


def test_fiscal_years_between_52_53_weeks():
    from datetime import date as _d
    assert bm.fiscal_years_between(_d(2016, 1, 2), _d(2016, 12, 31)) == 1
    assert bm.fiscal_years_between(_d(2015, 12, 31), _d(2024, 12, 28)) == 9
    assert bm.fiscal_years_between(_d(2020, 6, 30), _d(2020, 6, 30)) == 0


def test_net_dilution_counts_fiscal_years_not_calendar_years():
    from datetime import date as _d
    ends = [_d(2016, 1, 2)] + [_d(2016 + k, 12, 31) for k in range(9)]       # 10 exercices, 9 intervalles
    rows = [_fy(e, diluted_shares_latest_basis=100.0) for e in ends]
    rows[-1] = _fy(ends[-1], diluted_shares_latest_basis=120.0)
    d = bm.net_dilution(rows)
    assert d.cagr == pytest.approx(1.2 ** (1 / 9) - 1) and d.change == pytest.approx(0.2)


def test_net_dilution_degenerate_inputs_are_unknown_not_a_crash():
    from datetime import date as _d
    same_year = [_fy(_d(2016, 1, 2), diluted_shares_latest_basis=100.0),
                 _fy(_d(2016, 2, 1), diluted_shares_latest_basis=110.0)]
    assert bm.net_dilution(same_year).cagr is None
    zero = [_fy(_d(2015, 12, 31), diluted_shares_latest_basis=0.0),
            _fy(_d(2018, 12, 31), diluted_shares_latest_basis=110.0)]
    assert bm.net_dilution(zero).cagr is None
    neg = [_fy(_d(2015, 12, 31), diluted_shares_latest_basis=-5.0),
           _fy(_d(2018, 12, 31), diluted_shares_latest_basis=110.0)]
    assert bm.net_dilution(neg).cagr is None


def test_oe_maint_window_is_ten_fiscal_years_with_52_53_week_ends():
    from datetime import date as _d
    ends = [_d(2015, 1, 3)] + [_d(2015 + k, 12, 31) for k in range(10)]      # 11 exercices
    rows = [_fy(e, capex=10.0, revenue=100.0, ocf=50.0, sbc=0.0) for e in ends]
    rows[0] = _fy(ends[0], capex=90.0, revenue=100.0, ocf=50.0, sbc=0.0)     # hors fenetre (11e exercice)
    oe = bm.owner_earnings_maint_est(rows)
    assert oe[ends[-1]] == pytest.approx(40.0)          # mediane 10 % sur 10 exercices, l'ancien exclu



def test_oe_maint_window_excludes_the_eleventh_fiscal_year():
    from datetime import date as _d
    old = _fy(_d(2015, 1, 3), capex=10.0, revenue=100.0, ocf=50.0, sbc=0.0)       # 10 exercices avant
    cur = _fy(_d(2024, 12, 28), capex=80.0, revenue=100.0, ocf=50.0, sbc=0.0)
    assert bm.fiscal_years_between(old.fiscal_year_end, cur.fiscal_year_end) == 10
    # fenetre = exercice courant seul : mediane 80 % -> maintenance 80 -> OE = 50 - 80
    assert bm.owner_earnings_maint_est([old, cur])[cur.fiscal_year_end] == pytest.approx(-30.0)


# ------------------------------------------------------------------ CapEx de maintenance seul (H4)

def _rows_capex(with_ocf):
    pct = [5, 7, 50, 60, 10, 12]
    return [row(2016 + i, revenue=100 + 10 * i, capex=(100 + 10 * i) * p / 100,
                ocf=(200 + i) if with_ocf else None, sbc=(1 + i) if with_ocf else None)
            for i, p in enumerate(pct)]


def test_maint_capex_matches_owner_earnings_maint_est():
    rows = _rows_capex(True)
    m, oe = bm.maint_capex(rows), bm.owner_earnings_maint_est(rows)
    for r in rows:
        assert oe[r.fiscal_year_end] == pytest.approx(r["ocf"] - m[r.fiscal_year_end] - r["sbc"])


def test_maint_capex_needs_only_capex_and_revenue():
    m = bm.maint_capex(_rows_capex(False))
    assert len(m) == 6 and all(v is not None for v in m.values())


def test_maint_capex_none_when_capex_or_revenue_missing_or_window_empty():
    rows = [row(2020, revenue=100, capex=None), row(2021, revenue=None, capex=5),
            row(2022, revenue=100, capex=5)]
    m = bm.maint_capex(rows)
    assert m[date(2020, 12, 31)] is None and m[date(2021, 12, 31)] is None
    assert m[date(2022, 12, 31)] == pytest.approx(5)          # fenetre = 2022 seule
    assert bm.maint_capex([row(2020, revenue=0, capex=5)])[date(2020, 12, 31)] is None


def test_buffett_report_median_reads_history_but_reports_only_the_window():
    """Correctif #1 : history ne sert qu'a la mediane ; by_year ne couvre que rows."""
    hist = [row(y, revenue=100, capex=2, ocf=50, sbc=0) for y in range(2012, 2019)]   # 2 %
    rows = [row(2019, revenue=100, capex=30, ocf=50, sbc=0), row(2020, revenue=100, capex=40, ocf=50, sbc=0)]
    rep = bm.buffett_report(rows, history=hist)
    assert sorted(rep.by_year) == [date(2019, 12, 31), date(2020, 12, 31)]
    # 2019 : mediane(7 x 2 %, 30 %) = 2 % -> CapEx maint 2 -> 50 - 2 ; sans history : 30 % -> 50 - 30
    assert rep.by_year[date(2019, 12, 31)].owner_earnings_maint_est == pytest.approx(48)
    assert bm.buffett_report(rows).by_year[date(2019, 12, 31)].owner_earnings_maint_est == pytest.approx(20)


def test_maint_capex_year_gives_the_value_of_maint_capex_and_its_reason():
    """Acces public a la regle : valeur de ``maint_capex``, avec la raison de son absence."""
    known = f10.FinancialYear(date(2024, 12, 31), {"capex": 10, "revenue": 100})
    missing = f10.FinancialYear(date(2025, 12, 31), {"capex": None, "revenue": 100})
    rows = [known, missing]
    assert bm.maint_capex_year(rows, known) == bm.Ratio(bm.maint_capex(rows)[known.fiscal_year_end])
    assert bm.maint_capex_year(rows, missing) == bm.Ratio(None, "missing_input")
