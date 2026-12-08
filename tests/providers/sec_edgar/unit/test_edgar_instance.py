"""instance : faits XBRL avec dimensions, localisation dans l'index, cache disque."""
from __future__ import annotations

import asyncio
import gzip
import json
from datetime import date

import pytest

from value_machine.providers.sec_edgar import instance
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode

XML = b"""<?xml version="1.0" encoding="utf-8"?>
<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:xbrldi="http://xbrl.org/2006/xbrldi"
  xmlns:us-gaap="http://fasb.org/us-gaap/2025" xmlns:iso4217="http://www.xbrl.org/2003/iso4217"
  xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:abc="http://abc.com/20260630">
 <xbrli:context id="i"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier></xbrli:entity>
  <xbrli:period><xbrli:instant>2026-06-30</xbrli:instant></xbrli:period></xbrli:context>
 <xbrli:context id="i_cur"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier>
  <xbrli:segment><xbrldi:explicitMember dimension="us-gaap:BalanceSheetLocationAxis">us-gaap:OtherCurrentLiabilitiesMember</xbrldi:explicitMember></xbrli:segment></xbrli:entity>
  <xbrli:period><xbrli:instant>2026-06-30</xbrli:instant></xbrli:period></xbrli:context>
 <xbrli:context id="d"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier></xbrli:entity>
  <xbrli:period><xbrli:startDate>2025-07-01</xbrli:startDate><xbrli:endDate>2026-06-30</xbrli:endDate></xbrli:period></xbrli:context>
 <xbrli:context id="f"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier></xbrli:entity>
  <xbrli:period><xbrli:forever/></xbrli:period></xbrli:context>
 <xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
 <xbrli:unit id="eps"><xbrli:divide><xbrli:unitNumerator><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unitNumerator>
  <xbrli:unitDenominator><xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unitDenominator></xbrli:divide></xbrli:unit>
 <us-gaap:FinanceLeaseLiability contextRef="i" unitRef="usd" decimals="-6">100000000</us-gaap:FinanceLeaseLiability>
 <us-gaap:FinanceLeaseLiability contextRef="i_cur" unitRef="usd" decimals="-6">10000000</us-gaap:FinanceLeaseLiability>
 <us-gaap:EarningsPerShareDiluted contextRef="d" unitRef="eps" decimals="2">1.5</us-gaap:EarningsPerShareDiluted>
 <us-gaap:Revenues contextRef="d" unitRef="usd" xsi:nil="true"/>
 <us-gaap:Revenues contextRef="f" unitRef="usd">5</us-gaap:Revenues>
 <abc:CustomCapex contextRef="d" unitRef="usd">7</abc:CustomCapex>
 <us-gaap:TextBlock contextRef="d">not a number</us-gaap:TextBlock>
</xbrli:xbrl>"""


def test_parse_instance_keeps_dimensions_units_and_periods():
    facts = instance.parse_instance(XML)
    by = {(f.name, f.dims): f for f in facts}
    total = by[("FinanceLeaseLiability", ())]
    assert (total.value, total.unit, total.start, total.end) == (1e8, "USD", None, date(2026, 6, 30))
    cur = by[("FinanceLeaseLiability", (("us-gaap:BalanceSheetLocationAxis", "us-gaap:OtherCurrentLiabilitiesMember"),))]
    assert cur.value == 1e7
    eps = by[("EarningsPerShareDiluted", ())]
    assert (eps.unit, eps.start) == ("USD/shares", date(2025, 7, 1))
    assert by[("CustomCapex", ())].taxonomy == "http://abc.com/20260630"
    assert not any(f.name in ("Revenues", "TextBlock") for f in facts)   # nil, forever, texte


def test_unparseable_xml_is_a_parse_error():
    with pytest.raises(EdgarError) as e:
        instance.parse_instance(b"<not-closed")
    assert e.value.code is ErrorCode.PARSE_FAILED


def test_a_missing_unit_is_a_parse_error():
    with pytest.raises(EdgarError):
        instance.parse_instance(XML.replace(b'unitRef="eps"', b'unitRef="nope"'))


