"""Outils chiffres du serveur MCP : vm_company, vm_financials, vm_valuation (+ fit, profil SEC)."""
from __future__ import annotations

import json
import re
from datetime import date

import pytest
from mcp_helpers import call, err_payload
from test_financials_10y import _cf

from value_machine import pipeline
from value_machine.mcp import serialize
from value_machine.mcp import tools_numbers as tn
from value_machine.mcp.serialize import MAX_RESPONSE_CHARS, fit
from value_machine.mcp.tools_numbers import CONCISE_FIELDS, DISCLAIMER, mos
from value_machine.providers.fred import service as fred
from value_machine.providers.sec_edgar import instance, parsers, service
from value_machine.quant import buffett_metrics as bm
from value_machine.quant import financials_10y as f10
from value_machine.quant import parser_xbrl as px

_GOOGL_SUBMISSIONS = {
    "cik": 1652044,
    "name": "Alphabet Inc.",
    "tickers": ["GOOGL", "GOOG"],
    "sic": "7370",
    "sic_description": "Services-Computer Programming, Data Processing, Etc.",
    "exchanges": ["Nasdaq", "Nasdaq"],
    "fiscal_year_end": "1231",
    "filings": [
        {"accession": "0001652044-26-000010", "form": "10-Q", "filing_date": "2026-04-25",
         "report_date": "2026-03-31"},
        {"accession": "0001652044-26-000002", "form": "10-K", "filing_date": "2026-02-04",
         "report_date": "2025-12-31"},
        {"accession": "0001652044-25-000014", "form": "10-K", "filing_date": "2025-02-05",
         "report_date": "2024-12-31"},
    ],
    "older_filings_available": True,
    "older_files": [],
}


@pytest.fixture
def googl_submissions(monkeypatch, googl_offline):
    seen = []

    async def subs(cik_padded):
        seen.append(cik_padded)
        return _GOOGL_SUBMISSIONS
    monkeypatch.setattr(service, "_submissions", subs)
    return seen


@pytest.fixture
def price_bars(monkeypatch):
    """Cours Alpaca du controle de split du mode price. ``price_bars(serie)`` pose la serie (ou une
    exception a lever) ; sans appel, serie sans split qui couvre [depot des actions - 10 j, T]."""
    from value_machine.providers.prices import alpaca, pit
    state: dict = {"series": None}

    async def fetch(symbol, start, end):
        series = state["series"]
        if isinstance(series, BaseException):
            raise series
        return [pit.Bar(start, 100.0), pit.Bar(end, 100.0)] if series is None else list(series)

    def setter(series):
        state["series"] = series
    monkeypatch.setattr(alpaca, "fetch_bars", fetch)
    return setter


@pytest.fixture
def unknown_tickers(monkeypatch):
    async def ticker_map():
        return {"GOOGL": {"cik": 1652044, "name": "Alphabet Inc."}}
    monkeypatch.setattr(service, "_ticker_map", ticker_map)


@pytest.fixture
def dgs10(monkeypatch):
    async def obs(series, t):
        return (4.0, date(2025, 6, 27))
    monkeypatch.setattr(fred, "observation_before", obs)


# ------------------------------------------------------------------ profil SEC

def test_parse_submissions_keeps_exchanges_and_fiscal_year_end(fixture_nvda_full):
    parsed = parsers.parse_submissions(fixture_nvda_full)
    assert parsed["exchanges"] == ["Nasdaq"] and parsed["fiscal_year_end"] == "0131"


@pytest.fixture
def fixture_nvda_full():
    import gzip
    from pathlib import Path
    path = Path(__file__).parent / "providers" / "sec_edgar" / "fixtures" / "submissions_nvda_full.json.gz"
    return gzip.decompress(path.read_bytes()).decode("utf-8")


async def test_company_profile_one_submissions_read(googl_submissions):
    p = await service.company_profile("googl")
    assert googl_submissions == ["0001652044"]
    assert p == {
        "ticker": "GOOGL", "cik": 1652044, "name": "Alphabet Inc.", "sic": "7370",
        "sic_description": "Services-Computer Programming, Data Processing, Etc.",
        "exchanges": ["Nasdaq", "Nasdaq"], "fiscal_year_end": "1231",
        "last_10k": {"accession": "0001652044-26-000002", "filed": "2026-02-04", "report_date": "2025-12-31"},
        "last_10k_reason": None,
        "last_annual_filing": {"form": "10-K", "accession": "0001652044-26-000002", "filed": "2026-02-04",
                               "report_date": "2025-12-31"},
        "last_annual_filing_reason": None,
    }


async def test_company_profile_without_10k_says_why(monkeypatch, googl_offline):
    async def subs(cik_padded):
        return {**_GOOGL_SUBMISSIONS, "filings": [{"accession": "a", "form": "20-F", "filing_date": "2026-01-01"}]}
    monkeypatch.setattr(service, "_submissions", subs)
    p = await service.company_profile("GOOGL")
    assert p["last_10k"] is None and p["last_10k_reason"] == "no_10k_in_recent_filings"
    assert p["last_annual_filing"]["form"] == "20-F" and p["last_annual_filing_reason"] is None


@pytest.mark.parametrize("filings, form, reason", [
    ([("40-F", "2024-02-01"), ("10-K", "2026-02-01")], "10-K", None),
    ([("10-KT", "2026-02-01"), ("20-F", "2024-02-01")], "10-KT", None),
    ([("10-Q", "2026-05-01"), ("6-K", "2026-04-01"), ("10-K/A", "2026-03-01")], None, "no_annual_report_in_recent_filings"),
])
async def test_company_profile_latest_annual_report(monkeypatch, googl_offline, filings, form, reason):
    async def subs(cik_padded):
        return {**_GOOGL_SUBMISSIONS,
                "filings": [{"accession": f, "form": f, "filing_date": d} for f, d in filings]}
    monkeypatch.setattr(service, "_submissions", subs)
    p = await service.company_profile("GOOGL")
    assert (p["last_annual_filing"] or {}).get("form") == form and p["last_annual_filing_reason"] == reason


async def test_company_profile(googl_submissions):
    r = (await call("vm_company", {"ticker": "googl"})).structured_content
    assert r["ticker"] == "GOOGL" and r["cik"] == 1652044 and r["last_10k"]["accession"]


# ------------------------------------------------------------------ vm_financials

async def test_financials_concise_is_small(googl_offline):
    r = await call("vm_financials", {"ticker": "GOOGL", "as_of": "2025-06-30"})
    assert not r.is_error
    s = r.structured_content
    assert len(s["rows"]) == 10 and set(s["rows"][0]) <= {"fiscal_year_end", "original_filing_date", "debt_components", "debt_method", "debt_note", "debt_leases_inside", "sbc_method",
                                                      "dividends_paid_reason", "buybacks_reason",
                                                      "revenue_method", "excess_cash_reason", "revenue_doubtful", "securities_method", "securities_note", "shares_method", "diluted_shares_latest_basis_reason", "capex_method", "capex_note", "capex_reason", "debt_reason",
                                                      "total_assets_reason", "retained_earnings_reason",
                                                      "gross_profit_reason", "ebit_reason", "nopat_reason", "net_income_reason",
                                                      "ocf_reason", "sbc_reason", "equity_reason", "interest_expense_reason", *CONCISE_FIELDS}
    assert set(s["rows"][0]) >= {"fiscal_year_end", "original_filing_date", "revenue"}
    assert {"ticker", "name", "cik", "buffett", "flags", "source"} <= set(s)
    assert s["cik"] == 1652044
    assert s["source"] == "https://data.sec.gov/api/xbrl/companyfacts/CIK0001652044.json"
    assert s["rows"][-1]["original_filing_date"] <= "2025-06-30"
    assert len(json.dumps(s)) < MAX_RESPONSE_CHARS


async def test_financials_concise_rows_expose_debt_components_and_method(googl_offline):
    s = (await call("vm_financials", {"ticker": "GOOGL", "as_of": "2025-06-30"})).structured_content
    withdebt = [r for r in s["rows"] if r["debt"] is not None]
    assert withdebt
    for r in withdebt:
        assert r["debt_method"] and r["debt_components"]
        assert sum(r["debt_components"].values()) == pytest.approx(r["debt"])
    assert any("FinanceLeaseLiability" in r["debt_components"] for r in withdebt)


async def test_financials_expose_debt_note_in_both_forms(googl_offline):
    for fmt in ("concise", "detailed"):
        s = (await call("vm_financials", {"ticker": "GOOGL", "as_of": "2025-06-30", "years": 3,
                                          "response_format": fmt})).structured_content
        assert all("debt_note" in r and r["debt_note"] is None for r in s["rows"]), fmt
        assert all("debt_leases_inside" in r for r in s["rows"]), fmt


