"""Outils chiffres du serveur MCP : vm_company, vm_financials, vm_valuation (+ fit, profil SEC)."""
from __future__ import annotations

import json
from datetime import date

import pytest
from mcp_helpers import call, err_payload

from value_machine.mcp import serialize
from value_machine.mcp.serialize import MAX_RESPONSE_CHARS, fit
from value_machine.mcp.tools_numbers import CONCISE_FIELDS, DISCLAIMER, mos
from value_machine.providers.fred import service as fred
from value_machine.providers.sec_edgar import parsers, service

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
    }


async def test_company_profile_without_10k_says_why(monkeypatch, googl_offline):
    async def subs(cik_padded):
        return {**_GOOGL_SUBMISSIONS, "filings": [{"accession": "a", "form": "20-F", "filing_date": "2026-01-01"}]}
    monkeypatch.setattr(service, "_submissions", subs)
    p = await service.company_profile("GOOGL")
    assert p["last_10k"] is None and p["last_10k_reason"] == "no_10k_in_recent_filings"


async def test_company_profile(googl_submissions):
    r = (await call("vm_company", {"ticker": "googl"})).structured_content
    assert r["ticker"] == "GOOGL" and r["cik"] == 1652044 and r["last_10k"]["accession"]


# ------------------------------------------------------------------ vm_financials

async def test_financials_concise_is_small(googl_offline):
    r = await call("vm_financials", {"ticker": "GOOGL", "as_of": "2025-06-30"})
    assert not r.is_error
    s = r.structured_content
    assert len(s["rows"]) == 10 and set(s["rows"][0]) <= {"fiscal_year_end", "original_filing_date", *CONCISE_FIELDS}
    assert set(s["rows"][0]) >= {"fiscal_year_end", "original_filing_date", "revenue"}
    assert {"ticker", "name", "cik", "buffett", "flags", "source"} <= set(s)
    assert s["cik"] == 1652044
    assert s["source"] == "https://data.sec.gov/api/xbrl/companyfacts/CIK0001652044.json"
    assert s["rows"][-1]["original_filing_date"] <= "2025-06-30"
    assert len(json.dumps(s)) < MAX_RESPONSE_CHARS


async def test_financials_detailed_is_whole_report(googl_offline):
    s = (await call("vm_financials", {"ticker": "GOOGL", "as_of": "2025-06-30", "years": 5,
                                      "response_format": "detailed"})).structured_content
    assert len(s["rows"]) == 5 and "sources" in s["rows"][0] and "filings_pages_read" in s
    assert s["source"].endswith("CIK0001652044.json") and "truncated" not in s


def test_concise_fields_are_used_by_metrics():
    assert 10 <= len(CONCISE_FIELDS) <= 14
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


async def test_valuation_user_price_reports_shares_filed(googl_offline, dgs10, monkeypatch):
    import dataclasses
    from datetime import timedelta

    from value_machine import pipeline
    from value_machine.providers.prices import alpaca
    from value_machine.quant import parser_xbrl as px

    async def forbidden(*a, **k):
        raise AssertionError("Alpaca must not be called when price is given")
    monkeypatch.setattr(alpaca, "fetch_bars", forbidden)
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
    assert s["market_cap_source"] == "user_price" and s["shares_filed"] == "2025-04-25"
    assert s["market_cap"] == pytest.approx(170.0 * s0)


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
    ("6022", ["financial_sector_out_of_model"]), ("6000", ["financial_sector_out_of_model"]),
    ("6799", ["financial_sector_out_of_model"]), ("6800", []), ("5999", []),
    ("3571", []), (None, []), ("", []), ("n/a", []),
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


async def test_sic_lookup_failure_degrades_to_no_warning(googl_offline, dgs10, monkeypatch, caplog):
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
            assert not r.is_error and r.structured_content["warnings"] == []
    assert "submissions unavailable" in caplog.text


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


async def test_20f_issuer_price_mode_ends_in_a_reason(foreign_20f, dgs10):
    r = await call("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30", "price": 180.0})
    assert not r.is_error
    s = r.structured_content
    assert s["market_cap"] is None and s["market_cap_reason"] == "missing_shares"
    assert s["market_cap_source"] == "user_price" and s["shares"] is None
    assert s["oe_yield"]["value"] is None and s["market_cap_hint"]
