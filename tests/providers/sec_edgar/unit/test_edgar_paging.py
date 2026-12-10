"""Pages de ``filings`` et ``insider_transactions`` (0.1.14) : rien de saute, rien de double."""
from __future__ import annotations

from datetime import date

import pytest

from value_machine.providers.sec_edgar import service


@pytest.fixture(autouse=True)
def frozen_today(monkeypatch):
    monkeypatch.setattr(service, "_today", lambda: date(2026, 7, 25))


@pytest.fixture
def nvda(patched_fetch, fixture):
    patched_fetch({
        "company_tickers.json": fixture("company_tickers.json"),
        "submissions/CIK0001045810.json": fixture("submissions_nvda.json"),
        "wf-form4_176.xml": fixture("form4.xml"),
        "wf-form4_177.xml": fixture("form4.xml"),
    })


async def test_filings_pages_joined_give_the_whole_list(nvda):
    whole = await service.filings("NVDA", months=6)
    total = whole["filings_matched"]
    assert total >= 3 and (whole["page"], whole["pages"], whole["reason"]) == (1, 1, None)
    size = total - 1                                              # derniere page partielle : une ligne
    first, last = [await service.filings("NVDA", months=6, limit=size, page=p) for p in (1, 2)]
    assert first["filings"] + last["filings"] == whole["filings"]
    assert (first["filings_shown"], last["filings_shown"]) == (size, 1)
    for p in (first, last):
        assert p["pages"] == 2 and p["reason"] is None
        assert p["truncated"] is True and p["filings_matched"] == total


async def test_filings_exact_multiple_has_no_empty_last_page(nvda):
    total = (await service.filings("NVDA", months=6))["filings_matched"]
    assert (await service.filings("NVDA", months=6, limit=total))["pages"] == 1
    assert (await service.filings("NVDA", months=6, limit=1))["pages"] == total


async def test_filings_page_after_the_last_is_empty_with_a_reason(nvda):
    r = await service.filings("NVDA", months=6, page=2)
    assert r["filings"] == [] and r["filings_shown"] == 0
    assert (r["page"], r["pages"], r["reason"], r["truncated"]) == (2, 1, "page_out_of_range", True)


async def test_no_filing_is_one_empty_page_without_a_paging_reason(nvda):
    r = await service.filings("NVDA", forms=["25"], months=6)
    assert r["filings"] == [] and (r["pages"], r["reason"], r["truncated"]) == (1, None, False)


@pytest.mark.parametrize("fmt, cap", [("concise", "_MAX_CONCISE_TRANSACTIONS"),
                                      ("detailed", "_MAX_DETAILED_TRANSACTIONS")])
async def test_insider_pages_joined_give_every_row_read(nvda, monkeypatch, fmt, cap):
    whole = await service.insider_transactions("NVDA", months=3, response_format=fmt)
    assert whole["transactions_total"] == 6 and (whole["page"], whole["pages"], whole["reason"]) == (1, 1, None)
    assert "transactions_note" not in whole
    monkeypatch.setattr(service, cap, 4)
    pages = [await service.insider_transactions("NVDA", months=3, response_format=fmt, page=p) for p in (1, 2)]
    assert [len(p["transactions"]) for p in pages] == [p["transactions_shown"] for p in pages] == [4, 2]
    assert pages[0]["transactions"] + pages[1]["transactions"] == whole["transactions"]
    for p in pages:
        assert p["pages"] == 2 and p["summary"] == whole["summary"] and p["transactions_total"] == 6
        assert "page" in p["transactions_note"]
    after = await service.insider_transactions("NVDA", months=3, response_format=fmt, page=3)
    assert after["transactions"] == [] and after["reason"] == "page_out_of_range" and after["summary"] == whole["summary"]


async def test_insiders_without_row_cap_are_one_page(nvda):
    r = await service.insider_transactions("NVDA", months=3, response_format="detailed", max_rows=None)
    assert (r["pages"], r["transactions_shown"]) == (1, 6)


async def test_insiders_none_in_window(nvda):
    r = await service.insider_transactions("NVDA", months=0.01)
    assert r["transactions"] == [] and (r["pages"], r["reason"]) == (1, None)


def test_concise_page_size_is_unchanged():
    assert (service._MAX_CONCISE_TRANSACTIONS, service._MAX_DETAILED_TRANSACTIONS) == (25, 100)
