"""Allocation du capital et tendances (REGISTER "Serveur MCP 0.1.7") de bout en bout, hors reseau.

Emetteurs reels charges par la fabrique issuer_offline : msft_companyfacts.json.gz,
msft_filings.json, nvda_companyfacts.json.gz, nvda_filings.json, keys_companyfacts.json.gz,
keys_filings.json ; GOOGL par googl_offline (googl_companyfacts.json.gz). Les montants epingles
sont les faits annuels us-gaap de ces fixtures (PaymentsOfDividendsCommonStock,
PaymentsOfDividends, PaymentsForRepurchaseOfCommonStock, chiffre d'affaires, resultat net, OCF,
CapEx), relus a la main dans les companyfacts bruts, premier depot 10-K de chaque exercice.
"""
from datetime import date

import pytest
from mcp_helpers import call

from value_machine.mcp.serialize import MAX_RESPONSE_CHARS, json_text
from value_machine.mcp.tools_numbers import CONCISE_FIELDS
from value_machine.providers.fred import service as fred
from value_machine.providers.prices import alpaca

TREND_KEYS = {"n_years", "n_known", "first_half_median", "last_half_median", "change",
              "declines", "pairs_compared", "reason"}
TRENDS_KEYS = {"window_years", "revenue", "operating_margin", "roic_total", "roic_ex_cash",
               "revenue_cagr", "revenue_cagr_from", "revenue_cagr_to"}
MEASURES = ("revenue", "operating_margin", "roic_total", "roic_ex_cash")
ALLOCATION_KEYS = {"fiscal_year_end", "payout_ratio", "shareholder_return_to_fcf",
                   "buybacks_to_fcf"}
RETURN_KEYS = {"fiscal_year_end", "basis", "dividend_yield", "buyback_yield", "shareholder_yield"}
NEW_ROW_KEYS = {"dividends_paid", "dividends_paid_reason", "buybacks", "buybacks_reason"}
SCORE_ROW_KEYS = {"total_assets", "total_assets_reason", "retained_earnings",
                  "retained_earnings_reason", "gross_profit", "gross_profit_reason"}
# Cles des lignes avant 0.1.7 (concise : CONCISE_FIELDS d'avant + identite + dette)
OLD_CONCISE_ROW_KEYS = {"fiscal_year_end", "original_filing_date", "debt_components", "debt_method",
                        "revenue", "ebit", "tax_rate_normalized", "nopat", "net_income", "ocf",
                        "capex", "sbc", "equity", "debt", "excess_cash",
                        "diluted_shares_latest_basis"}
OLD_DETAILED_ROW_KEYS = {"fiscal_year_end", "values", "sources", "shares", "split_factor", "debt",
                         "original", "ebit_method", "zero_from_instance", "net_income_method",
                         "liabilities_method", "eps_split_factor", "conflicts"}

# MSFT, exercice clos le 2026-06-30 (10-K 0001193125-26-323660, depose le 2026-07-29)
MSFT_DIV_2026 = 26_445_000_000          # PaymentsOfDividendsCommonStock
MSFT_BUY_2026 = 22_271_000_000          # PaymentsForRepurchaseOfCommonStock
MSFT_NI_2026 = 133_749_000_000          # NetIncomeLoss
MSFT_OCF_2026 = 182_935_000_000         # NetCashProvidedByUsedInOperatingActivities
MSFT_CAPEX_2026 = 115_948_000_000       # PaymentsToAcquirePropertyPlantAndEquipment
# CA MSFT FY2017..FY2026, premier depot de chaque exercice (FY2017 : SalesRevenueNet du 10-K
# 2017 ; ensuite RevenueFromContractWithCustomerExcludingAssessedTax)
MSFT_REVENUE = (89_950, 110_360, 125_843, 143_015, 168_088,
                198_270, 211_915, 245_122, 281_724, 331_839)   # millions USD


@pytest.fixture(autouse=True)
def dgs10(monkeypatch):
    async def obs(series, t):
        return (4.0, date(2026, 1, 2))
    monkeypatch.setattr(fred, "observation_before", obs)


@pytest.fixture
def no_price_keys(monkeypatch):
    for n in ("ALPACA_API_KEY", "ALPACA_SECRET_KEY"):
        monkeypatch.delenv(n, raising=False)

    async def no_keys(*a, **k):
        raise alpaca.PriceAuthError("ALPACA_API_KEY / ALPACA_SECRET_KEY are not set")
    monkeypatch.setattr(alpaca, "fetch_bars", no_keys)


async def _tool(name, args):
    r = await call(name, args)
    assert not r.is_error, r.content
    return r.structured_content


def _by_year(rows):
    return {r["fiscal_year_end"]: r for r in rows}


