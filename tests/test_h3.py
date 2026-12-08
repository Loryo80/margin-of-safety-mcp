"""Backtest H3 (REGISTER H3.0-H3.7, H3-A2) : donnees SYNTHETIQUES uniquement. Aucun rendement
reel n'est calcule par les tests (H3.7 : un seul passage, apres commit du code)."""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from value_machine import cli
from value_machine.backtest import h3
from value_machine.providers.prices.pit import Bar, PriceError
from value_machine.quant.parser_xbrl import XbrlError

ROOT = Path(__file__).resolve().parents[1]


def _private_report(*parts: str) -> Path:
    """Fichier de reports/ ; absent du depot public (donnees de recherche privees) -> skip."""
    path = ROOT.joinpath("reports", *parts)
    if not path.exists():
        pytest.skip("private research data not distributed")
    return path


def test_constants_frozen():
    assert h3.YEARS == tuple(range(2016, 2026))
    assert h3.COHORTS == {1: h3.YEARS, 3: (2016, 2019, 2022), 5: (2016, 2021)}
    assert (h3.MIN_COHORT, h3.MIN_VALID_1Y, h3.ALPHA, h3.ROIC_MIN, h3.ROIC_MIN_N) == (100, 8, 0.05, 0.15, 5)
    assert h3.QUALITY_FLAGS == ("ebit_discontinuity", "net_dilution", "debt_payback")
    assert h3.EXCLUDED_SECTORS == ("Financials", "Real Estate") and h3.S3_MIN == 30
    assert h3.formation_date(2019) == date(2019, 4, 30) and h3.horizon_end(2016, 5) == date(2021, 4, 30)


def test_universe_archived():
    pairs = h3.parse_universe(_private_report("preh3", "sp500_wikipedia.txt").read_text(encoding="utf-8"))
    assert len(pairs) == 503 and ("MMM", "Industrials") in pairs
    assert {sec for _, sec in pairs} <= set(h3.GICS)
    uni = h3.universe(pairs)
    assert all(sec not in h3.EXCLUDED_SECTORS for _, sec in uni)
    assert len(uni) == len([p for p in pairs if p[1] not in ("Financials", "Real Estate")]) < 503


def test_parse_universe_rejects_unknown_sector():
    inline = '{| id="constituents"\n|-\n|| {{NyseSymbol|EME}}\n||  [[Emcor]]|| Industrials \n|| C&E\n|-\n|}'
    assert h3.parse_universe(inline) == [("EME", "Industrials")]
    bad = '{| id="constituents"\n|-\n|| {{NyseSymbol|AAA}}\n|| [[A]]\n|| Banking\n|-\n|}'
    with pytest.raises(ValueError):
        h3.parse_universe(bad)


def _bars(prices, start=date(2016, 4, 28), splits=None, divs=None):
    splits, divs = splits or {}, divs or {}
    return [Bar(start + timedelta(days=i), p, splits.get(i, 1.0), divs.get(i, 0.0)) for i, p in enumerate(prices)]


def test_forward_return_split_and_cash_dividend_not_reinvested():
    b = _bars([100, 100, 50, 60], splits={2: 2.0}, divs={1: 1.0, 3: 0.5})
    fr = h3.forward_return(b, b[0].day, b[-1].day)
    # 2 actions apres split : 60 x 2 + 1 (avant split) + 0.5 x 2 = 122 -> +22 %
    assert fr["r"] == pytest.approx(0.22) and not fr["truncated"]


def test_forward_return_truncated_and_frozen_after_last_bar():
    b = _bars([10, 12])
    fr = h3.forward_return(b, b[0].day, b[0].day + timedelta(days=400))
    assert fr["truncated"] and fr["r"] == pytest.approx(0.2)
    assert h3.forward_return(b, date(2000, 1, 1), date(2001, 1, 1)) is None


def test_month_ends():
    pts = h3.month_ends(date(2016, 4, 29), date(2017, 4, 30))
    assert pts[0] == date(2016, 5, 31) and pts[-1] == date(2017, 4, 30) and len(pts) == 12
    assert date(2016, 12, 31) in pts and date(2017, 2, 28) in pts