async def test_financials_detailed_is_whole_report(googl_offline):
    s = (await call("vm_financials", {"ticker": "GOOGL", "as_of": "2025-06-30", "years": 5,
                                      "response_format": "detailed"})).structured_content
    assert len(s["rows"]) == 5 and "sources" in s["rows"][0] and "filings_pages_read" in s
    assert s["source"].endswith("CIK0001652044.json") and "truncated" not in s


async def test_detailed_financials_omit_history(googl_offline):
    s = (await call("vm_financials", {"ticker": "GOOGL", "as_of": "2025-06-30", "years": 5,
                                      "response_format": "detailed"})).structured_content
    assert "history" not in s and len(s["rows"]) == 5


async def test_financials_short_window_reports_years_returned_and_note(googl_offline):
    for fmt in ("concise", "detailed"):
        s = (await call("vm_financials", {"ticker": "GOOGL", "as_of": "2016-06-30", "years": 10,
                                          "response_format": fmt})).structured_content
        assert s["years_requested"] == 10 and s["years_returned"] == 3 == len(s["rows"])
        assert s["years_note"] == ("only 3 fiscal years could be read from SEC XBRL data "
                                   "on or before 2016-06-30")


def test_years_note_grammar_and_as_of_clause():
    from value_machine.mcp.tools_numbers import years_note
    assert years_note(1, None) == "only 1 fiscal year could be read from SEC XBRL data"
    assert years_note(3, None) == "only 3 fiscal years could be read from SEC XBRL data"
    assert years_note(1, date(2016, 6, 30)) == ("only 1 fiscal year could be read from SEC XBRL "
                                                "data on or before 2016-06-30")
    assert years_note(3, date(2016, 6, 30)) == ("only 3 fiscal years could be read from SEC XBRL "
                                                "data on or before 2016-06-30")
    assert years_note(0, None) == "only 0 fiscal years could be read from SEC XBRL data"


@pytest.mark.parametrize("fmt", ["concise", "detailed"])
async def test_financials_full_window_has_no_years_note(googl_offline, fmt):
    s = (await call("vm_financials", {"ticker": "GOOGL", "as_of": "2025-06-30", "years": 5,
                                      "response_format": fmt})).structured_content
    assert s["years_requested"] == 5 and s["years_returned"] == 5
    assert "years_note" not in s


def test_concise_fields_are_used_by_metrics():
    # 0.1.8 : + total_assets, retained_earnings, gross_profit (entrees des scores)
    assert 10 <= len(CONCISE_FIELDS) <= 18      # S32.8 : + interest_expense
    assert {"revenue", "ocf", "capex", "sbc", "net_income", "equity", "debt"} <= set(CONCISE_FIELDS)


async def test_financials_bad_date_is_invalid_params():
    r = await call("vm_financials", {"ticker": "GOOGL", "as_of": "30/06/2025"})
    assert r.is_error and err_payload(r)["error"]["code"] == "INVALID_PARAMS"


@pytest.mark.parametrize("as_of", ["20250630", "2025-6-30", "2025-02-30"])
async def test_financials_non_iso_dates_are_invalid_params(as_of):
    r = await call("vm_financials", {"ticker": "GOOGL", "as_of": as_of})
    assert r.is_error and err_payload(r)["error"]["code"] == "INVALID_PARAMS"


@pytest.mark.parametrize("years", [2, 16])
async def test_financials_years_out_of_bounds_is_invalid_params(years):
    r = await call("vm_financials", {"ticker": "GOOGL", "years": years})
    assert r.is_error and err_payload(r)["error"]["code"] == "INVALID_PARAMS"


async def test_financials_bad_format_is_invalid_params():
    r = await call("vm_financials", {"ticker": "GOOGL", "response_format": "full"})
    assert r.is_error and err_payload(r)["error"]["code"] == "INVALID_PARAMS"


async def test_valuation_bad_date_is_invalid_params():
    r = await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025/06/30"})
    assert r.is_error and err_payload(r)["error"]["code"] == "INVALID_PARAMS"


# ------------------------------------------------------------------ ticker inconnu

async def test_unknown_ticker_is_tool_error(unknown_tickers):
    # resolve_ticker leve UNKNOWN_TICKER ; les trois outils renvoient is_error avec ce code
    for tool in ("vm_company", "vm_financials", "vm_valuation"):
        r = await call(tool, {"ticker": "ZZZZQ"})
        assert r.is_error and err_payload(r)["error"]["code"] == "UNKNOWN_TICKER"
        assert "ZZZZQ" in err_payload(r)["error"]["message"]


# ------------------------------------------------------------------ vm_valuation

async def test_valuation_without_price_keys(googl_offline, dgs10, monkeypatch):
    for n in ("ALPACA_API_KEY", "ALPACA_SECRET_KEY"):
        monkeypatch.delenv(n, raising=False)
    r = await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30"})
    assert not r.is_error
    s = r.structured_content
    assert s["market_cap"] is None and s["market_cap_reason"] == "missing_price_credentials"
    assert s["epv"]["equity"] is not None and s["margin_of_safety"] is None
    assert s["margin_of_safety_reason"] == "missing_market_cap"
    assert s["oe_yield"]["value"] is None and s["implied_growth"]["value"] is None
    assert s["t"] == "2025-06-30" and s["dgs10"] == {"value": 4.0, "date": "2025-06-27"}
    assert s["rf"] == pytest.approx(0.04) and s["disclaimer"] == DISCLAIMER
    assert {"price_day", "raw_close", "shares", "oe0"} <= set(s)
    d = s["epv_detail"]
    assert d["reason"] is None and d["nopat"] / d["discount_rate"] == pytest.approx(s["epv"]["operations"])
    json.dumps(s, allow_nan=False)


async def test_valuation_with_prices_computes_margin(googl_offline, dgs10, monkeypatch):
    from value_machine.providers.prices import alpaca, pit

    async def bars(symbol, start, end):
        return [pit.Bar(date(2025, 6, 27), 175.0)]
    monkeypatch.setattr(alpaca, "fetch_bars", bars)
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30"})).structured_content
    assert s["market_cap"] is not None and s["market_cap_reason"] is None
    expected, reason = mos(s["market_cap"], s["epv"]["equity"])
    assert reason is None and s["margin_of_safety"] == pytest.approx(expected)
    assert s["margin_of_safety_reason"] is None


async def test_valuation_user_market_cap_skips_alpaca(googl_offline, dgs10, monkeypatch):
    from value_machine.providers.prices import alpaca

    async def forbidden(*a, **k):
        raise AssertionError("Alpaca must not be called when market_cap is given")
    monkeypatch.setattr(alpaca, "fetch_bars", forbidden)
    r = await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30", "market_cap": 2.0e12})
    assert not r.is_error
    s = r.structured_content
    assert s["market_cap"] == 2.0e12 and s["market_cap_source"] == "user_market_cap"
    assert s["market_cap_reason"] is None and s["market_cap_hint"] is None
    assert s["price_day"] is None and s["raw_close"] is None
    assert s["oe_yield"]["value"] is not None and s["implied_growth"]["value"] is not None
    expected, _ = mos(2.0e12, s["epv"]["equity"])
    assert s["margin_of_safety"] == pytest.approx(expected)
    assert {"shares_filed", "warnings"} <= set(s)
    json.dumps(s, allow_nan=False)


async def test_valuation_user_price_reports_shares_filed(googl_offline, dgs10, price_bars, monkeypatch):
    import dataclasses
    from datetime import timedelta

    from value_machine import pipeline
    from value_machine.quant import parser_xbrl as px

    base = await pipeline.company_facts("0001652044")
    s0 = (await pipeline.company_report("GOOGL", as_of=date(2025, 6, 30))).rows[-1].shares.value
    filed = date(2025, 4, 25)
    dei = px.Fact("EntityCommonStockSharesOutstanding", "shares", s0, None, filed - timedelta(days=5),
                  filed, "10-Q", "acc-q1", None, None)
    cf = dataclasses.replace(base, facts={**base.facts, ("dei", dei.tag): {"shares": (dei,)}})

    async def facts(cik):
        return cf
    monkeypatch.setattr(pipeline, "company_facts", facts)
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30", "price": 170.0})).structured_content
    assert s["market_cap_source"] == "user_price" and s["cover_shares_filed"] == "2025-04-25"
    assert s["market_cap"] == pytest.approx(170.0 * s0) and s["shares_basis"] == "diluted_last_10k"
    assert s["cover_shares"] == pytest.approx(s0) and s["shares"] == pytest.approx(s0)
    assert s["split_factor"] == 1.0 and s["warnings"] == []