# ------------------------------------------------------------------ MSFT

async def test_msft_amounts_ratios_and_trends(issuer_offline):
    issuer_offline("MSFT")
    f = await _tool("vm_financials", {"ticker": "MSFT"})
    last = f["rows"][-1]
    assert last["fiscal_year_end"] == "2026-06-30"
    assert last["dividends_paid"] == MSFT_DIV_2026 and last["dividends_paid_reason"] is None
    assert last["buybacks"] == MSFT_BUY_2026 and last["buybacks_reason"] is None
    alloc = f["capital_allocation"][-1]
    assert alloc["fiscal_year_end"] == "2026-06-30"
    assert alloc["payout_ratio"] == {"value": pytest.approx(MSFT_DIV_2026 / MSFT_NI_2026),
                                     "reason": None}
    assert alloc["shareholder_return_to_fcf"] == {
        "value": pytest.approx((MSFT_DIV_2026 + MSFT_BUY_2026) / (MSFT_OCF_2026 - MSFT_CAPEX_2026)),
        "reason": None}
    assert alloc["buybacks_to_fcf"] == {
        "value": pytest.approx(MSFT_BUY_2026 / (MSFT_OCF_2026 - MSFT_CAPEX_2026)),
        "reason": None}
    assert [a["fiscal_year_end"] for a in f["capital_allocation"]] == [
        r["fiscal_year_end"] for r in f["rows"]]

    t = f["trends"]
    assert t["window_years"] == 10
    assert [r["revenue"] for r in f["rows"]] == [v * 1_000_000 for v in MSFT_REVENUE]
    rev = t["revenue"]
    assert rev["n_years"] == 10 and rev["n_known"] == 10 and rev["reason"] is None
    assert rev["declines"] == 0 and rev["pairs_compared"] == 9
    assert rev["first_half_median"] == 125_843_000_000      # mediane FY2017..FY2021
    assert rev["last_half_median"] == 245_122_000_000       # mediane FY2022..FY2026
    assert rev["change"] == 245_122_000_000 - 125_843_000_000
    assert t["revenue_cagr_from"] == "2017-06-30" and t["revenue_cagr_to"] == "2026-06-30"
    assert t["revenue_cagr"] == {"value": pytest.approx((331_839 / 89_950) ** (1 / 9) - 1),
                                 "reason": None}


async def test_three_years_are_insufficient_for_halves(issuer_offline):
    issuer_offline("MSFT")
    t = (await _tool("vm_financials", {"ticker": "MSFT", "years": 3}))["trends"]
    assert t["window_years"] == 3
    for m in MEASURES:
        assert t[m]["reason"] == "insufficient_years" and t[m]["n_known"] <= 3
        assert t[m]["first_half_median"] is None and t[m]["change"] is None
        assert t[m]["declines"] is None and t[m]["pairs_compared"] is None
    # le TCAM ne demande que 2 valeurs connues
    assert t["revenue_cagr_from"] == "2024-06-30" and t["revenue_cagr_to"] == "2026-06-30"
    assert t["revenue_cagr"]["value"] is not None and t["revenue_cagr"]["reason"] is None
    assert t["revenue_cagr"]["value"] == pytest.approx((331_839 / 245_122) ** (1 / 2) - 1)


async def test_msft_valuation_capital_return(issuer_offline):
    issuer_offline("MSFT")
    cap = 3.0e12
    v = await _tool("vm_valuation", {"ticker": "MSFT", "as_of": "2026-07-29", "market_cap": cap})
    c = v["capital_return"]
    assert set(c) == RETURN_KEYS
    assert c["fiscal_year_end"] == "2026-06-30" and c["basis"] == "last_fiscal_year"
    assert c["dividend_yield"] == {"value": pytest.approx(MSFT_DIV_2026 / cap), "reason": None}
    assert c["buyback_yield"] == {"value": pytest.approx(MSFT_BUY_2026 / cap), "reason": None}
    assert c["shareholder_yield"] == {
        "value": pytest.approx((MSFT_DIV_2026 + MSFT_BUY_2026) / cap), "reason": None}


async def test_capital_return_without_market_cap_carries_its_reason(issuer_offline, no_price_keys):
    issuer_offline("MSFT")
    v = await _tool("vm_valuation", {"ticker": "MSFT", "as_of": "2026-07-29"})
    assert v["market_cap"] is None and v["market_cap_reason"] == "missing_price_credentials"
    c = v["capital_return"]
    for k in ("dividend_yield", "buyback_yield", "shareholder_yield"):
        assert c[k] == {"value": None, "reason": "missing_price_credentials"}


# ------------------------------------------------------------------ KEYS (aucun dividende tague)

