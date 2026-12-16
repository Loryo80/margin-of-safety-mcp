"""Emetteurs reels (MSFT, JPM, CHKP) hors reseau : bloc graham et latest_10q de bout en bout.

Valeurs epinglees lues dans tests/fixtures/<ticker>_filings.json (depots reels de la SEC),
chacune relue une fois contre l'index des depots de l'emetteur sur EDGAR.
Donnees chargees par la fabrique issuer_offline : msft_companyfacts.json.gz, msft_filings.json,
jpm_companyfacts.json.gz, jpm_filings.json, chkp_companyfacts.json.gz, chkp_filings.json.
"""
from datetime import date

import pytest
from mcp_helpers import call

from value_machine.providers.fred import service as fred


@pytest.fixture(autouse=True)
def dgs10(monkeypatch):
    async def obs(series, t):
        return (4.0, date(2026, 1, 2))
    monkeypatch.setattr(fred, "observation_before", obs)


async def _tool(name, args):
    r = await call(name, args)
    assert not r.is_error, r.content
    return r.structured_content


def _null_has_reason(graham):
    """Toute mesure nulle porte une raison non nulle (aucun 0 invente)."""
    measured = [k for k in graham if f"{k}_reason" in graham]
    assert measured
    for k in measured:
        if graham[k] is None:
            assert graham[f"{k}_reason"], k


async def test_msft_ten_q_after_december_quarter(issuer_offline):
    issuer_offline("MSFT")
    # 10-Q du trimestre clos le 2025-12-31 depose le 2026-01-28 ; le suivant le 2026-04-29
    args = {"ticker": "MSFT", "as_of": "2026-02-15", "market_cap": 3.0e12}
    v = await _tool("vm_valuation", args)
    assert v["latest_10q"] == {"form": "10-Q", "filed": "2026-01-28", "period_end": "2025-12-31",
                               "accession": "0001193125-26-027207"}
    assert v["latest_10q_reason"] is None
    g = v["graham"]
    assert g["pe"] is not None and g["pb"] is not None
    assert g["pe_price"] == v["implied_price"]
    _null_has_reason(g)
    f = await _tool("vm_financials", {"ticker": "MSFT", "as_of": "2026-02-15"})
    assert f["rows"][-1]["fiscal_year_end"].endswith("-06-30")
    assert f["latest_10q"]["accession"] == "0001193125-26-027207"


async def test_msft_no_ten_q_on_day_of_annual_report(issuer_offline):
    issuer_offline("MSFT")
    # 10-K du 2026-07-29 ; le 10-Q du T3 (depose le 2026-04-29) est anterieur, donc exclu
    v = await _tool("vm_valuation", {"ticker": "MSFT", "as_of": "2026-07-29", "market_cap": 3.0e12})
    assert v["latest_10q"] is None
    assert v["latest_10q_reason"] == "none_filed_after_last_annual"


async def test_jpm_bank_has_book_value_but_no_epv(issuer_offline):
    issuer_offline("JPM")
    # 10-Q du trimestre clos le 2026-09-30 depose le 2026-11-03
    v = await _tool("vm_valuation", {"ticker": "JPM", "as_of": "2026-11-20", "market_cap": 8.0e11})
    # S31.2 : la fixture JPM est un extrait de 26 tags sans Deposits ni InterestIncomeExpenseNet : financial_other
    assert "financial_other" in v["warnings"] and "financial_sector_out_of_model" not in v["warnings"]
    assert v["epv"]["reason"] == "financial_sector_out_of_model" and v["epv"]["equity"] is None
    g = v["graham"]
    assert g["pb"] is not None
    _null_has_reason(g)
    assert v["latest_10q"] == {"form": "10-Q", "filed": "2026-11-03", "period_end": "2026-09-30",
                               "accession": "0001628280-26-069523"}


async def test_chkp_foreign_filer(issuer_offline):
    issuer_offline("CHKP")
    f = await _tool("vm_financials", {"ticker": "CHKP", "as_of": "2026-06-30"})
    assert f["rows"]
    assert f["latest_10q"] is None and f["latest_10q_reason"] == "foreign_annual_filer"
    v = await _tool("vm_valuation", {"ticker": "CHKP", "as_of": "2026-06-30", "market_cap": 2.5e10})
    assert v["latest_10q_reason"] == "foreign_annual_filer"
    assert v["graham"]["pb"] is not None
    _null_has_reason(v["graham"])
    for s in (f, v):                                                   # REGISTER S47.5 et S47.7
        assert "annual_figures_only" in s["warnings"] and "issuer_profile" not in s
    assert v["inputs"]["debt_older_than_latest_10q"] is None
    assert v["inputs"]["debt_older_than_latest_10q_reason"] == "foreign_annual_filer"


async def test_googl_price_gives_unchecked_share_count(googl_offline, monkeypatch):
    from value_machine.providers.prices import alpaca, pit

    async def no_split(symbol, start, end):
        return [pit.Bar(start, 100.0), pit.Bar(end, 100.0)]
    monkeypatch.setattr(alpaca, "fetch_bars", no_split)
    v = await _tool("vm_valuation", {"ticker": "GOOGL", "as_of": "2025-06-30", "price": 180.0})
    assert "share_count_unchecked" in v["warnings"]
    assert v["graham"]["pe_price"] == pytest.approx(180.0)