def test_holm_and_t_test():
    adj = h3.holm({"S1": 0.01, "S2": 0.04, "S3": 0.03})
    assert adj == pytest.approx({"S1": 0.03, "S3": 0.06, "S2": 0.06})
    assert h3.holm({"a": 0.2, "b": 0.9}) == pytest.approx({"a": 0.4, "b": 0.9})
    assert h3.t_greater([0.1])["p"] == 1.0 and h3.t_greater([0.05, 0.05])["p"] == 1.0
    assert h3.t_greater([0.05, 0.06, 0.04, 0.07])["p"] < 0.01
    assert h3.t_greater([-0.05, -0.06, -0.04])["p"] > 0.9


def test_spearman_ties_and_degenerate():
    assert h3.spearman([1, 2, 3, 4], [10, 20, 30, 40]) == pytest.approx(1.0)
    assert h3.spearman([1, 1, 2], [1, 2, 3]) == pytest.approx(0.866, abs=1e-3)
    assert h3.spearman([1, 2], [1, 2]) is None and h3.spearman([1, 1, 1], [1, 2, 3]) is None


def test_max_drawdown_and_top_quintile():
    assert h3.max_drawdown([1.0, 1.2, 0.9, 1.3, 1.0]) == pytest.approx(0.25)
    items = [(f"T{i:02d}", float(i)) for i in range(11)] + [("AAA", 10.0)]
    assert h3.top_quintile(items) == ["AAA", "T10"]
    assert h3.top_quintile([("X", 1.0)]) == ["X"]


class _Row(dict):
    fiscal_year_end = date(2017, 12, 31)
    original_filing_date = date(2018, 2, 20)


def _vr(cap=1000.0, oe=50.0, epv=800.0, ni=40.0, eq=500.0, price_day=date(2018, 4, 30), roic=0.2, n=10,
        raised=()):
    row = _Row(net_income=ni, equity=eq)
    flags = SimpleNamespace(flags=[SimpleNamespace(name=x, status="raised") for x in raised])
    co = SimpleNamespace(ticker="ACME", rows=[row], flags=flags,
                         buffett=SimpleNamespace(roic_total=SimpleNamespace(median=roic, n=n)))
    return SimpleNamespace(company=co, t=date(2018, 4, 30), market_cap=cap, market_cap_reason=None,
                           price_day=price_day, oe0=SimpleNamespace(value=oe, reason=None),
                           epv=SimpleNamespace(equity=epv, reason=None))


def test_signal_row_values_and_quality():
    r = h3.signal_row(_vr(), date(2009, 3, 1))
    assert (r["S1"], r["S2"], r["EY"], r["BM"]) == (0.05, 0.8, 0.04, 0.5)
    assert r["quality"] and r["guard"] is None and r["symbol"] == "ACME"
    assert h3.signal_row(_vr(oe=-10.0), date(2009, 3, 1))["S1"] == -0.01      # garde et classe
    assert not h3.signal_row(_vr(roic=0.149), date(2009, 3, 1))["quality"]
    assert not h3.signal_row(_vr(n=4), date(2009, 3, 1))["quality"]
    assert h3.signal_row(_vr(n=5, roic=0.15), date(2009, 3, 1))["quality"]
    assert not h3.signal_row(_vr(raised=("net_dilution",)), date(2009, 3, 1))["quality"]
    assert h3.signal_row(_vr(raised=("capex_surge",)), date(2009, 3, 1))["quality"]


def test_signal_row_missing_and_guards():
    r = h3.signal_row(_vr(cap=None), date(2009, 3, 1))
    assert r["S1"] is r["EY"] is r["BM"] is None and r["reasons"]["S1"] == "missing_market_cap"
    assert h3.signal_row(_vr(ni=None), date(2009, 3, 1))["reasons"]["EY"] == "missing_net_income"
    assert h3.signal_row(_vr(price_day=date(2018, 4, 19)), date(2009, 3, 1))["guard"] == "no_price_within_10d"
    assert h3.signal_row(_vr(price_day=date(2018, 4, 20)), date(2009, 3, 1))["guard"] is None
    assert h3.signal_row(_vr(), date(2018, 4, 30))["guard"] == "symbol_reuse_guard"
    assert h3.signal_row(_vr(), None)["guard"] == "symbol_reuse_guard"