async def test_valuation_user_price_split_is_refused(googl_offline, dgs10, price_bars):
    from value_machine.providers.prices import pit

    price_bars([pit.Bar(date(2025, 2, 1), 1700.0), pit.Bar(date(2025, 6, 10), 170.0, split_ratio=10.0),
                pit.Bar(date(2025, 6, 27), 171.0)])
    r = await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30", "price": 170.0})
    assert not r.is_error
    s = r.structured_content
    assert s["market_cap"] is None and s["market_cap_reason"] == "split_since_last_10k"
    assert s["market_cap_hint"] and "market_cap" in s["market_cap_hint"]
    assert s["split_factor"] == 10.0 and s["market_cap_source"] == "user_price"
    assert s["margin_of_safety"] is None and s["margin_of_safety_reason"] == "missing_market_cap"
    json.dumps(s, allow_nan=False)


async def test_valuation_user_price_without_keys_warns_split_unchecked(googl_offline, dgs10, price_bars):
    from value_machine.providers.prices import alpaca
    price_bars(alpaca.PriceAuthError("no keys"))
    r = await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30", "price": 170.0})
    assert not r.is_error
    s = r.structured_content
    assert s["market_cap"] == pytest.approx(170.0 * s["shares"]) and s["market_cap_reason"] is None
    assert s["split_factor"] is None
    assert s["warnings"] == ["share_count_unchecked", "split_unchecked"]


async def test_valuation_market_cap_mode_has_null_split_factor(googl_offline, dgs10):
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30",
                                     "market_cap": 2.0e12})).structured_content
    assert s["split_factor"] is None


async def test_valuation_both_values_invalid(googl_offline, dgs10):
    r = await call("vm_valuation", {"ticker": "GOOGL", "market_cap": 1.0e12, "price": 100.0})
    assert r.is_error and err_payload(r)["error"]["code"] == "INVALID_PARAMS"
    assert "market_cap" in err_payload(r)["error"]["message"]


@pytest.mark.parametrize("name", ["market_cap", "price"])
# JSON n'a ni NaN ni Infinity : un float nan/inf part en null sur le transport. Ce qui atteint
# l'outil, ce sont les chaines que pydantic convertit en float ("nan", "inf"...). Les floats
# eux-memes sont couverts au niveau pipeline (test_valuation_invalid_user_value_raises).
@pytest.mark.parametrize("value", [0, -1, "nan", "inf", "-inf"])
async def test_valuation_non_positive_value_invalid(googl_offline, dgs10, name, value):
    r = await call("vm_valuation", {"ticker": "GOOGL", name: value})
    assert r.is_error and err_payload(r)["error"]["code"] == "INVALID_PARAMS"


def _with_sic(monkeypatch, sic):
    async def subs(cik_padded):
        return {**_GOOGL_SUBMISSIONS, "sic": sic}
    monkeypatch.setattr(service, "_submissions", subs)


@pytest.mark.parametrize(("sic", "expected"), [
    # 0.1.23, S31.2 : l'avertissement de la famille ; les faits de GOOGL ne portent aucun tag de banque, d'assureur ni de BDC
    ("6022", ["financial_other"]), ("6000", ["financial_other"]),
    ("6799", ["financial_other"]), ("6800", []), ("5999", []),
    ("3571", []), (None, ["sector_unknown"]), ("", ["sector_unknown"]), ("n/a", ["sector_unknown"]),
])
async def test_financial_sector_warning(googl_offline, dgs10, monkeypatch, sic, expected):
    from value_machine.providers.prices import alpaca

    async def no_keys(*a, **k):
        raise alpaca.PriceAuthError("no keys")
    monkeypatch.setattr(alpaca, "fetch_bars", no_keys)
    _with_sic(monkeypatch, sic)
    base = {"ticker": "GOOGL", "as_of": "2025-06-30"}
    for args in ({**base, "years": 5}, {**base, "years": 5, "response_format": "detailed"}):
        s = (await call("vm_financials", args)).structured_content
        assert s["warnings"] == expected
    s = (await call("vm_valuation", base)).structured_content
    assert s["warnings"] == expected


async def test_sic_lookup_failure_degrades_to_sector_unknown(googl_offline, dgs10, monkeypatch, caplog):
    import logging

    from value_machine.providers.prices import alpaca
    from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode

    async def no_keys(*a, **k):
        raise alpaca.PriceAuthError("no keys")

    async def boom(cik_padded):
        raise EdgarError(ErrorCode.UPSTREAM_ERROR, "submissions unavailable")
    monkeypatch.setattr(alpaca, "fetch_bars", no_keys)
    monkeypatch.setattr(service, "_submissions", boom)
    base = {"ticker": "GOOGL", "as_of": "2025-06-30"}
    with caplog.at_level(logging.WARNING, logger="value_machine.mcp"):
        for tool, args in (("vm_financials", {**base, "years": 5}),
                           ("vm_financials", {**base, "years": 5, "response_format": "detailed"}),
                           ("vm_valuation", base)):
            r = await call(tool, args)
            assert not r.is_error and r.structured_content["warnings"][0] == "sector_unknown"
            if tool == "vm_valuation":
                assert r.structured_content["epv"]["operations"] is not None      # aucun chiffre ne change
    assert "submissions unavailable" in caplog.text


async def test_valuation_shows_its_assumptions_and_inputs(googl_offline, dgs10, monkeypatch):
    from value_machine.providers.prices import alpaca
    from value_machine.quant import valuation as val

    async def no_keys(*a, **k):
        raise alpaca.PriceAuthError("no keys")
    monkeypatch.setattr(alpaca, "fetch_bars", no_keys)
    base = {"ticker": "GOOGL", "as_of": "2025-06-30"}
    s = (await call("vm_valuation", base)).structured_content
    assert s["assumptions"] == {
        "hurdle_rate": val.HURDLE, "terminal_growth": val.TERMINAL_GROWTH, "horizon_years": val.HORIZON_YEARS,
        "epv_premium": val.EPV_PREMIUM, "epv_discount_rate": val.wacc_epv(s["rf"]), "rf_floor": val.RF_FLOOR}
    f = (await call("vm_financials", {**base, "years": 3})).structured_content["rows"][-1]
    i = s["inputs"]
    assert set(i) == {"fiscal_year_end", "accession", "filed", "excess_cash", "debt", "debt_accession",
                      "debt_as_of", "debt_older_than_latest_10q",
                      "debt_older_than_latest_10q_reason"}
    assert (i["fiscal_year_end"], i["filed"]) == (f["fiscal_year_end"], f["original_filing_date"])
    assert i["debt"] == f["debt"] and i["excess_cash"] == f["excess_cash"] and i["debt"] is not None
    assert i["accession"] and i["debt_accession"]


async def test_valuation_ttm_check_compares_the_ttm_with_the_fiscal_year(googl_offline, dgs10):
    base = {"ticker": "GOOGL", "as_of": "2025-06-30"}
    s = (await call("vm_valuation", {**base, "market_cap": 2.0e12})).structured_content
    f = (await call("vm_financials", {**base, "years": 3})).structured_content
    row, ttm = f["rows"][-1], f["quarterly"]["ttm"]
    c = s["ttm_check"]
    assert list(c) == ["fcf_ttm", "fcf_fiscal_year", "period_end", "differs", "reason",
                       "sbc_ttm", "sbc_ttm_method", "fcf_after_sbc_ttm"]
    assert c["fcf_ttm"] == ttm["fcf"] and c["period_end"] == ttm["period_end"] == "2025-03-31"
    assert c["fcf_fiscal_year"] == row["ocf"] - row["capex"]
    assert (c["differs"], c["reason"]) == (False, None) and "ttm_differs_from_fiscal_year" not in s["warnings"]


async def test_valuation_ttm_warning_comes_after_capex_surge(googl_offline, dgs10, monkeypatch):
    from value_machine.mcp import tools_numbers as tn
    monkeypatch.setattr(tn, "capex_warnings", lambda flags: ["capex_surge"])
    monkeypatch.setattr(tn, "ttm_check_payload", lambda *a: {"differs": True})
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30", "market_cap": 2.0e12})).structured_content
    assert s["warnings"] == ["capex_surge", "ttm_differs_from_fiscal_year"]


async def test_valuation_shows_the_basis_of_the_cover_shares(googl_offline, dgs10, monkeypatch):
    from value_machine.providers.prices import alpaca
    from value_machine.quant import parser_xbrl as px

    async def no_keys(*a, **k):
        raise alpaca.PriceAuthError("no keys")
    monkeypatch.setattr(alpaca, "fetch_bars", no_keys)
    args = {"ticker": "GOOGL", "as_of": "2025-06-30", "price": 170.0}
    s = (await call("vm_valuation", args)).structured_content
    assert s["cover_shares_basis"] is None and s["cover_shares"] is None
    fact = px.Fact("EntityCommonStockSharesOutstanding", "shares", s["shares"], None, date(2025, 4, 20), date(2025, 4, 25),
                   "10-Q", "acc", None, None)
    monkeypatch.setattr(px, "latest_cover_shares", lambda cf, as_of: fact)
    s = (await call("vm_valuation", args)).structured_content
    assert s["cover_shares_basis"] == "cover_page" and s["cover_shares"] == s["shares"]


