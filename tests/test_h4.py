"""Backtest H4 (REGISTER H4.*) : constantes gelees et chargeur du tirage archive.
Donnees SYNTHETIQUES ou archive du tirage uniquement ; aucun rendement futur."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from value_machine.backtest import h4

ROOT = Path(__file__).resolve().parents[1]
METC_CIK = 1687187  # lu une fois dans reports/preh4/draw.json


def test_constants_frozen():
    assert h4.YEARS == tuple(range(2016, 2026))
    assert (h4.CAP_FLOOR, h4.MIN_COHORT, h4.V_MIN, h4.MIN_VALID_1Y, h4.ALPHA) == (50_000_000, 100, 30, 8, 0.05)
    assert (h4.OE_YEARS, h4.PE_MAX, h4.PB_MAX, h4.PE_X_PB_MAX, h4.CURRENT_RATIO_MIN) == (3, 15, 1.5, 22.5, 2)
    assert h4.NET_NET_FRACTION == 2 / 3 and h4.EARNINGS_YEARS == 10
    assert h4.VARIANTS == ("P", "V1", "V2") and h4.REFERENCE == ("EY", "BM")
    assert h4.DA_CHAIN == ("DepreciationDepletionAndAmortization", "DepreciationAndAmortization",
                           "DepreciationAmortizationAndAccretionNet")
    assert h4.DA_SPLIT == ("Depreciation", "AmortizationOfIntangibleAssets")
    assert h4.LABEL == ("Phase A H4 - biais de survivance present (liste actuelle des societes cotees), "
                        "univers hors S&P 500")


def test_load_draw_archived_file_crlf_or_lf():
    raw = (ROOT / h4.DRAW_PATH).read_bytes()
    lf = raw.replace(b"\r\n", b"\n")
    for data in (lf, lf.replace(b"\n", b"\r\n")):
        drawn = h4.load_draw(data)
        assert len(drawn) == 1000 and drawn[0]["ticker"] == "METC" and drawn[0]["cik"] == METC_CIK
        assert len({d["cik"] for d in drawn}) == 1000


def test_load_draw_rejects_other_content():
    lf = (ROOT / h4.DRAW_PATH).read_bytes().replace(b"\r\n", b"\n")
    with pytest.raises(h4.DrawError):
        h4.load_draw(lf.replace(b'"METC"', b'"METX"'))


def test_load_draw_rejects_bad_seed_and_count(monkeypatch):
    # empreinte recalculee pour isoler les gardes seed / effectif de la garde d'empreinte
    lf = (ROOT / h4.DRAW_PATH).read_bytes().replace(b"\r\n", b"\n")
    for mutate in (lambda o: o.update(seed=1), lambda o: o.update(drawn=o["drawn"][:-1])):
        o = json.loads(lf)
        mutate(o)
        data = json.dumps(o).encode()
        monkeypatch.setattr(h4, "DRAW_SHA256_LF", hashlib.sha256(data).hexdigest())
        with pytest.raises(h4.DrawError):
            h4.load_draw(data)


# ------------------------------------------------------------------ amortissements, OE de Buffett, numerateur de P

from datetime import date  # noqa: E402

from value_machine.quant import financials_10y as f10  # noqa: E402
from value_machine.quant import parser_xbrl as px  # noqa: E402

START, END, ACC = "2024-01-01", "2024-12-31", "k24"


def _cf(tags: dict[str, list[tuple]]) -> px.CompanyFacts:
    """tag -> [(val, accn)] ; meme format que tests/test_financials_10y.py::_cf (10-K annuel USD)."""
    facts = {}
    for tag, entries in tags.items():
        facts[tag] = {"units": {"USD": [
            {"val": v, "end": END, "filed": "2025-02-01", "start": START, "form": "10-K",
             "accn": a, "fy": None, "fp": "FY"} for v, a in entries]}}
    return px.load_company_facts({"cik": 1, "entityName": "X", "facts": {"us-gaap": facts}})


def _row(year=2024, original=True, **v):
    base = {k: None for k in ("net_income", "capex", "revenue", "ocf", "sbc")}
    base.update(v)
    orig = None
    if original:
        orig = px.Fact("Revenues", "USD", 1.0, date(year, 1, 1), date(year, 12, 31),
                       date(year + 1, 2, 1), "10-K", ACC, None, "FY")
    return f10.FinancialYear(date(year, 12, 31), base, original=orig)


@pytest.mark.parametrize("tags,expected", [
    ({"DepreciationDepletionAndAmortization": 10, "DepreciationAndAmortization": 99},
     (10, "DepreciationDepletionAndAmortization")),
    ({"DepreciationAndAmortization": 7}, (7, "DepreciationAndAmortization")),
    ({"DepreciationAmortizationAndAccretionNet": 5}, (5, "DepreciationAmortizationAndAccretionNet")),
    ({"Depreciation": 4, "AmortizationOfIntangibleAssets": 2},
     (6, "Depreciation+AmortizationOfIntangibleAssets")),
    ({"Depreciation": 4}, (None, "depreciation_only")),
    ({"AmortizationOfIntangibleAssets": 2}, (None, "missing")),
    ({}, (None, "missing")),
])
def test_depreciation_chain(tags, expected):
    cf = _cf({t: [(v, ACC)] for t, v in tags.items()})
    assert h4.depreciation(cf, _row()) == expected


def test_depreciation_ignores_other_filing_and_conflict():
    cf = _cf({"DepreciationDepletionAndAmortization": [(10, "autre")],
              "DepreciationAndAmortization": [(7, ACC)]})
    assert h4.depreciation(cf, _row()) == (7, "DepreciationAndAmortization")      # voie 1 d'un autre depot ignoree
    cf = _cf({"DepreciationDepletionAndAmortization": [(10, ACC), (11, ACC)],
              "DepreciationAndAmortization": [(7, ACC)]})
    assert h4.depreciation(cf, _row()) == (None, "conflict")                       # pas de repli apres conflit
    cf = _cf({"Depreciation": [(4, ACC), (5, ACC)], "AmortizationOfIntangibleAssets": [(2, ACC)]})
    assert h4.depreciation(cf, _row()) == (None, "conflict")
    cf = _cf({"Depreciation": [(4, ACC)], "AmortizationOfIntangibleAssets": [(2, "autre")]})
    assert h4.depreciation(cf, _row()) == (None, "depreciation_only")


def test_depreciation_without_original_filing():
    cf = _cf({"DepreciationAndAmortization": [(7, ACC)]})
    assert h4.depreciation(cf, _row(original=False)) == (None, "no_original_filing")


def test_depreciation_other_xbrl_error_propagates(monkeypatch):
    def boom(*a, **k):
        raise px.XbrlError("autre : panne")
    monkeypatch.setattr(px, "fact_in_filing", boom)
    with pytest.raises(px.XbrlError):
        h4.depreciation(_cf({}), _row())


def test_owner_earnings_b_formula_and_missing_terms():
    cf = _cf({"DepreciationAndAmortization": [(7, ACC)]})
    r = _row(net_income=100, capex=20, revenue=200)
    # maint_capex = min(20, mediane(10 %) * 200 = 20) = 20 -> 100 + 7 - 20
    assert h4.owner_earnings_b(cf, [r])[date(2024, 12, 31)] == pytest.approx(87)
    assert h4.owner_earnings_b(cf, [_row(net_income=None, capex=20, revenue=200)])[date(2024, 12, 31)] is None
    assert h4.owner_earnings_b(cf, [_row(net_income=1, capex=None, revenue=200)])[date(2024, 12, 31)] is None
    assert h4.owner_earnings_b(_cf({}), [r])[date(2024, 12, 31)] is None           # amortissements inconnus


def _ds(*years):
    return [_row(y) for y in years]


def _oe(rows, *vals):
    return {r.fiscal_year_end: v for r, v in zip(rows, vals)}


def test_p_numerator_rules():
    rows = _ds(2018, 2019, 2020)
    assert h4.p_numerator(rows, _oe(rows, 10, 20, -60)) == (pytest.approx(-10), None)   # <= 0 gardee
    rows = _ds(2019, 2020, 2022)
    assert h4.p_numerator(rows, _oe(rows, 1, 2, 3)) == (None, "non_consecutive")
    rows = _ds(2018, 2019, 2020)
    assert h4.p_numerator(rows, _oe(rows, 1, None, 3)) == (None, "missing_oe_b")
    rows = _ds(2019, 2020)
    assert h4.p_numerator(rows, _oe(rows, 1, 2)) == (None, "fewer_than_3_years")
    rows = _ds(2015, 2016, 2017, 2018, 2019, 2020)                                  # seuls les 3 derniers comptent
    assert h4.p_numerator(rows, _oe(rows, None, 5, 5, 3, 6, 9)) == (pytest.approx(6), None)
    rows = _ds(2020, 2018, 2019)                                                    # tri par exercice
    assert h4.p_numerator(rows, _oe(rows, 9, 3, 6)) == (pytest.approx(6), None)


def test_p_numerator_too_short_span_is_also_non_consecutive():
    rows = _ds(2019, 2020, 2020)                     # ecart 1 exercice < 2 : pas non plus consecutif
    assert h4.p_numerator(rows, _oe(rows, 1, 2, 3)) == (None, "non_consecutive")


def test_depreciation_chain_priority():
    cf = _cf({"DepreciationAndAmortization": [(7, ACC)], "DepreciationAmortizationAndAccretionNet": [(5, ACC)]})
    assert h4.depreciation(cf, _row()) == (7, "DepreciationAndAmortization")              # voie 2 avant 3
    cf = _cf({"DepreciationAmortizationAndAccretionNet": [(5, ACC)],
              "Depreciation": [(4, ACC)], "AmortizationOfIntangibleAssets": [(2, ACC)]})
    assert h4.depreciation(cf, _row()) == (5, "DepreciationAmortizationAndAccretionNet")  # voie 3 avant 4


# ------------------------------------------------------------------ ligne de signaux a T (Task 3)

from types import SimpleNamespace  # noqa: E402


def _cf3(da=7):
    """D&A (voie 2) pour les exercices 2022-2024, meme depot ACC."""
    facts = {"DepreciationAndAmortization": {"units": {"USD": [
        {"val": da, "end": f"{y}-12-31", "filed": f"{y + 1}-02-01", "start": f"{y}-01-01", "form": "10-K",
         "accn": ACC, "fy": None, "fp": "FY"} for y in (2022, 2023, 2024)]}}}
    return px.load_company_facts({"cik": 1, "entityName": "X", "facts": {"us-gaap": facts}})


def _grow(year, **over):
    v = {"net_income": 100, "capex": 20, "revenue": 200, "ocf": None, "sbc": None,
         "eps_diluted": 5.0, "equity": 400.0, "current_assets": 500.0, "current_liabilities": 200.0,
         "total_liabilities": 200.0, "preferred_stock": 0.0, "debt_noncurrent": 100.0}
    v.update(over)
    r = _row(year, **v)
    r.eps_split_factor = 1.0
    return r


def _gvr(cap=1000.0, raw_close=50.0, split_factor=1.0, price_day=date(2025, 4, 30), rows=None, years=3, **last):
    rows = rows or [_grow(y) for y in range(2025 - years, 2024)] + [_grow(2024, **last)]
    co = SimpleNamespace(ticker="ACME", rows=rows, flags=SimpleNamespace(flags=[]),
                         buffett=SimpleNamespace(roic_total=SimpleNamespace(median=None, n=0)))
    return SimpleNamespace(company=co, t=date(2025, 4, 30), market_cap=cap, market_cap_reason=None,
                           price_day=price_day, oe0=SimpleNamespace(value=None, reason=None),
                           epv=SimpleNamespace(equity=None, reason=None), raw_close=raw_close,
                           split_factor=split_factor)


F10K = date(2009, 3, 1)


def test_signal_row_values():
    r = h4.signal_row(_gvr(), F10K, _cf3())
    assert r["P"] == pytest.approx(0.087)                       # moyenne OE_B = 100 + 7 - 20 = 87 ; cap 1000
    assert r["pe"] == pytest.approx(10.0) and r["pb"] == pytest.approx(2.5)
    assert r["V1"] == pytest.approx(1 / 25)
    assert r["V2"] == pytest.approx(0.3)                        # ncav = 500 - 200 - 0 = 300
    assert (r["EY"], r["BM"]) == (0.1, 0.4)
    assert r["guard"] is None and r["symbol"] == "ACME" and r["cap_floor_ok"] is False  # 1000 < 50 M$
    assert set(r["oe_b"]) == set(r["da_methods"]) == {"2022-12-31", "2023-12-31", "2024-12-31"}
    assert set(r["da_methods"].values()) == {"DepreciationAndAmortization"}
    assert all(v == pytest.approx(87) for v in r["oe_b"].values())
    for k in ("S1", "S2", "S3", "quality"):
        assert k not in r
    assert r["reasons"] == {}


def test_signal_row_price_uses_split_factor():
    r = h4.signal_row(_gvr(raw_close=50.0, split_factor=2.0), F10K, _cf3())
    assert r["pe"] == pytest.approx(20.0)                       # prix 100 / BPA 5
    r = h4.signal_row(_gvr(raw_close=None), F10K, _cf3())
    assert r["pe"] is None and r["V1"] is None and r["reasons"]["V1"] == "missing_price"
    assert h4.signal_row(_gvr(split_factor=None), F10K, _cf3())["pe"] is None


def test_p_reasons_and_missing_cap():
    r = h4.signal_row(_gvr(cap=None), F10K, _cf3())
    assert r["P"] is None and r["V1"] is None and r["V2"] is None
    assert r["reasons"]["P"] == r["reasons"]["V2"] == "missing_cap"
    assert r["reasons"]["EY"] == r["reasons"]["BM"] == "missing_market_cap"
    assert r["cap_floor_ok"] is None and r["net_net"] is None
    r = h4.signal_row(_gvr(), F10K, _cf({}))                     # amortissements inconnus
    assert r["P"] is None and r["reasons"]["P"] == "missing_oe_b"
    assert set(r["da_methods"].values()) == {"missing"}
    r = h4.signal_row(_gvr(rows=[_grow(2023), _grow(2024)]), F10K, _cf3())
    assert r["reasons"]["P"] == "fewer_than_3_years"


def test_p_negative_kept():
    r = h4.signal_row(_gvr(net_income=-500), F10K, _cf3())     # OE 2024 tres negatif ; moyenne < 0
    assert r["P"] is not None and r["P"] < 0


def test_v1_undefined_when_eps_or_book_non_positive():
    rows = [_grow(y, eps_diluted=-1.0) for y in (2022, 2023, 2024)]
    r = h4.signal_row(_gvr(rows=rows), F10K, _cf3())
    assert r["V1"] is None and r["pe"] is None and r["reasons"]["V1"] == "non_positive_earnings"
    r = h4.signal_row(_gvr(equity=0.0), F10K, _cf3())
    assert r["V1"] is None and r["pb"] is None and r["reasons"]["V1"] == "non_positive_book"


def test_v2_negative_kept():
    r = h4.signal_row(_gvr(current_assets=100.0), F10K, _cf3())   # ncav = 100 - 200 = -100
    assert r["V2"] == pytest.approx(-0.1)


def _def(**kw):
    kw.setdefault("years", 10)
    r = h4.signal_row(_gvr(**kw), F10K, _cf3())
    return r["defensive"], r["defensive_detail"]


def _def_rows(rows):
    return h4.signal_row(_gvr(rows=rows), F10K, _cf3())["defensive_detail"]["earnings_positive"]


def _good(years, **last):
    """Lignes passant tous les criteres (pb 1.43, pe 10, cr 2.5) sur les exercices donnes."""
    return [_grow(y, **(dict(equity=700.0, **last) if y == years[-1] else {})) for y in years]


def test_defensive_non_positive_earnings_and_book_are_fails():
    d, detail = _def(equity=-10.0)                                # fonds propres <= 0 : echec, pas inconnu
    assert d is False and detail["pb_or_pe_x_pb"] is False
    rows = [_grow(y, eps_diluted=-1.0, equity=700.0) for y in range(2015, 2025)]
    r = h4.signal_row(_gvr(rows=rows), F10K, _cf3())              # BPA moyen <= 0, net_income > 0 partout
    assert r["defensive"] is False and r["defensive_detail"]["pe"] is False
    assert r["V1"] is None                                        # V1 inchange
    d, detail = _def(equity=700.0, raw_close=None)                # prix manquant : inconnu
    assert detail["pe"] is None and d is None
    d, detail = _def(equity=400.0, raw_close=None)                # pb 2.5 > 1.5 et pe inconnu
    assert detail["pb_or_pe_x_pb"] is None


def test_defensive_earnings_window():
    yrs = list(range(2015, 2025))
    assert _def_rows(_good(yrs)) is True                          # 10 exercices consecutifs positifs
    assert _def_rows(_good(yrs[1:])) is None                      # 9 exercices
    gap = [y for y in range(2014, 2025) if y != 2020]             # 10 lignes, un trou
    assert len(gap) == 10 and _def_rows(_good(gap)) is None
    rows = _good(yrs[3:])                                         # 7 lignes dont une negative
    rows[2] = _grow(rows[2].fiscal_year_end.year, net_income=-1)
    assert _def_rows(rows) is False
    rows = _good(yrs)
    rows[0] = _grow(2015, net_income=None)
    assert _def_rows(rows) is None


def test_defensive_tristate():
    ok, detail = _def(equity=700.0)                               # pb 1.43 ; pe 10 ; cr 2.5
    assert ok is True and all(v is True for v in detail.values()) and len(detail) == 5
    assert _def(equity=700.0, current_assets=380.0)[0] is False   # cr 1.9
    d, detail = _def(equity=700.0, debt_noncurrent=None)
    assert d is None and detail["debt"] is None
    d, detail = _def(equity=700.0, debt_noncurrent=400.0)         # 400 > 500 - 200
    assert d is False and detail["debt"] is False
    rows = _good(list(range(2015, 2025)))
    rows[0], rows[1] = _grow(2015, net_income=None), _grow(2016, net_income=-1)
    assert _def_rows(rows) is False                               # un False prime sur un None
    rows[1] = _grow(2016, net_income=0)
    assert _def_rows(rows) is False
    d, detail = _def(equity=500.0)                                # pb 2 mais pe*pb 20 : critere OK
    assert detail["pb_or_pe_x_pb"] is True and d is True
    d, detail = _def(equity=400.0)                                # pb 2.5, pe*pb 25 > 22.5
    assert detail["pb_or_pe_x_pb"] is False and d is False
    assert _def(raw_close=75.0, equity=700.0)[1]["pe"] is True    # pe 15 : borne incluse
    assert _def(raw_close=76.0, equity=700.0)[1]["pe"] is False


def test_net_net():
    nn = lambda cap, **k: h4.signal_row(_gvr(cap=cap, **k), F10K, _cf3())["net_net"]
    assert nn(200.0) is True                                      # ncav 300, cap 200 = 2/3 x 300
    assert nn(201.0) is False
    assert nn(1.0, current_assets=195.0) is False                 # ncav -5
    assert nn(1.0, current_assets=None) is None                   # ncav inconnu
    assert nn(None) is None
    assert nn(None, current_assets=195.0) is False                # ncav -5 : faux meme sans cap


def test_cap_floor_flag():
    flag = lambda cap: h4.signal_row(_gvr(cap=cap), F10K, _cf3())["cap_floor_ok"]
    assert flag(49_999_999) is False and flag(50_000_000) is True and flag(None) is None


# ---------------------------------------------------------------- cohortes, analyse, decision (synthetique)

from datetime import timedelta  # noqa: E402

from value_machine.backtest import h3  # noqa: E402
from value_machine.providers.prices.pit import Bar  # noqa: E402


def _world4(n=120, signal_works=True, years=h4.YEARS):
    """n titres ; rendement 1 an croissant avec P si ``signal_works`` (sinon decroissant)."""
    bars, by_year = {}, {}
    start = date(2016, 1, 1)
    days = sorted({start + timedelta(days=i) for i in range(0, (date(2026, 5, 31) - start).days, 7)}
                  | {date(y, 4, 30) for y in range(2016, 2027)})
    for i in range(n):
        price, out = 100.0, []
        for d in days:
            k = (i if signal_works else n - i) + 15 * ((i * 7 + d.year) % 5)
            price *= (1 + k / (n * 200)) ** (1 / 4)
            out.append(Bar(d, price))
        bars[f"S{i:03d}"] = out
    for y in years:
        t = h3.formation_date(y)
        by_year[y] = {}
        for i in range(n):
            sym = f"S{i:03d}"
            by_year[y][sym] = {"symbol": sym, "price_day": t.isoformat(), "guard": None, "reasons": {},
                               "cap": 1e8 + i, "cap_floor_ok": True, "P": i / n, "V1": i / n + 0.1,
                               "V2": (i % 11) / 11, "EY": (i % 7) / 7, "BM": ((i * 37) % n) / n,
                               "defensive": True if i % 4 == 0 else (None if i % 4 == 1 else False),
                               "net_net": i < 10}
        by_year[y]["ERR"] = {"error": "XbrlError: x"}
        by_year[y]["NOP"] = None
    return by_year, bars


def test_analyze_reaches_when_P_works():
    by_year, bars = _world4()
    res = h4.analyze(by_year, bars)
    c = res["cohorts"][1][0]
    assert c["n"] == 120 and c["valid"] and c["universe"] == 122
    assert c["excluded"] == {"error:XbrlError": 1, "no_row": 1}
    assert 0.5 < c["ic"]["P"] < 1.0 and c["n_V1"] == 120 and c["ic"]["V1"] > 0.5
    assert len(c["top_P"]) == 24 and c["top_P"][0] == "S119"
    assert res["valid_1y"] == 10 and res["criteria"] == {"a": True, "b": True}
    assert (res["verdict"], res["exit"]) == ("ATTEINT", 0)
    assert set(res["tests"]) == {"P", "V1", "V2"} and all("p_holm" in t for t in res["tests"].values())
    assert set(res["paired"]) == {"P-EY", "P-BM"} and set(res["reference_ic"]) == {"EY", "BM"}
    pf = res["portfolios"]
    assert pf["top_P"]["cumulative"] > pf["universe"]["cumulative"] > 0
    assert res["label"] == h4.LABEL and len(res["cohorts"][3]) == 3 and len(res["cohorts"][5]) == 2
    assert set(res["ic_3y"]) == {"P", "V1", "V2", "EY", "BM"} and set(res["size"]) == {"small", "large"}


def test_analyze_not_reached_when_P_inverted():
    by_year, bars = _world4(signal_works=False)
    res = h4.analyze(by_year, bars)
    assert res["cohorts"][1][0]["ic"]["P"] < -0.5
    assert (res["verdict"], res["exit"]) == ("NON ATTEINT", 1) and not res["criteria"]["a"]


def test_analyze_not_evaluable_under_8_valid():
    by_year, bars = _world4(years=h4.YEARS[:7])
    res = h4.analyze(by_year, bars)
    assert res["valid_1y"] == 7 and (res["verdict"], res["exit"]) == ("NON EVALUABLE", 3)
    assert "portfolios" not in res
    by_year, bars = _world4(years=h4.YEARS[:8])
    assert h4.analyze(by_year, bars)["valid_1y"] == 8


def test_decide_boundaries():
    ok = {"mean": 0.05, "p": 0.01}
    t = lambda p, ph: {"P": {"mean": 0.03, "p": p, "p_holm": ph}}
    assert h4.decide(t(0.001, 0.003), {"P-EY": ok, "P-BM": ok}, 7)[:2] == ("NON EVALUABLE", 3)
    assert h4.decide(t(0.001, 0.003), {"P-EY": ok, "P-BM": ok}, 8)[:2] == ("ATTEINT", 0)
    assert h4.decide(t(0.03, 0.06), {"P-EY": ok, "P-BM": ok}, 10) == ("NON ATTEINT", 1, {"a": False, "b": True})
    assert h4.decide(t(0.001, 0.003), {"P-EY": ok, "P-BM": {"mean": 0.02, "p": 0.051}}, 10)[2] == {"a": True, "b": False}


def test_exclusion_order_and_cap_floor():
    base = {"guard": None, "cap": 1e8, "cap_floor_ok": True, "P": 1.0, "EY": 1.0, "BM": 1.0, "reasons": {}}
    assert h4.exclusion(None) == "no_row"
    assert h4.exclusion({"error": "XbrlError: boom"}) == "error:XbrlError"
    assert h4.exclusion(base) is None
    # garde avant plancher, plancher avant signal manquant
    both = dict(base, guard="symbol_reuse_guard", cap=49e6, cap_floor_ok=False, P=None)
    assert h4.exclusion(both) == "symbol_reuse_guard"
    assert h4.exclusion(dict(base, cap=49e6, cap_floor_ok=False, P=None)) == "cap_below_50m"
    assert h4.exclusion(dict(base, cap=None, cap_floor_ok=None, P=None)) == "missing_cap"
    assert h4.exclusion(dict(base, cap=50e6, cap_floor_ok=True)) is None        # borne incluse
    assert h4.exclusion(dict(base, P=None, EY=None, reasons={"P": "non_consecutive"})) == "P:non_consecutive"
    assert h4.exclusion(dict(base, EY=None, BM=None, reasons={"EY": "x"})) == "EY:x"
    assert h4.exclusion(dict(base, BM=None)) == "BM:missing"
    assert h4.exclusion(dict(base, cap_floor_ok=None)) == "cap_below_50m"      # echec ferme
    # chaine complete : signal_row (drapeau, borne incluse) puis exclusion
    at = h4.signal_row(_gvr(cap=50_000_000), F10K, _cf3())
    below = h4.signal_row(_gvr(cap=49_999_999), F10K, _cf3())
    assert at["guard"] is None and below["guard"] is None
    assert h4.exclusion(at) != "cap_below_50m"
    assert h4.exclusion(below) == "cap_below_50m"


def test_cohort_excludes_below_floor():
    by_year, bars = _world4(n=5, years=(2016,))
    rows = by_year[2016]
    rows["S000"] = dict(rows["S000"], cap=49e6, cap_floor_ok=False)
    c = h4.cohort(rows, bars, 2016, 1)
    assert c["n"] == 4 and c["excluded"]["cap_below_50m"] == 1 and "S000" not in c["members"]


def test_v_signals_omitted_under_30():
    by_year, bars = _world4(n=60, years=(2016,))
    rows = by_year[2016]
    for i in range(60):
        rows[f"S{i:03d}"] = dict(rows[f"S{i:03d}"], V1=(i / 60 if i < 29 else None),
                                 V2=(i / 60 if i < 30 else None))
    c = h4.cohort(rows, bars, 2016, 1)
    assert c["n_V1"] == 29 and c["ic"]["V1"] is None
    assert c["n_V2"] == 30 and c["ic"]["V2"] is not None
    assert c["ic"]["P"] is not None


def _gworld():
    """Cohorte 2016 de 8 titres : plancher, garde, None, True, False, hors intersection, sans rendement."""
    by_year, bars = _world4(n=8, years=(2016,))
    rows = by_year[2016]
    rows["S000"] = dict(rows["S000"], defensive=True, net_net=True)
    rows["S001"] = dict(rows["S001"], defensive=True, net_net=None)
    rows["S002"] = dict(rows["S002"], defensive=None, net_net=False)
    rows["S003"] = dict(rows["S003"], defensive=False, net_net=True)
    rows["S004"] = dict(rows["S004"], defensive=True, net_net=True, cap=49e6, cap_floor_ok=False)
    rows["S005"] = dict(rows["S005"], defensive=True, net_net=True, guard="symbol_reuse_guard")
    rows["S006"] = dict(rows["S006"], defensive=True, net_net=True, P=None, reasons={"P": "x"})
    rows["S007"] = dict(rows["S007"], defensive=True, net_net=True)
    del bars["S007"]                                              # pas de rendement
    rows.pop("ERR"), rows.pop("NOP")
    return rows, bars


def test_graham_portfolio_counts():
    rows, bars = _gworld()
    c = h4.cohort(rows, bars, 2016, 1)
    g = c["graham"]
    ret = {s: h3.forward_return(bars[s], date.fromisoformat(rows[s]["price_day"]), h3.horizon_end(2016, 1))["r"]
           for s in bars}
    d, nn = g["defensive"], g["net_net"]
    assert d["n"] == 3 and d["n_unevaluable"] == 1 and d["members"] == ["S000", "S001", "S006"]
    assert d["mean_r"] == pytest.approx((ret["S000"] + ret["S001"] + ret["S006"]) / 3)
    assert nn["n"] == 3 and nn["n_unevaluable"] == 1 and nn["members"] == ["S000", "S003", "S006"]
    assert nn["mean_r"] == pytest.approx((ret["S000"] + ret["S003"] + ret["S006"]) / 3)
    inter = ["S000", "S001", "S002", "S003"]
    assert c["members"] == inter and not c["valid"]
    assert g["mean_r_intersection"] == pytest.approx(sum(ret[s] for s in inter) / 4)
    assert g["valid"] is False and g["year"] == 2016
    only = {"S004": rows["S004"], "S005": rows["S005"]}
    g2 = h4.cohort(only, bars, 2016, 1)["graham"]
    assert g2["defensive"]["n"] == 0 and g2["defensive"]["mean_r"] is None and g2["mean_r_intersection"] is None


def test_graham_reported_even_when_not_evaluable():
    by_year, bars = _world4(years=h4.YEARS[:7])
    res = h4.analyze(by_year, bars)
    assert res["exit"] == 3 and len(res["graham"]) == 10
    assert [g["year"] for g in res["graham"]] == list(h4.YEARS)
    assert res["graham"][0]["defensive"]["n"] == 30 and res["graham"][0]["defensive"]["n_unevaluable"] == 30
    assert res["graham"][9]["defensive"]["n"] == 0 and res["graham"][9]["defensive"]["mean_r"] is None
    assert res["graham"][9]["valid"] is False and res["graham"][0]["valid"] is True


def test_graham_candidate_needs_floor_flag_true():
    rows, bars = _gworld()
    only = {"S000": rows["S000"], "S001": dict(rows["S001"], cap_floor_ok=None)}
    g = h4.cohort(only, bars, 2016, 1)["graham"]
    assert g["defensive"]["members"] == ["S000"] and g["n_candidates"] == 1


def test_cohort_validity_boundary_100():
    for n, ok in ((99, False), (100, True)):
        by_year, bars = _world4(n=n, years=(2016,))
        c = h4.cohort(by_year[2016], bars, 2016, 1)
        assert c["n"] == n and c["valid"] is ok and c["graham"]["valid"] is ok


def test_decide_alpha_is_strict():
    ok = {"mean": 0.05, "p": 0.01}
    at = lambda ph: {"P": {"mean": 0.03, "p": 0.01, "p_holm": ph}}
    assert h4.decide(at(0.05), {"P-EY": ok, "P-BM": ok}, 10)[:3] == ("NON ATTEINT", 1, {"a": False, "b": True})
    assert h4.decide(at(0.049), {"P-EY": ok, "P-BM": ok}, 10)[1] == 0
    edge = {"mean": 0.05, "p": 0.05}
    assert h4.decide(at(0.01), {"P-EY": ok, "P-BM": edge}, 10)[:3] == ("NON ATTEINT", 1, {"a": True, "b": False})


def test_defensive_pb_high_and_pe_unavailable_reasons():
    rows = [_grow(y) for y in range(2015, 2025)]
    last = rows[-1]
    d = h4._defensive(rows, last, None, 2.5, 2.5, "non_positive_earnings", None)
    assert d["pe"] is False and d["pb_or_pe_x_pb"] is False       # BPA <= 0 : echec aussi sur P/B x P/E
    d = h4._defensive(rows, last, None, 2.5, 2.5, "missing_price", None)
    assert d["pe"] is None and d["pb_or_pe_x_pb"] is None         # entree manquante : inconnu
    d = h4._defensive(rows, last, None, 1.0, 2.5, "non_positive_earnings", None)
    assert d["pb_or_pe_x_pb"] is True                             # pb <= 1.5 : critere passe