def test_first_10k_date():
    f = lambda form, d: SimpleNamespace(form=form, filed=d)
    cf = SimpleNamespace(facts={("us-gaap", "X"): {"USD": (f("10-Q", date(2008, 1, 1)), f("10-K", date(2010, 2, 1)),
                                                          f("10-K", date(2009, 2, 1)))}})
    assert h3.first_10k_date(cf) == date(2009, 2, 1)
    assert h3.first_10k_date(SimpleNamespace(facts={})) is None


# ---------------------------------------------------------------- analyse synthetique

def _world(n=120, signal_works=True, years=h3.YEARS):
    """n titres ; rendement 1 an croissant avec S1 si ``signal_works`` (sinon decroissant)."""
    bars, by_year = {}, {}
    start = date(2016, 1, 1)
    days = sorted({start + timedelta(days=i) for i in range(0, (date(2026, 5, 31) - start).days, 7)}
                  | {date(y, 4, 30) for y in range(2016, 2027)})
    for i in range(n):
        sym = f"S{i:03d}"
        price, out = 100.0, []
        for d in days:
            k = (i if signal_works else n - i) + 15 * ((i * 7 + d.year) % 5)   # bruit variable par annee
            price *= (1 + k / (n * 200)) ** (1 / 4)
            out.append(Bar(d, price))
        bars[sym] = out
    for y in years:
        t = h3.formation_date(y)
        by_year[y] = {}
        for i in range(n):
            sym = f"S{i:03d}"
            by_year[y][sym] = {"symbol": sym, "price_day": t.isoformat(), "guard": None, "reasons": {},
                               "cap": 1000.0 + i, "S1": i / n, "S2": i / n + 0.1, "EY": (i % 7) / 7,
                               "BM": ((i * 37) % n) / n, "quality": i % 2 == 0}
        by_year[y]["ERR"] = {"error": "XbrlError: x"}
        by_year[y]["NOP"] = None
    return by_year, bars


def test_analyze_reaches_when_signal_works():
    by_year, bars = _world()
    res = h3.analyze(by_year, bars)
    c = res["cohorts"][1][0]
    assert c["n"] == 120 and c["valid"] and c["universe"] == 122
    assert c["excluded"] == {"error:XbrlError": 1, "no_row": 1}
    assert 0.5 < c["ic"]["S1"] < 1.0 and c["n_S3"] == 60 and c["ic"]["S3"] > 0.5
    assert len(c["top_S1"]) == 24 and c["top_S1"][0] == "S119"
    assert res["valid_1y"] == 10 and res["criteria"] == {"a": True, "b": True}
    assert (res["verdict"], res["exit"]) == ("ATTEINT", 0)
    pf = res["portfolios"]
    assert pf["top_S1"]["cumulative"] > pf["universe"]["cumulative"] > 0
    assert pf["top_S1"]["max_drawdown_monthly"] == pytest.approx(0.0)
    assert len(set(round(x["ic"]["S1"], 6) for x in res["cohorts"][1])) > 1
    assert res["label"] == h3.LABEL and len(res["cohorts"][3]) == 3 and len(res["cohorts"][5]) == 2


def test_analyze_not_reached_when_signal_inverted():
    by_year, bars = _world(signal_works=False)
    res = h3.analyze(by_year, bars)
    assert res["cohorts"][1][0]["ic"]["S1"] < -0.5
    assert (res["verdict"], res["exit"]) == ("NON ATTEINT", 1) and not res["criteria"]["a"]


def test_analyze_not_evaluable_small_cohorts():
    by_year, bars = _world(n=99)
    res = h3.analyze(by_year, bars)
    assert res["valid_1y"] == 0 and (res["verdict"], res["exit"]) == ("NON EVALUABLE", 3)
    assert "portfolios" not in res