def test_financial_sic_range():
    from value_machine.mcp.tools_numbers import FINANCIAL_SIC
    assert FINANCIAL_SIC == range(6000, 6800)


async def test_no_alpaca_no_value_hint(googl_offline, dgs10, monkeypatch):
    for n in ("ALPACA_API_KEY", "ALPACA_SECRET_KEY"):
        monkeypatch.delenv(n, raising=False)
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30"})).structured_content
    assert s["market_cap_reason"] == "missing_price_credentials"
    assert s["market_cap_source"] == "none"
    assert "market_cap or price" in s["market_cap_hint"]


async def test_refused_alpaca_keys_hint(googl_offline, dgs10, monkeypatch):
    from value_machine.providers.prices import alpaca
    monkeypatch.setenv("ALPACA_API_KEY", "key-refused-2")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "secret-refused-2")

    async def refused(*a, **k):
        raise alpaca.PriceAuthError("Alpaca refused the credentials (HTTP 403)")
    monkeypatch.setattr(alpaca, "fetch_bars", refused)
    r = await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30"})
    assert not r.is_error
    s = r.structured_content
    assert s["market_cap"] is None and s["market_cap_reason"] == "price_credentials_refused"
    assert "refused" in s["market_cap_hint"] and "market_cap or price" in s["market_cap_hint"]
    assert "key-refused-2" not in json.dumps(s)


def test_margin_of_safety_math():
    assert mos(market_cap=60.0, epv_equity=100.0) == (pytest.approx(0.4), None)
    assert mos(None, 100.0) == (None, "missing_market_cap")
    assert mos(60.0, None) == (None, "missing_epv")
    assert mos(None, None) == (None, "missing_market_cap")
    assert mos(60.0, -5.0) == (None, "non_positive_epv")
    assert mos(60.0, 0.0) == (None, "non_positive_epv")


# ------------------------------------------------------------------ fit

def test_fit_returns_payload_when_small():
    p = {"a": 1}
    assert fit(p) is p


def test_fit_falls_back_to_concise_marked_truncated():
    big = {"rows": ["x" * 50] * 10}
    out = fit(big, concise=lambda: {"rows": []}, limit=100)
    assert out == {"rows": [], "truncated": True}


def test_fit_too_big_even_concise_is_explicit_invalid_params():
    from mcp.server.mcpserver.exceptions import ToolError
    with pytest.raises(ToolError) as exc:
        fit({"rows": ["x" * 500]}, concise=lambda: {"rows": ["y" * 500]}, limit=100)
    payload = json.loads(str(exc.value))
    assert payload["error"]["code"] == "INVALID_PARAMS" and "100" in payload["error"]["message"]
    assert payload["error"]["retryable"] is False
    assert "fewer years or the concise format" in payload["error"]["message"]


def test_fit_too_big_uses_the_tool_hint():
    from mcp.server.mcpserver.exceptions import ToolError
    with pytest.raises(ToolError) as exc:
        fit({"rows": ["x" * 500]}, limit=100, hint="narrow months.")
    message = json.loads(str(exc.value))["error"]["message"]
    assert message.endswith("narrow months.") and "years" not in message


def test_fit_too_big_without_concise_is_tool_error():
    from mcp.server.mcpserver.exceptions import ToolError
    with pytest.raises(ToolError):
        fit({"rows": ["x" * 500]}, limit=100)


def test_max_response_chars():
    assert serialize.MAX_RESPONSE_CHARS == 150_000


# ------------------------------------------------------------------ emetteur 20-F (us-gaap)

@pytest.fixture
def foreign_20f(monkeypatch, googl_offline):
    """Faits GOOGL deposes comme un 20-F : 10-K -> 20-F, aucun 10-Q (donc aucune page de garde
    d'un 10-K ou 10-Q pour le mode price)."""
    import gzip
    from pathlib import Path

    from value_machine import pipeline
    from value_machine.quant import parser_xbrl as px

    path = Path(__file__).parent / "fixtures" / "googl_companyfacts.json.gz"
    raw = json.loads(gzip.decompress(path.read_bytes()))
    forms = {"10-K": "20-F", "10-K/A": "20-F/A"}
    for taxonomy in raw["facts"].values():
        for concept in taxonomy.values():
            for unit, rows in concept["units"].items():
                concept["units"][unit] = [{**r, "form": forms[r["form"]]} for r in rows
                                          if r.get("form") in forms]

    async def facts(cik):
        return px.load_company_facts(raw)
    monkeypatch.setattr(pipeline, "company_facts", facts)


async def test_20f_issuer_financials(foreign_20f):
    r = await call("vm_financials", {"ticker": "GOOGL", "as_of": "2025-06-30", "years": 5})
    assert not r.is_error
    rows = r.structured_content["rows"]
    assert len(rows) == 5 and all(row["revenue"] is not None for row in rows)
    assert rows[-1]["original_filing_date"] <= "2025-06-30"


async def test_20f_issuer_price_mode_without_cover_is_unchecked(foreign_20f, dgs10, price_bars):
    # 0.1.4 (REGISTER) : sans page de garde, calcule sur les actions diluees, garde non faite
    r = await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30", "price": 180.0})
    assert not r.is_error
    s = r.structured_content
    assert s["market_cap"] == pytest.approx(180.0 * s["shares"]) and s["market_cap_reason"] is None
    assert s["market_cap_source"] == "user_price" and s["cover_shares"] is None
    assert "share_count_unchecked" in s["warnings"] and s["oe_yield"]["value"] is not None


# ------------------------------------------------------------------ prix implicite (#2)

_BELOW = "implied_price_below_listing_minimum"


def _with_exchanges(monkeypatch, exchanges):
    async def subs(cik_padded):
        return {**_GOOGL_SUBMISSIONS, "exchanges": exchanges}
    monkeypatch.setattr(service, "_submissions", subs)


async def _shares(googl_offline):
    from value_machine import pipeline
    return (await pipeline.company_report("GOOGL", as_of=date(2025, 6, 30))).rows[-1].shares.value


async def test_implied_price_below_one_dollar_warns_and_keeps_numbers(googl_offline, dgs10, monkeypatch):
    _with_exchanges(monkeypatch, ["Nasdaq"])
    s0 = await _shares(googl_offline)
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30", "market_cap": 1})).structured_content
    assert s["implied_price"] == pytest.approx(1 / s0)
    assert _BELOW in s["warnings"]
    assert s["market_cap"] == 1 and s["oe_yield"]["value"] is not None


async def test_implied_price_just_above_or_at_one_dollar_no_warning(googl_offline, dgs10, monkeypatch):
    _with_exchanges(monkeypatch, ["NYSE"])
    s0 = await _shares(googl_offline)
    for cap in (s0 * 1.01, s0 * 1.0):
        s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30",
                                         "market_cap": cap})).structured_content
        assert s["implied_price"] == pytest.approx(cap / s0)
        assert _BELOW not in s["warnings"]


async def test_implied_price_below_one_dollar_unlisted_exchange_no_warning(googl_offline, dgs10, monkeypatch):
    _with_exchanges(monkeypatch, ["OTC"])
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30", "market_cap": 1})).structured_content
    assert s["implied_price"] is not None and s["implied_price"] < 1
    assert _BELOW not in s["warnings"]


async def test_implied_price_exchange_match_ignores_case(googl_offline, dgs10, monkeypatch):
    _with_exchanges(monkeypatch, ["OTC", "NASDAQ"])
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30", "market_cap": 1})).structured_content
    assert _BELOW in s["warnings"]


async def test_implied_price_null_without_market_cap(googl_offline, dgs10, monkeypatch):
    from value_machine.providers.prices import alpaca

    async def no_keys(*a, **k):
        raise alpaca.PriceAuthError("no keys")
    monkeypatch.setattr(alpaca, "fetch_bars", no_keys)
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30"})).structured_content
    assert s["implied_price"] is None and _BELOW not in s["warnings"]


