"""Memoire courte des fichiers bruts d'un depot (0.1.31) : une requete par fichier pour les trois lecteurs."""
from __future__ import annotations

import asyncio

import pytest
from test_cash_flow_labels import CAPEX, GAAP, TERSE, TEXTS, _Provider, pre

from value_machine.providers.sec_edgar import (
    balance_presentation,
    cash_flow_labels,
    instance,
    provider,
    raw_files,
)
from value_machine.providers.sec_edgar.balance_sheet_labels import (
    fetch_labels as sheet_labels,
)
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode

SHEET = "http://x.com/role/ConsolidatedBalanceSheets"


def _readers(monkeypatch, tmp_path, p):
    monkeypatch.setenv("VALUE_MACHINE_DISK_CACHE", "1")
    monkeypatch.setattr(instance, "cache_dir", lambda: tmp_path)
    monkeypatch.setattr(provider, "get_provider", lambda: p)

    async def all_three():
        return (await cash_flow_labels.fetch_labels(1, "0-1-2"), await balance_presentation.fetch_presentation(1, "0-1-2"),
                await sheet_labels(1, "0-1-2"))
    return asyncio.run(all_three())


def test_one_filing_one_request_per_file(monkeypatch, tmp_path):
    p = _Provider({"a_pre.xml": pre([(GAAP + CAPEX, TERSE)], role=SHEET), "a_lab.xml": TEXTS})
    got = _readers(monkeypatch, tmp_path, p)
    assert None not in got
    assert [c for c in p.calls if c != "index.json"] == ["a_pre.xml", "a_lab.xml"]


def test_a_failure_is_never_kept(monkeypatch, tmp_path):
    p = _Provider({"a_pre.xml": EdgarError(ErrorCode.TIMEOUT, "x"), "a_lab.xml": TEXTS})
    monkeypatch.setattr(provider, "get_provider", lambda: p)
    for _ in range(2):
        with pytest.raises(EdgarError):
            asyncio.run(raw_files.fetch("f", "a_pre.xml"))
    assert p.calls == ["a_pre.xml", "a_pre.xml"]


def test_only_the_last_files_are_kept(monkeypatch):
    p = _Provider({f"{i}_pre.xml": b"x" for i in range(raw_files.KEEP + 1)})
    monkeypatch.setattr(provider, "get_provider", lambda: p)
    for i in (*range(raw_files.KEEP + 1), raw_files.KEEP, 0):
        asyncio.run(raw_files.fetch("f", f"{i}_pre.xml"))
    assert p.calls == [*(f"{i}_pre.xml" for i in range(raw_files.KEEP + 1)), "0_pre.xml"]
