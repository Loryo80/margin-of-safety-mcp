"""Libelles imprimes du bilan (REGISTER S44bis.1) : presentation + libelles de chaque role de bilan, fichiers et cache."""
from __future__ import annotations

import asyncio

import pytest
from test_cash_flow_labels import (
    CAPEX,
    GAAP,
    NAME,
    STD,
    TERSE,
    TEXTS,
    _Provider,
    lab,
    pre,
)

from value_machine.providers.sec_edgar import balance_sheet_labels as bl
from value_machine.providers.sec_edgar import instance, provider
from value_machine.providers.sec_edgar.balance_sheet_labels import fetch_labels
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode

SHEET = "http://x.com/role/ConsolidatedBalanceSheets"


def test_the_printed_label_of_each_line():
    """Libelle prefere, sinon standard ; une autre langue ignoree ; ligne sans libelle : vide, jamais devine."""
    sheets = bl.parse_labels(pre([(GAAP + CAPEX, TERSE), (GAAP + CAPEX, None), ("x.xsd#x_Own", TERSE)], role=SHEET), TEXTS)
    assert list(sheets) == [SHEET]
    assert sheets[SHEET][NAME] == ("Market approval", "Payments for Capital Improvements")
    assert sheets[SHEET]["x:Own"] == ("Own line",)
    assert bl.parse_labels(pre([("x.xsd#x_Z", TERSE)], role=SHEET), TEXTS)[SHEET]["x:Z"] == ("",)


def test_only_balance_sheets_and_live_arcs_count():
    assert bl.parse_labels(pre([(GAAP + CAPEX, TERSE)], role="http://x.com/role/CashFlows"), TEXTS) == {}
    prohibited = bl.parse_labels(pre([(GAAP + CAPEX, TERSE)], role=SHEET, use=' use="prohibited"'), TEXTS)
    assert NAME not in prohibited[SHEET]


def test_two_balance_sheets_stay_apart():
    one, two = pre([(GAAP + CAPEX, TERSE)], role=SHEET), pre([("x.xsd#x_Own", None)], role=SHEET + "2")
    both = one.replace(b"</linkbase>", two[two.index(b"<presentationLink"):])
    sheets = bl.parse_labels(both, TEXTS)
    assert sorted(sheets) == [SHEET, SHEET + "2"] and NAME not in sheets[SHEET + "2"]


@pytest.mark.parametrize("files", [(b"<a", TEXTS), (pre([]), b"<a")])
def test_unreadable_files(files):
    assert bl.parse_labels(*files) is None


def _fetch(monkeypatch, tmp_path, p):
    monkeypatch.setenv("VALUE_MACHINE_DISK_CACHE", "1")
    monkeypatch.setattr(instance, "cache_dir", lambda: tmp_path)
    monkeypatch.setattr(provider, "get_provider", lambda: p)
    return asyncio.run(fetch_labels(1, "0-1-2"))


def test_fetch_then_cache(monkeypatch, tmp_path):
    p = _Provider({"a_pre.xml": pre([(GAAP + CAPEX, TERSE)], role=SHEET), "a_lab.xml": TEXTS})
    first = _fetch(monkeypatch, tmp_path, p)
    assert first[SHEET][NAME] == ("Market approval",) and p.calls == ["index.json", "a_pre.xml", "a_lab.xml"]
    assert _fetch(monkeypatch, tmp_path, p) == first and len(p.calls) == 3
    monkeypatch.setattr(bl, "LABELS_VERSION", bl.LABELS_VERSION + 1)       # fichiers bruts : memoire du processus
    assert _fetch(monkeypatch, tmp_path, p) == first and p.calls[3:] == ["index.json"]


def test_one_schema_holding_both_is_read_once(monkeypatch, tmp_path):
    both = b'<schema xmlns="http://www.w3.org/2001/XMLSchema">' + pre([(GAAP + CAPEX, TERSE)], role=SHEET) + TEXTS + b"</schema>"
    p = _Provider({"a.xsd": both})
    assert _fetch(monkeypatch, tmp_path, p)[SHEET][NAME] == ("Market approval",) and p.calls == ["index.json", "a.xsd"]


def test_absence_is_cached_and_an_unreadable_file_never_is(monkeypatch, tmp_path):
    p = _Provider({"a_pre.xml": b"<a", "a_lab.xml": TEXTS})
    assert _fetch(monkeypatch, tmp_path, p) is None and _fetch(monkeypatch, tmp_path, p) is None
    assert p.calls == ["index.json", "a_pre.xml", "a_lab.xml", "index.json"]   # rien sur disque ; bruts en memoire
    p = _Provider({"a_pre.xml": b"<a"})                       # pas de fichier de libelles
    assert _fetch(monkeypatch, tmp_path, p) is None and _fetch(monkeypatch, tmp_path, p) is None and len(p.calls) == 1


def test_a_readable_file_with_an_unreadable_line_is_unknown_and_not_cached(monkeypatch, tmp_path):
    p = _Provider({"a_pre.xml": pre([("no-fragment", TERSE)], role=SHEET), "a_lab.xml": TEXTS})
    assert _fetch(monkeypatch, tmp_path, p) is None and not list(tmp_path.rglob("*.gz"))


def test_an_unreadable_listing_is_unknown_and_not_cached(monkeypatch, tmp_path):
    class Bad(_Provider):
        async def fetch(self, path, **kw):
            self.calls.append(path)
            return "{"
    p = Bad({})
    assert _fetch(monkeypatch, tmp_path, p) is None and _fetch(monkeypatch, tmp_path, p) is None and len(p.calls) == 2


def test_a_network_error_is_raised(monkeypatch, tmp_path):
    files = {"a_pre.xml": EdgarError(ErrorCode.UPSTREAM_ERROR, "x"), "a_lab.xml": lab([(GAAP + CAPEX, STD, "A", "en-US")])}
    with pytest.raises(EdgarError):
        _fetch(monkeypatch, tmp_path, _Provider(files))