async def test_implied_price_below_one_dollar_alpaca_mode_no_warning(googl_offline, dgs10, monkeypatch):
    # amendement 1 : pas d'avertissement sur un prix Alpaca (apres un split depuis le 10-K, le
    # prix implicite, base d'actions du 10-K, n'est pas le cours cote)
    from value_machine.providers.prices import alpaca, pit
    _with_exchanges(monkeypatch, ["Nasdaq"])

    async def bars(symbol, start, end):
        return [pit.Bar(date(2025, 6, 27), 0.5)]
    monkeypatch.setattr(alpaca, "fetch_bars", bars)
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30"})).structured_content
    assert s["market_cap_source"] == "alpaca"
    assert s["implied_price"] is not None and s["implied_price"] < 1
    assert _BELOW not in s["warnings"]


async def test_implied_price_user_price_below_one_dollar_warns(googl_offline, dgs10, monkeypatch):
    # GOOGL est multi-classe (null en mode prix) : rapport reel calcule avec market_cap, puis
    # etiquete "user_price" comme le ferait le chemin prix (cap = prix x actions du 10-K)
    import dataclasses

    from value_machine import pipeline
    _with_exchanges(monkeypatch, ["Nasdaq"])
    real = pipeline.valuation_report

    async def as_user_price(ticker, *, as_of, missing_prices_ok, market_cap, price):
        assert price == 0.5 and market_cap is None
        s0 = await _shares(googl_offline)
        r = await real(ticker, as_of=as_of, missing_prices_ok=missing_prices_ok,
                       market_cap=price * s0, price=None)
        return dataclasses.replace(r, market_cap_source="user_price")
    monkeypatch.setattr(pipeline, "valuation_report", as_user_price)
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30", "price": 0.5})).structured_content
    assert s["market_cap_source"] == "user_price"
    assert s["implied_price"] == pytest.approx(0.5) and _BELOW in s["warnings"]


async def test_implied_price_user_market_cap_at_070_warns(googl_offline, dgs10, monkeypatch):
    _with_exchanges(monkeypatch, ["NYSE"])
    s0 = await _shares(googl_offline)
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30",
                                     "market_cap": 0.70 * s0})).structured_content
    assert s["market_cap_source"] == "user_market_cap"
    assert s["implied_price"] == pytest.approx(0.70)
    assert _BELOW in s["warnings"]


def test_implied_price_pure():
    from value_machine.mcp.tools_numbers import LISTING_MIN_PRICE_USD, implied_price
    assert LISTING_MIN_PRICE_USD == 1.0
    assert implied_price(100.0, 50.0) == 2.0
    assert implied_price(None, 50.0) is None and implied_price(100.0, None) is None
    assert implied_price(100.0, 0.0) is None and implied_price(100.0, -5.0) is None


async def test_implied_price_profile_failure_still_returns_price(googl_offline, dgs10, monkeypatch):
    async def boom(cik_padded):
        raise RuntimeError("down")
    monkeypatch.setattr(service, "_submissions", boom)
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30", "market_cap": 1})).structured_content
    assert s["implied_price"] is not None and s["warnings"] == ["sector_unknown"]   # S29.5


# ------------------------------------------------------------------ regle rf (#11)

def _fake_dgs10(monkeypatch, value):
    async def obs(series, t):
        return None if value is None else (value, date(2025, 6, 27))
    monkeypatch.setattr(fred, "observation_before", obs)


async def _rf_fields(monkeypatch, value):
    _fake_dgs10(monkeypatch, value)
    r = await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30"})
    assert not r.is_error
    return r.structured_content


@pytest.mark.parametrize("value, rf, applied", [
    (3.0, 0.04, True),        # DGS10 sous le plancher : le plancher s'applique
    (4.5, 0.045, False),      # au-dessus : DGS10 seul
    (4.0, 0.04, False),       # egalite : max egal, plancher non applique
])
async def test_rf_rule_and_floor_applied(googl_offline, monkeypatch, value, rf, applied):
    s = await _rf_fields(monkeypatch, value)
    assert s["rf"] == pytest.approx(rf)
    assert s["rf_floor_applied"] is applied
    assert "4%" in s["rf_rule"] and "DGS10" in s["rf_rule"]


async def test_rf_floor_applied_none_when_dgs10_unknown(googl_offline, monkeypatch):
    s = await _rf_fields(monkeypatch, None)
    assert s["dgs10"] is None and s["rf_floor_applied"] is None
    assert "4%" in s["rf_rule"]


async def test_rf_rule_follows_rf_floor_constant(googl_offline, dgs10, monkeypatch):
    from value_machine.quant import valuation
    monkeypatch.setattr(valuation, "RF_FLOOR", 0.05)
    r = await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30"})
    s = r.structured_content
    assert "5%" in s["rf_rule"] and "4%" not in s["rf_rule"]
    assert s["rf_floor_applied"] is True            # DGS10 4.0 % < 5 %


# ------------------------------------------------------------------ revue : history_note

@pytest.fixture
def history_conflict(monkeypatch, googl_offline):
    """Conflit de balises dans un exercice de mediane seulement (plus de years + 1 demandes)."""
    from value_machine import pipeline
    from value_machine.quant import parser_xbrl as px
    real = pipeline.f10.build_financials

    def patched(cf, *, years, **kw):
        if years > 10 + 1:
            raise px.XbrlError("conflict: two values in one filing")
        return real(cf, years=years, **kw)
    monkeypatch.setattr(pipeline.f10, "build_financials", patched)


@pytest.mark.parametrize("fmt", ["concise", "detailed"])
async def test_financials_expose_history_note(history_conflict, fmt):
    s = (await call("vm_financials", {"ticker": "GOOGL", "as_of": "2025-06-30",
                                      "response_format": fmt})).structured_content
    assert s["history_note"] == pipeline_history_note() and len(s["rows"]) == 10


@pytest.mark.parametrize("fmt", ["concise", "detailed"])
async def test_financials_history_note_null_without_conflict(googl_offline, fmt):
    s = (await call("vm_financials", {"ticker": "GOOGL", "as_of": "2025-06-30",
                                      "response_format": fmt})).structured_content
    assert "history_note" in s and s["history_note"] is None


async def test_valuation_exposes_history_note(history_conflict, dgs10):
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30",
                                     "market_cap": 2.0e12})).structured_content
    assert s["history_note"] == pipeline_history_note()
    assert s["oe0"]["value"] is not None


def pipeline_history_note() -> str:
    from value_machine import pipeline
    return pipeline.HISTORY_NOTE


# --- 0.1.4 : EPV nulle pour les financieres, capex_surge et share_count_unchecked en avertissement

async def test_financial_sector_epv_is_null_with_reason(googl_offline, dgs10, monkeypatch):
    _with_sic(monkeypatch, "6022")
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30",
                                     "market_cap": 2.0e12})).structured_content
    assert s["epv"] == {"operations": None, "equity": None, "reason": "financial_sector_out_of_model",
                        "missing_inputs": []}
    assert s["margin_of_safety"] is None and s["margin_of_safety_reason"]
    assert s["oe0"] == {"value": None, "reason": "financial_sector_out_of_model"}    # 0.1.31, S41.5


async def test_non_financial_epv_is_kept(googl_offline, dgs10, monkeypatch):
    _with_sic(monkeypatch, "7370")
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30",
                                     "market_cap": 2.0e12})).structured_content
    assert s["epv"]["operations"] is not None and s["margin_of_safety"] is not None


@pytest.mark.parametrize(("status", "expected"), [("raised", ["capex_surge"]), ("clear", []),
                                                  ("unknown", [])])
async def test_capex_surge_is_a_valuation_warning(googl_offline, dgs10, monkeypatch, status, expected):
    import dataclasses

    from value_machine import pipeline
    real = pipeline.company_report

    async def with_flag(*a, **k):
        rep = await real(*a, **k)
        flags = tuple(dataclasses.replace(f, status=status) if f.name == "capex_surge" else f
                      for f in rep.flags.flags)
        return dataclasses.replace(rep, flags=dataclasses.replace(rep.flags, flags=flags))
    monkeypatch.setattr(pipeline, "company_report", with_flag)
    _with_sic(monkeypatch, "7370")
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30",
                                     "market_cap": 2.0e12})).structured_content
    assert s["warnings"] == expected


async def test_price_mode_without_cover_warns_unchecked(foreign_20f, dgs10, price_bars):
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30",
                                     "price": 180.0})).structured_content
    if s["shares"] is None:
        assert s["market_cap"] is None and s["market_cap_reason"] == "missing_shares"
    else:
        assert s["market_cap"] == pytest.approx(180.0 * s["shares"])
        assert "share_count_unchecked" in s["warnings"] and s["market_cap_reason"] is None


# --- 0.1.5 : bloc graham dans vm_valuation, latest_10q dans vm_financials et vm_valuation