async def test_keys_no_dividend_tag(issuer_offline):
    issuer_offline("KEYS")
    f = await _tool("vm_financials", {"ticker": "KEYS"})
    last = f["rows"][-1]
    assert last["fiscal_year_end"] == "2025-10-31"
    assert last["dividends_paid"] is None and last["dividends_paid_reason"] == "not_reported"
    assert last["buybacks"] == 375_000_000 and last["buybacks_reason"] is None
    assert all(r["dividends_paid"] is None for r in f["rows"])
    alloc = f["capital_allocation"][-1]
    assert alloc["payout_ratio"] == {"value": None, "reason": "missing_input"}
    assert alloc["shareholder_return_to_fcf"] == {"value": None, "reason": "missing_input"}
    assert last["ocf"] is not None and last["capex"] is not None
    expected = last["buybacks"] / (last["ocf"] - last["capex"])
    assert alloc["buybacks_to_fcf"]["value"] is not None
    assert alloc["buybacks_to_fcf"] == {"value": pytest.approx(expected), "reason": None}
    cap = 2.5e10
    c = (await _tool("vm_valuation", {"ticker": "KEYS", "as_of": "2026-06-30",
                                      "market_cap": cap}))["capital_return"]
    assert c["fiscal_year_end"] == "2025-10-31"
    assert c["dividend_yield"] == {"value": None, "reason": "dividends_not_reported"}     # S32.6
    assert c["buyback_yield"] == {"value": pytest.approx(375_000_000 / cap), "reason": None}
    assert c["shareholder_yield"]["value"] is None
    assert c["shareholder_yield"]["reason"] == "dividends_not_reported"


# ------------------------------------------------------------------ point in time

async def test_nvda_as_of_reads_nothing_filed_later(issuer_offline):
    issuer_offline("NVDA")
    as_of = "2024-09-15"
    d = await _tool("vm_financials", {"ticker": "NVDA", "as_of": as_of, "response_format": "detailed"})
    for r in d["rows"]:
        for name, src in r["sources"].items():
            assert src["filed"] <= as_of, (r["fiscal_year_end"], name)
        assert r["sources"]["dividends_paid"]["filed"] <= as_of
        assert r["sources"]["buybacks"]["filed"] <= as_of
    # FY2022 (clos le 2022-01-30) : rachats tagues 0 pour la premiere fois dans le 10-K du
    # 2023-02-24 ; au 2022-06-30 la valeur est donc inconnue
    early = _by_year((await _tool("vm_financials", {"ticker": "NVDA", "as_of": "2022-06-30"}))["rows"])
    assert early["2022-01-30"]["buybacks"] is None
    assert early["2022-01-30"]["buybacks_reason"] == "not_reported"
    assert early["2022-01-30"]["dividends_paid"] == 399_000_000
    later = _by_year((await _tool("vm_financials", {"ticker": "NVDA", "as_of": as_of}))["rows"])
    assert later["2022-01-30"]["buybacks"] == 0
    assert later["2022-01-30"]["buybacks_reason"] is None


# ------------------------------------------------------------------ GOOGL (dividende depuis 2024)

async def test_googl_dividends_as_tagged(googl_offline):
    rows = _by_year((await _tool("vm_financials", {"ticker": "GOOGL"}))["rows"])
    # PaymentsOfDividends : 0 tague (FY2016-2017, FY2022-2023 dans le 10-K de 2025), rien de
    # tague FY2018-FY2021, montants depuis FY2024
    expected = {"2016-12-31": 0, "2017-12-31": 0, "2018-12-31": None, "2019-12-31": None,
                "2020-12-31": None, "2021-12-31": None, "2022-12-31": 0, "2023-12-31": 0,
                "2024-12-31": 7_363_000_000, "2025-12-31": 10_049_000_000}
    assert {k: rows[k]["dividends_paid"] for k in expected} == expected
    for k, v in expected.items():
        assert rows[k]["dividends_paid_reason"] == (None if v is not None else "not_reported")
    assert rows["2023-12-31"]["buybacks"] == 61_504_000_000
    # au 2024-06-30, le 10-K de 2025 n'est pas depose : FY2022 et FY2023 restent inconnus
    pit = _by_year((await _tool("vm_financials", {"ticker": "GOOGL", "as_of": "2024-06-30"}))["rows"])
    assert pit["2022-12-31"]["dividends_paid"] is None
    assert pit["2023-12-31"]["dividends_paid_reason"] == "not_reported"


# ------------------------------------------------------------------ forme et non-regression

