"""Libelles imprimes du tableau de flux (REGISTER S23.1) : presentation + libelles, fichiers et cache."""
from __future__ import annotations

import asyncio
import json

import pytest

from value_machine.providers.sec_edgar import cash_flow_labels as cl
from value_machine.providers.sec_edgar import instance, provider
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode

HEAD = ('<linkbase xmlns="http://www.xbrl.org/2003/linkbase" xmlns:xlink="http://www.w3.org/1999/xlink">')
GAAP = "http://xbrl.fasb.org/us-gaap/2025/elts/us-gaap-2025.xsd#us-gaap_"
TERSE, STD = "http://www.xbrl.org/2003/role/terseLabel", cl.STANDARD
CAPEX, INV = "PaymentsForCapitalImprovements", "NetCashProvidedByUsedInInvestingActivities"


def _loc(label, href):
    return f'<loc xlink:label="{label}" xlink:href="{href}"/>'


def pre(lines, total=INV, role="cf", use=""):
    """lines : [(href, role du libelle ou None)]"""
    body = _loc("root", "x.xsd#x_Abstract") + _loc("t", GAAP + total) + '<presentationArc xlink:from="root" xlink:to="t"/>'
    for i, (href, pref) in enumerate(lines):
        p = f' preferredLabel="{pref}"' if pref else ""
        body += _loc(f"l{i}", href) + f'<presentationArc xlink:from="root" xlink:to="l{i}"{p}{use}/>'
    return f'{HEAD}<presentationLink xlink:role="{role}">{body}</presentationLink></linkbase>'.encode()


def lab(rows, use=""):
    """rows : [(href, role, texte, langue)]"""
    body = ""
    for i, (href, role, text, lang) in enumerate(rows):
        body += (_loc(f"c{i}", href) + f'<label xlink:label="r{i}" xlink:role="{role}" xml:lang="{lang}">{text}</label>'
                 f'<labelArc xlink:from="c{i}" xlink:to="r{i}"{use}/>')
    return f"{HEAD}<labelLink>{body}</labelLink></linkbase>".encode()


TEXTS = lab([(GAAP + CAPEX, STD, "Payments for Capital Improvements", "en-US"), (GAAP + CAPEX, TERSE, " Market\n  approval ", "en-US"),
             (GAAP + CAPEX, TERSE, "Autorisation", "fr"), ("x.xsd#x_Own", STD, "Own line", "en-US")])
NAME = "us-gaap:" + CAPEX


def test_the_preferred_label_is_read():
    out = cl.parse_labels(pre([(GAAP + CAPEX, TERSE), ("x.xsd#x_Own", None)]), TEXTS)
    assert out[NAME] == ("Market approval",) and out["x:Own"] == ("Own line",)


def test_the_standard_label_is_the_default():
    other = "http://www.xbrl.org/2003/role/negatedLabel"
    for pref in (None, other):
        assert cl.parse_labels(pre([(GAAP + CAPEX, pref)]), TEXTS)[NAME] == ("Payments for Capital Improvements",)


def test_two_printed_labels_are_both_returned():
    assert len(cl.parse_labels(pre([(GAAP + CAPEX, TERSE), (GAAP + CAPEX, STD)]), TEXTS)[NAME]) == 2


def test_only_the_cash_flow_statement_counts():
    assert cl.parse_labels(pre([(GAAP + CAPEX, TERSE)], total="Assets"), TEXTS) is None
    assert cl.parse_labels(pre([(GAAP + CAPEX, TERSE)], total=INV + "ContinuingOperations"), TEXTS)[NAME]


def test_prohibited_arcs_are_ignored():
    assert cl.parse_labels(pre([(GAAP + CAPEX, TERSE)], use=' use="prohibited"'), TEXTS) is None
    assert cl.parse_labels(pre([(GAAP + CAPEX, TERSE)]), lab([(GAAP + CAPEX, TERSE, "a", "en")], use=' use="prohibited"')) is None


@pytest.mark.parametrize("bad", [b"", b"<html/>", b"<a"])
def test_unreadable_files(bad):
    good = pre([(GAAP + CAPEX, TERSE)])
    assert cl.parse_labels(bad, TEXTS) is None and cl.parse_labels(good, bad) is None


def test_locate():
    assert cl.locate(["a_pre.xml", "a.xsd"], "_pre.xml") == "a_pre.xml"
    assert cl.locate(["A.XSD", "a.htm"], "_pre.xml") == "A.XSD"
    assert cl.locate(["a_pre.xml", "b_pre.xml", "a.xsd"], "_pre.xml") is None
    assert cl.locate(["a.xsd", "b.xsd"], "_lab.xml") is None and cl.locate([], "_lab.xml") is None


class _Provider:
    def __init__(self, files, names=None):
        self.files, self.names, self.calls = files, names or list(files), []

    async def fetch(self, path, **kw):
        name = path.rsplit("/", 1)[1]
        self.calls.append(name)
        if name == "index.json":
            return json.dumps({"directory": {"item": [{"name": n} for n in self.names]}})
        if isinstance(self.files[name], Exception):
            raise self.files[name]
        return self.files[name].decode()


def _fetch(monkeypatch, tmp_path, p):
    monkeypatch.setenv("VALUE_MACHINE_DISK_CACHE", "1")
    monkeypatch.setattr(instance, "cache_dir", lambda: tmp_path)
    monkeypatch.setattr(provider, "get_provider", lambda: p)
    return asyncio.run(cl.fetch_labels(1, "0-1-2"))


def test_fetch_then_cache(monkeypatch, tmp_path):
    p = _Provider({"a_pre.xml": pre([(GAAP + CAPEX, TERSE)]), "a_lab.xml": TEXTS})
    first = _fetch(monkeypatch, tmp_path, p)
    assert first[NAME] == ("Market approval",) and p.calls == ["index.json", "a_pre.xml", "a_lab.xml"]
    assert _fetch(monkeypatch, tmp_path, p) == first and len(p.calls) == 3
    monkeypatch.setattr(cl, "LABELS_VERSION", cl.LABELS_VERSION + 1)       # fichiers bruts : memoire du processus
    assert _fetch(monkeypatch, tmp_path, p) == first and p.calls[3:] == ["index.json"]


def test_one_schema_holding_both_is_read_once(monkeypatch, tmp_path):
    both = (b'<schema xmlns="http://www.w3.org/2001/XMLSchema">' + pre([(GAAP + CAPEX, TERSE)]) + TEXTS + b"</schema>")
    p = _Provider({"a.xsd": both})
    assert _fetch(monkeypatch, tmp_path, p)[NAME] == ("Market approval",) and p.calls == ["index.json", "a.xsd"]


def test_missing_or_unreadable_is_none_and_not_cached(monkeypatch, tmp_path):
    assert _fetch(monkeypatch, tmp_path, _Provider({"a_pre.xml": b"<a"})) is None
    p = _Provider({"a_pre.xml": b"<a", "a_lab.xml": TEXTS})
    assert _fetch(monkeypatch, tmp_path, p) is None and _fetch(monkeypatch, tmp_path, p) is None
    assert p.calls == ["index.json", "a_pre.xml", "a_lab.xml", "index.json"]   # rien sur disque ; bruts en memoire


def test_a_network_error_is_raised(monkeypatch, tmp_path):
    with pytest.raises(EdgarError):
        _fetch(monkeypatch, tmp_path, _Provider({"a_pre.xml": EdgarError(ErrorCode.UPSTREAM_ERROR, "x"), "a_lab.xml": TEXTS}))