GRAHAM_KEYS = ["fiscal_year_end",
               *[k for m in ("net_cash", "net_cash_to_cap", "net_cash_excl_finance_leases", "current_ratio", "ncav",
                             "ncav_to_cap", "pe", "pb", "pe_x_pb") for k in (m, f"{m}_reason")],
               "ncav_to_cap_reference", "pe_x_pb_reference", "rd_intensive", "pe_price", "pe_price_basis"]


async def test_graham_block_keys_and_references(googl_offline):
    from value_machine import pipeline
    from value_machine.mcp.tools_numbers import (
        GRAHAM_MEASURES,
        graham_block,
        implied_price,
    )

    assert GRAHAM_MEASURES == ("net_cash", "net_cash_to_cap", "net_cash_excl_finance_leases", "current_ratio", "ncav",
                               "ncav_to_cap", "pe", "pb", "pe_x_pb")
    rep = await pipeline.company_report("GOOGL", years=5, as_of=date(2025, 6, 30))
    shares = rep.rows[-1]["diluted_shares"]
    price = implied_price(2.0e12, shares)
    g = graham_block(rep.rows, 2.0e12, price, rep.flags)
    assert list(g) == GRAHAM_KEYS
    assert g["ncav_to_cap_reference"] == 1.5 and g["pe_x_pb_reference"] == 22.5
    assert g["pe_price"] == price and g["pe_price_basis"] == "implied_price"
    assert g["pe_x_pb"] == pytest.approx(g["pe"] * g["pb"])
    assert g["pb"] == pytest.approx(2.0e12 / rep.rows[-1]["equity"])
    assert g["fiscal_year_end"] == rep.rows[-1].fiscal_year_end.isoformat()
    assert not [k for k, v in g.items() if isinstance(v, bool)]


async def test_valuation_graham_user_market_cap_uses_implied_price(googl_offline, dgs10):
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30",
                                     "market_cap": 2.0e12})).structured_content
    g = s["graham"]
    assert g["pe"] is not None and g["pe_price"] == pytest.approx(s["implied_price"])
    assert g["pe_price_basis"] == "implied_price"
    json.dumps(s, allow_nan=False)


async def test_valuation_graham_alpaca_price_equals_raw_close_times_split(googl_offline, dgs10, monkeypatch):
    from value_machine.providers.prices import alpaca, pit

    async def bars(symbol, start, end):
        return [pit.Bar(date(2025, 6, 27), 175.0)]
    monkeypatch.setattr(alpaca, "fetch_bars", bars)
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30"})).structured_content
    assert s["graham"]["pe_price"] == pytest.approx(175.0)
    json.dumps(s, allow_nan=False)


async def test_valuation_graham_without_market_cap(googl_offline, dgs10):
    g = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30"})).structured_content["graham"]
    for m in ("pb", "net_cash_to_cap", "ncav_to_cap"):
        assert g[m] is None and g[f"{m}_reason"] == "missing_market_cap"
    assert g["pe"] is None and g["pe_reason"] == "missing_price"
    assert g["pe_x_pb"] is None and g["pe_x_pb_reason"] == "missing_price"
    for m in ("net_cash", "current_ratio"):
        assert g[m] is not None and g[f"{m}_reason"] is None
    # GOOGL ne porte aucune action preferentielle dans la fixture : ncav null, raison explicite
    assert g["ncav"] is None and g["ncav_reason"] == "missing_input"
    assert g["pe_price"] is None


async def test_valuation_graham_kept_for_financial_sector(googl_offline, dgs10, monkeypatch):
    _with_sic(monkeypatch, "6021")
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30",
                                     "market_cap": 2.0e12})).structured_content
    assert s["epv"]["equity"] is None and s["graham"]["pb"] is not None


_Q1 = {"accession": "q1", "form": "10-Q", "filing_date": "2025-04-25", "report_date": "2025-03-31"}
_Q1_JSON = {"form": "10-Q", "filed": "2025-04-25", "period_end": "2025-03-31", "accession": "q1"}


@pytest.mark.parametrize("fmt", ["concise", "detailed"])
async def test_valuation_and_financials_expose_latest_10q(googl_offline, dgs10, monkeypatch, fmt):
    from value_machine.providers.sec_edgar import history

    async def hist(cik, since):
        return history.FilingHistory(cik, since, (_Q1,), True, ("p-001.json",))
    monkeypatch.setattr(history, "filing_history", hist)
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30",
                                     "market_cap": 2.0e12})).structured_content
    assert s["latest_10q"] == _Q1_JSON and s["latest_10q_reason"] is None
    f = (await call("vm_financials", {"ticker": "GOOGL", "as_of": "2025-06-30", "years": 5,
                                      "response_format": fmt})).structured_content
    assert f["latest_10q"] == _Q1_JSON and f["latest_10q_reason"] is None


async def test_latest_10q_null_reasons(googl_offline, dgs10):
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30",
                                     "market_cap": 2.0e12})).structured_content
    assert s["latest_10q"] is None and s["latest_10q_reason"] == "none_filed_after_last_annual"


async def test_latest_10q_foreign_filer(foreign_20f, dgs10):
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30",
                                     "market_cap": 2.0e12})).structured_content
    assert s["latest_10q"] is None and s["latest_10q_reason"] == "foreign_annual_filer"


# ------------------------------------------------------------------ emetteur sans 10-Q (REGISTER S47.5 ; profil coupe, S47.7)

CUT_BY_S47_7 = {"usd_convenience_translation", "newer_fiscal_year_not_read"}


async def test_10k_issuer_has_no_annual_only_warning(googl_offline, dgs10):
    args = {"ticker": "GOOGL", "as_of": "2025-06-30"}
    f = (await call("vm_financials", args)).structured_content
    v = (await call("vm_valuation", {**args, "market_cap": 2.0e12})).structured_content
    for s in (f, v):
        assert "issuer_profile" not in s and "annual_figures_only" not in s["warnings"]
    assert isinstance(v["inputs"]["debt_older_than_latest_10q"], bool)
    assert v["inputs"]["debt_older_than_latest_10q_reason"] is None


@pytest.mark.parametrize("fmt", ["concise", "detailed"])
async def test_20f_issuer_is_warned_and_nothing_cut_is_served(foreign_20f, dgs10, fmt):
    args = {"ticker": "GOOGL", "as_of": "2025-06-30"}
    f = (await call("vm_financials", {**args, "response_format": fmt})).structured_content
    v = (await call("vm_valuation", {**args, "market_cap": 2.0e12})).structured_content
    for s in (f, v):
        assert s["warnings"][-1] == "annual_figures_only"
        assert "issuer_profile" not in s and "basis" not in s and not CUT_BY_S47_7 & set(s["warnings"])


# --- 0.1.12 : correctifs d'affichage (missing_inputs, raison de oe0)

def test_financial_epv_has_empty_missing_inputs():
    from value_machine.mcp.tools_numbers import financial_epv
    assert financial_epv() == {"operations": None, "equity": None,
                               "reason": "financial_sector_out_of_model", "missing_inputs": []}


async def test_valuation_epv_missing_inputs_is_a_list(googl_offline, dgs10):
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30",
                                     "market_cap": 2.0e12})).structured_content
    assert s["epv"]["missing_inputs"] == []


@pytest.fixture
def oe0_missing(monkeypatch):
    from value_machine.quant import valuation
    monkeypatch.setattr(valuation, "owner_earnings_base",
                        lambda rows, history=(): valuation.Value(None, "missing_input"))


async def test_financial_issuer_null_oe0_gets_the_sector_reason(googl_offline, dgs10, monkeypatch,
                                                                oe0_missing):
    _with_sic(monkeypatch, "6021")
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30",
                                     "market_cap": 2.0e12})).structured_content
    assert s["oe0"] == {"value": None, "reason": "financial_sector_out_of_model"}


async def test_non_financial_null_oe0_keeps_its_reason(googl_offline, dgs10, monkeypatch, oe0_missing):
    _with_sic(monkeypatch, "7370")
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30",
                                     "market_cap": 2.0e12})).structured_content
    assert s["oe0"] == {"value": None, "reason": "missing_input"}


# ------------------------------------------------------------------ trimestres, methodes, trous d'annees (0.1.13)

CONTRACT = "RevenueFromContractWithCustomerExcludingAssessedTax"
NEE_LIKE = [("2010-01-01", "2010-12-31"), ("2011-01-01", "2011-12-31"), ("2012-01-01", "2012-12-31"),
            ("2018-01-01", "2018-12-31"), ("2019-01-01", "2019-12-31")]
WEEKS_52_53 = [("2020-01-05", "2021-01-03"), ("2021-01-04", "2022-01-09"), ("2022-01-10", "2023-01-01")]