def test_cohort_excludes_missing_signal_and_guard_and_no_bars():
    by_year, bars = _world(n=5, years=(2016,))
    rows = by_year[2016]
    rows["S000"] = dict(rows["S000"], EY=None, reasons={"EY": "missing_net_income"})
    rows["S001"] = dict(rows["S001"], guard="symbol_reuse_guard")
    del bars["S002"]
    c = h3.cohort(rows, bars, 2016, 1)
    assert c["n"] == 2 and not c["valid"]
    assert c["excluded"]["EY:missing_net_income"] == 1 and c["excluded"]["symbol_reuse_guard"] == 1
    assert c["excluded"]["no_forward_return"] == 1 and c["n_excluded_with_return"] == 2


def test_tool_error_classification():
    assert not cli._h3_tool_error(XbrlError("x")) and not cli._h3_tool_error(PriceError("x"))
    assert cli._h3_tool_error(RuntimeError("bug")) and cli._h3_tool_error(OSError("net"))


def test_cli_run_refuses_existing_result_or_missing_signals(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "H3_RESULT", str(tmp_path / "result.json"))
    monkeypatch.setattr(cli, "H3_SIGNALS", str(tmp_path / "signals.json"))
    assert cli._h3_run() == cli.EXIT_MISSING
    (tmp_path / "result.json").write_text("{}", encoding="utf-8")
    assert cli._h3_run() == cli.EXIT_TOOL


def test_s3_needs_30_titles():
    by_year, bars = _world(n=58, years=(2016,))
    assert h3.cohort(by_year[2016], bars, 2016, 1)["ic"]["S3"] is None          # 29 titres de qualite
    by_year, bars = _world(n=60, years=(2016,))
    assert h3.cohort(by_year[2016], bars, 2016, 1)["ic"]["S3"] is not None      # 30


def test_decide_boundaries():
    ok = {"mean": 0.05, "p": 0.01}
    t = lambda p, ph: {"S1": {"mean": 0.03, "p": p, "p_holm": ph}}
    assert h3.decide(t(0.001, 0.003), {"S1-EY": ok, "S1-BM": ok}, 7)[:2] == ("NON EVALUABLE", 3)
    assert h3.decide(t(0.001, 0.003), {"S1-EY": ok, "S1-BM": ok}, 8)[:2] == ("ATTEINT", 0)
    v, e, c = h3.decide(t(0.03, 0.06), {"S1-EY": ok, "S1-BM": ok}, 10)        # p brut < 0.05, Holm non
    assert (v, e, c) == ("NON ATTEINT", 1, {"a": False, "b": True})
    v, e, c = h3.decide(t(0.001, 0.003), {"S1-EY": ok, "S1-BM": {"mean": 0.02, "p": 0.051}}, 10)
    assert c == {"a": True, "b": False} and e == 1
    v, e, c = h3.decide({"S1": {"mean": -0.01, "p": 0.001, "p_holm": 0.001}}, {"S1-EY": ok}, 10)
    assert not c["a"]


def test_cli_h3_parser_defaults():
    args = cli.build_parser().parse_args(["h3", "run"])
    assert args.step == "run" and args.years == 1 and args.func is cli.cmd_h3


def test_provider_price_errors_are_tool_errors():
    from value_machine.providers.prices import alpaca
    assert cli._h3_tool_error(alpaca.PriceProviderError("429"))
    assert cli._h3_tool_error(alpaca.PriceAuthError("refus"))
    assert not cli._h3_tool_error(PriceError("serie incoherente"))


def test_cli_run_aborts_on_provider_error_and_writes_nothing(tmp_path, monkeypatch):
    import json as _json
    import subprocess

    from value_machine.providers.prices import alpaca
    sig = {"universe": [["AAA", "Industrials"]],
           "rows": [{"ticker": "AAA", "year": 2016, "symbol": "AAA", "price_day": "2016-04-29"}]}
    (tmp_path / "signals.json").write_text(_json.dumps(sig), encoding="utf-8")
    monkeypatch.setattr(cli, "H3_SIGNALS", str(tmp_path / "signals.json"))
    monkeypatch.setattr(cli, "H3_RESULT", str(tmp_path / "result.json"))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: type("R", (), {"stdout": ""})())

    async def boom(*a, **k):
        raise alpaca.PriceProviderError("HTTP 429")
    monkeypatch.setattr(alpaca, "fetch_bars", boom)
    assert cli._h3_run() == cli.EXIT_TOOL and not (tmp_path / "result.json").exists()