@pytest.mark.parametrize("ticker", ["MSFT", "GOOGL"])
async def test_existing_blocks_and_row_keys_unchanged(ticker, issuer_offline, googl_offline):
    if ticker == "MSFT":
        issuer_offline("MSFT")
    c = await _tool("vm_financials", {"ticker": ticker})
    d = await _tool("vm_financials", {"ticker": ticker, "response_format": "detailed"})
    for s in (c, d):
        assert {"buffett", "flags", "quarterly", "capital_allocation", "trends"} <= set(s)
    assert c["quarterly"] == d["quarterly"]
    assert c["capital_allocation"] == d["capital_allocation"] and c["trends"] == d["trends"]
    for r in c["rows"]:
        # 0.1.8 : entrees des scores et leurs raisons en forme concise, ajout seul
        # 0.1.13 : methode du CA et raison de excess_cash inconnu, ajout seul
        assert set(r) == (OLD_CONCISE_ROW_KEYS | NEW_ROW_KEYS | SCORE_ROW_KEYS | {"interest_expense", "interest_expense_reason", "sbc_method"}
                          | {"revenue_method", "excess_cash_reason", "revenue_doubtful",
                             "securities_method", "securities_note", "shares_method", "diluted_shares_latest_basis_reason", "capex_method", "capex_note", "capex_reason", "debt_reason", "debt_note", "debt_leases_inside",
                             "ebit_reason", "nopat_reason", "net_income_reason", "ocf_reason", "sbc_reason", "equity_reason"})                    # 0.1.15 et 0.1.19, ajout seul
    for r in d["rows"]:
        assert "no_balance_sheet_in_filing" not in r       # 0.1.38 D1: internal flag, served via debt_reason only
        # 0.1.8 : la ligne detaillee rend aussi gross_profit_method et les raisons des entrees
        # des scores, ajout seul
        assert set(r) == OLD_DETAILED_ROW_KEYS | {"dividends_paid_reason", "buybacks_reason",
                                                  "gross_profit_method", "total_assets_reason",
                                                  "retained_earnings_reason", "gross_profit_reason",
                                                  "ebit_reason", "nopat_reason", "net_income_reason", "ocf_reason", "sbc_reason", "equity_reason", "interest_expense_reason", "ppe_method", "diluted_shares_latest_basis_reason",
                                                  "capex_zero_proven",                                    # 0.1.19
                                                  "eps_split_factor_reason",                              # 0.1.31 (S42.2.4)
                                                  "sbc_method", "sbc_lines",                              # 0.1.31 (S43.2)
                                                  # 0.1.9 : methodes des replis Beneish et raisons
                                                  # des entrees Beneish, ajout seul
                                                  "depreciation_method", "sga_method", "receivables_method",
                                                  "receivables_reason", "ppe_net_reason",
                                                  "depreciation_reason", "sga_reason",
                                                  # 0.1.13 : methodes du CA et de la tresorerie, raison de
                                                  # excess_cash, ajout seul
                                                  "securities_method", "securities_lines", "securities_note",       # 0.1.15
                                                  "capex_method", "capex_note", "capex_lines", "capex_reason", "debt_reason", "debt_note", "debt_leases_inside",  # 0.1.18
                                                  "revenue_method", "cash_method", "excess_cash_reason",
                                                  "revenue_doubtful"}
        assert {"dividends_paid", "buybacks"} <= set(r["values"])
    assert {"dividends_paid", "buybacks"} <= set(CONCISE_FIELDS)
    v = await _tool("vm_valuation", {"ticker": ticker, "as_of": "2026-07-29", "market_cap": 3.0e12})
    assert "graham" in v and "capital_return" in v


@pytest.mark.parametrize("fmt", ["concise", "detailed"])
async def test_fifteen_years_fit(fmt, issuer_offline):
    issuer_offline("MSFT")
    s = await _tool("vm_financials", {"ticker": "MSFT", "years": 15, "response_format": fmt})
    assert "truncated" not in s and len(json_text(s)) <= MAX_RESPONSE_CHARS      # la mesure de fit
    assert s["trends"]["window_years"] == len(s["rows"])


async def test_new_blocks_have_exactly_the_descriptive_keys(issuer_offline):
    issuer_offline("MSFT")
    f = await _tool("vm_financials", {"ticker": "MSFT"})
    t = f["trends"]
    assert set(t) == TRENDS_KEYS
    for m in MEASURES:
        assert set(t[m]) == TREND_KEYS
    assert set(t["revenue_cagr"]) == {"value", "reason"}
    for a in f["capital_allocation"]:
        assert set(a) == ALLOCATION_KEYS
        assert set(a["payout_ratio"]) == set(a["shareholder_return_to_fcf"]) == {"value", "reason"}
        assert set(a["buybacks_to_fcf"]) == {"value", "reason"}