def _issuer_facts(spans, *, proven):
    """Contrats annuels (100 + i) par exercice ; avec ``proven`` (dernier exercice = 2019) : balise
    `Revenues` 110 prouvee par l'identite (E 10 = 110 - charges 100) contre 100 non prouve, et 10-Q 2019
    dans les deux balises (contrats T4 = 24, `Revenues` T4 = 28)."""
    tags: dict[str, list] = {}
    for i, (s, e) in enumerate(spans):
        tags.setdefault(CONTRACT, []).append((100 + i, e, f"{int(e[:4]) + 1}-02-10", s, f"k{e[:4]}", "10-K"))
    if proven:
        s, e, filed, accn = "2019-01-01", "2019-12-31", "2020-02-10", "k2019"
        for tag, val in (("Revenues", 110), ("OperatingIncomeLoss", 10), ("OperatingExpenses", 100)):
            tags.setdefault(tag, []).append((val, e, filed, s, accn, "10-K"))
        tags["CashAndCashEquivalentsAtCarryingValue"] = [(50, e, filed, None, accn, "10-K")]
        for tag, cums in ((CONTRACT, (24, 50, 76)), ("Revenues", (27, 55, 82))):
            for end, val, fd in zip(("2019-03-31", "2019-06-30", "2019-09-30"), cums,
                                    ("2019-05-01", "2019-08-01", "2019-11-01"), strict=True):
                tags[tag].append((val, end, fd, s, f"q-{tag}-{end}", "10-Q"))
    return tags


@pytest.fixture
def issuer(googl_offline, monkeypatch):
    """Emetteur synthetique (companyfacts seulement ; instance sans fait) derriere les seams de GOOGL."""
    def install(spans, *, proven=False):
        cf = _cf(_issuer_facts(spans, proven=proven))

        async def company_facts(cik):
            return cf

        async def fetch(cik, accession):
            return []

        monkeypatch.setattr(pipeline, "company_facts", company_facts)
        monkeypatch.setattr(instance, "fetch_instance", fetch)
    return install


def _row(end, *, method=None, tag=None, start=None):
    src = {} if tag is None else {"revenue": px.Fact(tag, "USD", 1.0, start, end, end, "10-K", f"k{end.year}", None, None)}
    return f10.FinancialYear(end, {}, src, revenue_method=method)


def _fy(year, *, tag=CONTRACT, method="chain"):
    return _row(date(year, 12, 31), method=method, tag=tag, start=date(year, 1, 1))


def test_history_gaps_reports_consecutive_year_ends_more_than_400_days_apart():
    assert pipeline.GAP_DAYS == 400
    ends = [date(2010, 12, 31), date(2011, 12, 31), date(2012, 12, 31), date(2018, 12, 31), date(2019, 12, 31)]
    assert pipeline.history_gaps([_row(d) for d in ends]) == [(date(2012, 12, 31), date(2018, 12, 31))]
    assert pipeline.history_gaps([]) == [] and pipeline.history_gaps([_row(ends[0])]) == []


def test_history_gaps_flags_a_change_of_year_end_that_scores_and_trends_still_compare():
    a, b = date(2016, 12, 31), date(2018, 3, 31)                                  # 455 jours : periode de transition
    assert pipeline.history_gaps([_row(a), _row(b)]) == [(a, b)]
    assert bm.fiscal_years_between(a, b) == 1


def test_history_gaps_ignores_52_53_week_years_and_bounds_at_400_days():
    ends = [date(2021, 1, 3), date(2022, 1, 9), date(2023, 1, 1)]               # 371 et 357 jours
    assert (ends[1] - ends[0]).days == 371 and pipeline.history_gaps([_row(d) for d in ends]) == []
    a = date(2020, 12, 31)
    assert pipeline.history_gaps([_row(a), _row(date.fromordinal(a.toordinal() + 400))]) == []
    b = date.fromordinal(a.toordinal() + 401)
    assert pipeline.history_gaps([_row(a), _row(b)]) == [(a, b)]


def test_quarterly_or_none_reads_the_proven_tag_when_the_last_row_is_proven_total():
    cf = _cf(_issuer_facts([("2019-01-01", "2019-12-31")], proven=True))
    t = date(2020, 6, 30)
    proven = pipeline.quarterly_or_none(cf, [_fy(2019, tag="Revenues", method="proven_total")], t=t, ticker="X")
    assert [x.values["revenue"].value for x in proven.quarters] == [27, 28, 27, 28]     # T4 = 110 - 82
    assert proven.ttm.values["revenue"].value == 110
    chain = pipeline.quarterly_or_none(cf, [_fy(2019, method="chain")], t=t, ticker="X")
    assert [x.values["revenue"].value for x in chain.quarters] == [24, 26, 26, 24]      # T4 = 100 - 76
    off = pipeline.quarterly_or_none(cf, [_fy(2019, tag="Revenues", method=None)], t=t, ticker="X")
    assert off == chain


def test_quarterly_or_none_statement_total_passes_its_tag(monkeypatch):
    """0.1.38: a statement_total kept within 0.5 % keeps the contract tag as source; that tag drives the quarters. An
    extension total (tag "prefix:Name", even with a us-gaap local name) gives no tag."""
    seen = {}
    monkeypatch.setattr(pipeline.qt, "quarterly_block", lambda cf, **kw: seen.update(kw))
    cf = _cf(_issuer_facts([("2019-01-01", "2019-12-31")], proven=True))
    t = date(2020, 6, 30)
    pipeline.quarterly_or_none(cf, [_fy(2019, tag=CONTRACT, method="statement_total")], t=t, ticker="X")
    assert seen["revenue_tag"] == CONTRACT
    pipeline.quarterly_or_none(cf, [_fy(2019, tag="abc:Revenues", method="statement_total")], t=t, ticker="X")
    assert seen["revenue_tag"] is None
    pipeline.quarterly_or_none(cf, [_fy(2019, tag=CONTRACT, method="chain")], t=t, ticker="X")
    assert seen["revenue_tag"] is None


def test_quarterly_or_none_uses_the_last_row_only():
    cf = _cf(_issuer_facts([("2019-01-01", "2019-12-31")], proven=True))
    t = date(2020, 6, 30)
    older_proven = [_fy(2018, tag="Revenues", method="proven_total"), _fy(2019, method="chain")]
    assert pipeline.quarterly_or_none(cf, older_proven, t=t, ticker="X").ttm.values["revenue"].value == 100
    last_proven = [_fy(2018), _fy(2019, tag="Revenues", method="proven_total")]
    assert pipeline.quarterly_or_none(cf, last_proven, t=t, ticker="X").ttm.values["revenue"].value == 110


def test_quarterly_or_none_proven_tag_without_quarterly_facts_gives_null_revenue():
    cf = _cf(_issuer_facts([("2019-01-01", "2019-12-31")], proven=True))
    row = _fy(2019, tag="RegulatedAndUnregulatedOperatingRevenue", method="proven_total")
    b = pipeline.quarterly_or_none(cf, [row], t=date(2020, 6, 30), ticker="X")
    assert [x.values["revenue"].value for x in b.quarters] == [None] * 4      # jamais la balise de contrats
    assert b.ttm.values["revenue"].value is None


@pytest.mark.parametrize("fmt", ["concise", "detailed"])
async def test_financials_shows_methods_gap_and_proven_quarters(issuer, fmt):
    issuer(NEE_LIKE, proven=True)
    r = await call("vm_financials", {"ticker": "X", "years": 5, "as_of": "2020-06-30", "response_format": fmt})
    assert not r.is_error
    s = r.structured_content
    assert s["history_gaps"] == [{"after": "2012-12-31", "before": "2018-12-31"}]
    assert s["warnings"] == ["fiscal_year_gap"]                       # SIC 7370 : aucun avertissement de secteur
    assert s["scores"]["reason"] is None                              # l'avertissement n'allume pas la logique financiere
    assert [x["revenue_method"] for x in s["rows"]] == ["chain"] * 4 + ["proven_total"]
    last = s["rows"][-1]
    assert (last["revenue"] if fmt == "concise" else last["values"]["revenue"]) == 110
    assert all("excess_cash_reason" in x for x in s["rows"])
    assert all(("cash_method" in x) == (fmt == "detailed") for x in s["rows"])
    if fmt == "detailed":                                             # la balise lue : revenue et cash seulement
        src = last["sources"]
        assert src["revenue"]["tag"] == "Revenues" and src["cash"]["tag"] == "CashAndCashEquivalentsAtCarryingValue"
        assert src["revenue"]["accession"] == "k2019"
        assert "tag" not in src["ebit"]
    q = s["quarterly"]
    assert [x["revenue"] for x in q["quarters"]] == [27, 28, 27, 28]
    assert q["quarters"][-1]["revenue_method"] == "fy_minus_9m" and q["ttm"]["revenue"] == 110