@pytest.mark.parametrize("names,expected", [
    (["msft-20260630.htm", "msft-20260630_htm.xml", "FilingSummary.xml"], "msft-20260630_htm.xml"),
    (["goog-20151231.xml", "goog-20151231_cal.xml", "goog-20151231_lab.xml", "FilingSummary.xml"],
     "goog-20151231.xml"),
    (["a_htm.xml", "b_htm.xml"], None),                    # ambigu : jamais devine
    (["x-20200101.xml", "y-20200101.xml"], None),
    (["report.htm", "FilingSummary.xml"], None),
])
def test_locate_instance(names, expected):
    assert instance.locate_instance(names) == expected


def test_fetch_instance_caches_on_disk_and_reads_the_cache(patched_fetch, monkeypatch, tmp_path):
    monkeypatch.setenv(instance.CACHE_ENV, str(tmp_path))
    index = json.dumps({"directory": {"item": [{"name": "abc-20260630_htm.xml"}, {"name": "abc.htm"}]}})
    calls = patched_fetch({"index.json": index, "abc-20260630_htm.xml": XML.decode()})
    first = asyncio.run(instance.fetch_instance(42, "0000000042-26-000001"))
    assert len(calls) == 2 and len(first) == 4
    assert (tmp_path / "sec_instances" / "42" / "0000000042-26-000001.xml.gz").is_file()
    again = asyncio.run(instance.fetch_instance(42, "0000000042-26-000001"))
    assert again == first and len(calls) == 2                     # aucun nouvel appel reseau


def test_an_invalid_instance_is_not_cached(patched_fetch, monkeypatch, tmp_path):
    monkeypatch.setenv(instance.CACHE_ENV, str(tmp_path))
    index = json.dumps({"directory": {"item": [{"name": "abc-20260630_htm.xml"}]}})
    patched_fetch({"index.json": index, "abc-20260630_htm.xml": "<broken"})
    with pytest.raises(EdgarError):
        asyncio.run(instance.fetch_instance(42, "0000000042-26-000001"))
    assert not list(tmp_path.rglob("*.gz"))


def test_a_filing_without_instance_returns_none(patched_fetch, monkeypatch, tmp_path):
    monkeypatch.setenv(instance.CACHE_ENV, str(tmp_path))
    patched_fetch({"index.json": json.dumps({"directory": {"item": [{"name": "doc.htm"}]}})})
    assert asyncio.run(instance.fetch_instance(42, "0000000042-26-000001")) is None


def test_a_malformed_index_is_a_parse_error(patched_fetch, monkeypatch, tmp_path):
    monkeypatch.setenv(instance.CACHE_ENV, str(tmp_path))
    patched_fetch({"index.json": "{}"})
    with pytest.raises(EdgarError):
        asyncio.run(instance.fetch_instance(42, "0000000042-26-000001"))


@pytest.mark.slow
def test_real_msft_instance_if_present():
    from pathlib import Path

    from value_machine.quant import normalizer as nz
    p = Path(__file__).resolve().parents[4] / "data" / "raw" / "msft_instance.xml.gz"
    if not p.is_file():
        pytest.skip("instance MSFT locale absente")
    facts = instance.parse_instance(gzip.decompress(p.read_bytes()))
    assert nz.finance_lease_split(facts, date(2026, 6, 30)) == (4_290e6, 62_304e6)


def test_extracted_facts_roundtrip_exactly(tmp_path):
    from datetime import date as _d

    from value_machine.providers.sec_edgar import instance as inst
    facts = [inst.InstanceFact("FinanceLeaseLiability", "us-gaap", 1.5e9, "USD", None, _d(2025, 6, 30),
                               (("us-gaap:BalanceSheetLocationAxis", "us-gaap:OtherLiabilitiesCurrentMember"),)),
             inst.InstanceFact("Revenues", "http://x.com/ext", 3.0, "USD", _d(2024, 7, 1), _d(2025, 6, 30))]
    p = tmp_path / "a.facts.json.gz"
    inst._dump_facts(p, facts)
    assert inst._load_facts(p) == facts
    p.write_bytes(b"corrompu")
    assert inst._load_facts(p) is None