@pytest.mark.parametrize("fmt", ["concise", "detailed"])
async def test_financials_gap_warning_comes_after_the_sector_warning(issuer, monkeypatch, fmt):
    issuer(NEE_LIKE)
    _with_sic(monkeypatch, "6022")
    s = (await call("vm_financials", {"ticker": "X", "years": 5, "response_format": fmt})).structured_content
    assert s["warnings"] == ["financial_other", "fiscal_year_gap", "stale_annual_figures"]       # exercices anciens : S48.3
    assert s["scores"]["reason"] == "financial_issuer"


@pytest.mark.parametrize("fmt", ["concise", "detailed"])
async def test_financials_52_53_week_issuer_has_no_gap(issuer, fmt):
    issuer(WEEKS_52_53)
    s = (await call("vm_financials", {"ticker": "X", "years": 3, "response_format": fmt})).structured_content
    assert s["history_gaps"] == [] and s["warnings"] == ["stale_annual_figures"] and len(s["rows"]) == 3


async def test_financials_docstring_describes_the_new_fields(googl_offline):
    from mcp_helpers import full_spec
    doc = await full_spec("vm_financials")
    for word in ("notes_payable_checked", "the usual revenue tags", "transition period", "incomplete_quarters", "total_minus_restricted", "proven_total", "goods_net_proven",
                 "unclassified_securities", "history_gaps", "fiscal_year_gap", "revenue_method"):
        assert word in doc, word


# ------------------------------------------------------------------ une raison pour chaque champ inconnu (0.1.19, L2)

NEVER_NULL = ("revenue", "tax_rate_normalized")          # ancre des exercices ; taux par defaut


@pytest.mark.parametrize("fmt", ["concise", "detailed"])
async def test_every_nullable_field_has_a_reason_key(googl_offline, fmt):
    s = (await call("vm_financials", {"ticker": "GOOGL", "years": 3, "response_format": fmt, "sections": ["rows"]})).structured_content
    for row in s["rows"]:
        for k in tn.CONCISE_FIELDS:
            if k not in NEVER_NULL:
                assert f"{k}_reason" in row, k


@pytest.mark.parametrize("ticker", ["MSFT", "NVDA", "JPM", "KEYS", "CHKP"])
@pytest.mark.parametrize("fmt", ["concise", "detailed"])
async def test_a_null_field_always_says_why(issuer_offline, ticker, fmt):
    issuer_offline(ticker)
    s = (await call("vm_financials", {"ticker": ticker, "years": 10, "response_format": fmt, "sections": ["rows"]})).structured_content
    for row in s["rows"]:
        values = row if fmt == "concise" else row["values"]
        for k in tn.CONCISE_FIELDS:
            if k not in NEVER_NULL and values.get(k) is None:
                assert row[f"{k}_reason"], (ticker, row["fiscal_year_end"], k)


def test_row_reasons_name_the_cause_of_each_gap():
    r = f10.FinancialYear(date(2025, 5, 31), {"pretax_income": 3.9e9, "ebit": None, "nopat": None, "ocf": None, "sbc": None,
                                              "net_income": None, "equity": None})
    reasons = tn.row_reasons(r)
    assert reasons["ebit_reason"] == "no_interest_expense" and reasons["nopat_reason"] == "missing_ebit"
    assert {reasons[f"{k}_reason"] for k in ("ocf", "sbc", "net_income", "equity", "interest_expense")} == {"not_reported"}
    r.note_conflicts(["sbc"])
    assert tn.row_reasons(r)["sbc_reason"] == "tag_conflict"
    known = tn.row_reasons(f10.FinancialYear(date(2025, 5, 31), {"ebit": 1.0, "nopat": 1.0, "ocf": 2.0, "sbc": 3.0,
                                                                "net_income": 4.0, "equity": 5.0, "interest_expense": 6.0}))
    assert set(known.values()) == {None}


async def test_valuation_graham_block_has_net_cash_without_finance_leases(issuer_offline, dgs10):
    issuer_offline("MSFT")
    s = (await call("vm_valuation", {"ticker": "MSFT", "as_of": "2026-12-10", "market_cap": 3e12})).structured_content
    g = s["graham"]
    assert g["net_cash_excl_finance_leases_reason"] is None
    assert g["net_cash"] == pytest.approx(-30_045e6, abs=2e6)
    assert g["net_cash_excl_finance_leases"] == pytest.approx(36_549e6, abs=2e6)


# ------------------------------------------------------------------ ecart de page de garde (0.1.20, S28)

async def test_valuation_docstring_names_the_cover_gap_warning(googl_offline):
    from mcp_helpers import full_spec
    doc = await full_spec("vm_valuation")
    assert "cover_shares_gap" in doc
    assert doc.index("split_unchecked") < doc.index("cover_shares_gap") < doc.index("capex_surge")


async def test_valuation_payload_carries_the_cover_gap_warning(googl_offline, dgs10, monkeypatch):
    import dataclasses

    from value_machine import pipeline
    from value_machine.providers.prices import alpaca, pit
    from value_machine.quant import parser_xbrl as px

    async def bars(symbol, start, end):
        return [pit.Bar(date(2025, 6, 27), 175.0)]
    monkeypatch.setattr(alpaca, "fetch_bars", bars)
    base = await pipeline.company_facts("0001652044")
    s = (await pipeline.company_report("GOOGL", as_of=date(2025, 6, 30))).rows[-1].shares.value
    cover = px.Fact(tag="EntityCommonStockSharesOutstanding", unit="shares", value=s * 1.173, start=None,
                    end=date(2025, 4, 20), filed=date(2025, 4, 25), form="10-Q", accession="acc-cover",
                    fiscal_year=None, fiscal_period=None)
    cf = dataclasses.replace(base, facts={**base.facts, ("dei", "EntityCommonStockSharesOutstanding"): {"shares": (cover,)}})

    async def patched(cik):
        return cf
    monkeypatch.setattr(pipeline, "company_facts", patched)
    out = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30"})).structured_content
    assert "cover_shares_gap" in out["warnings"] and out["market_cap"] is not None
    assert out["cover_shares"] == pytest.approx(s * 1.173)


async def test_valuation_10q_balance_block_and_unreadable_cash(googl_offline, dgs10, monkeypatch):
    """S33.3 et S33.4 : bloc au bilan du 10-Q ; un champ annexe illisible ne change aucun champ existant."""
    from value_machine.mcp import tools_numbers as tn
    from value_machine.providers.sec_edgar import history
    q = {"accession": "0001652044-25-000043", "form": "10-Q", "filing_date": "2025-04-25", "report_date": "2025-03-31"}

    async def hist(cik, since):
        return history.FilingHistory(cik, since, (q,), True, ("p-001.json",))
    monkeypatch.setattr(history, "filing_history", hist)

    async def first_read(view, cik, reason_10k, accession, end, filed, files=None):
        # S44.5.2 (tests/test_mcp_0131_wiring.py) : hors reseau, la structure du 10-Q manque ; premiere lecture seule ici
        return tn._nz.debt_in_filing(view, end, accession, filed)
    monkeypatch.setattr(pipeline, "debt_of_10q", first_read)
    args = {"ticker": "GOOGL", "as_of": "2025-06-30", "market_cap": 2.0e12}
    before = (await call("vm_valuation", args)).structured_content
    block = before["epv_latest_10q_balance"]
    assert block["excess_cash"] == 23264000000 + 72064000000 and block["excess_cash_method"] == "tagged"
    assert block["debt"] == before["debt_latest_10q"]["value"]
    assert block["equity"] == pytest.approx(before["epv"]["operations"] + block["excess_cash"] - block["debt"])

    def broken(*a, **k):
        raise tn._px.XbrlError("boom")
    monkeypatch.setattr(tn, "cash_10q", broken)
    after = (await call("vm_valuation", args)).structured_content
    assert after["debt_latest_10q"] == before["debt_latest_10q"]
    block = after["epv_latest_10q_balance"]
    assert block["excess_cash_reason"] == "unreadable" and block["equity"] is None


async def test_every_valuation_field_is_named_in_the_tool_description(googl_offline, dgs10, monkeypatch):
    for n in ("ALPACA_API_KEY", "ALPACA_SECRET_KEY"):
        monkeypatch.delenv(n, raising=False)
    s = (await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30"})).structured_content
    from mcp_helpers import full_spec
    desc = await full_spec("vm_valuation")
    keys = set(s)
    for block in ("epv_detail", "oe0_detail", "epv_latest_10q_balance"):
        keys |= set(s[block] or {})
    obvious = {"ticker", "name", "cik", "disclaimer"}
    assert sorted(k for k in keys - obvious if not re.search(rf"\b{k}\b", desc)) == []
