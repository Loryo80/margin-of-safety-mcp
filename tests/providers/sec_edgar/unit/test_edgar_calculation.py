"""calculation : structure de calcul d'un depot (REGISTER, serveur MCP 0.1.15, S2), hors reseau."""
from __future__ import annotations

import asyncio
import json

import pytest

from value_machine.providers.sec_edgar import calculation as calc
from value_machine.providers.sec_edgar import provider
from value_machine.providers.sec_edgar.calculation import Arc, Role
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode

US = "http://fasb.org/us-gaap/2025/elts/us-gaap-2025.xsd"
HEAD = ('<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase" '
        'xmlns:xlink="http://www.w3.org/1999/xlink">')


def loc(label, href):
    return f'<link:loc xlink:type="locator" xlink:href="{href}" xlink:label="{label}"/>'


def arc(a, b, weight="1.0", use=None):
    extra = f' use="{use}"' if use else ""
    return f'<link:calculationArc xlink:type="arc" xlink:from="{a}" xlink:to="{b}" weight="{weight}"{extra}/>'


def link(role, *parts):
    return f'<link:calculationLink xlink:type="extended" xlink:role="{role}">{"".join(parts)}</link:calculationLink>'


def doc(*links):
    return (HEAD + "".join(links) + "</link:linkbase>").encode("utf-8")


BS = link("http://x/role/BS", loc("t", f"{US}#us-gaap_AssetsCurrent"),
          loc("c", f"{US}#us-gaap_CashAndCashEquivalentsAtCarryingValue"), loc("e", "nee-20251231.xsd#nee_Foo_Bar"),
          arc("t", "c"), arc("t", "e", "-1"))
EXPECTED = [Role("http://x/role/BS", (
    Arc("us-gaap:AssetsCurrent", "us-gaap:CashAndCashEquivalentsAtCarryingValue", 1.0, False),
    Arc("us-gaap:AssetsCurrent", "nee:Foo_Bar", -1.0, False)))]


def test_parse_reads_roles_arcs_weights_and_qualified_names():
    assert calc.parse_calculation(doc(BS)) == EXPECTED


def test_parse_flags_prohibited_arcs_and_unreadable_weights():
    x = doc(link("r", loc("a", f"{US}#us-gaap_A"), loc("b", f"{US}#us-gaap_B"),
                 arc("a", "b", use="prohibited"), arc("a", "b", "abc")))
    assert calc.parse_calculation(x) == [Role("r", (Arc("us-gaap:A", "us-gaap:B", 1.0, True),
                                                    Arc("us-gaap:A", "us-gaap:B", None, False)))]


def test_parse_refuses_non_finite_weights():
    x = doc(link("r", loc("a", f"{US}#us-gaap_A"), loc("b", f"{US}#us-gaap_B"), arc("a", "b", "nan"), arc("a", "b", "inf")))
    assert [a.weight for a in calc.parse_calculation(x)[0].arcs] == [None, None]


def test_parse_merges_links_of_the_same_role():
    one = link("r", loc("a", f"{US}#us-gaap_A"), loc("b", f"{US}#us-gaap_B"), arc("a", "b"))
    two = link("r", loc("a", f"{US}#us-gaap_A"), loc("c", f"{US}#us-gaap_C"), arc("a", "c"))
    roles = calc.parse_calculation(doc(one, two, link("s", loc("a", f"{US}#us-gaap_A"), loc("b", f"{US}#us-gaap_B"), arc("a", "b"))))
    assert [(r.uri, len(r.arcs)) for r in roles] == [("r", 2), ("s", 1)]


def test_us_gaap_means_the_fasb_schema_not_a_prefix_someone_chose():
    x = doc(link("r", loc("a", "abc-2025.xsd#us-gaap_AssetsCurrent"), loc("b", f"{US}#us-gaap_B"), arc("a", "b")))
    assert calc.parse_calculation(x)[0].arcs[0].parent == "ext:AssetsCurrent"


@pytest.mark.parametrize("xml", [
    b"<not closed", b"", doc(),                                                 # casse, vide, aucun calculationLink
    doc(link("r", loc("a", f"{US}#us-gaap_A"), arc("a", "missing"))),           # etiquette inconnue
    doc(link("r", loc("a", f"{US}"), loc("b", f"{US}#us-gaap_B"), arc("a", "b"))),          # href sans fragment
    doc(link("r", loc("a", f"{US}#nounderscore"), loc("b", f"{US}#us-gaap_B"), arc("a", "b"))),
])
def test_unreadable_structure_is_none(xml):
    assert calc.parse_calculation(xml) is None


def test_parse_finds_links_embedded_in_a_schema():
    xsd = (b'<xsd:schema xmlns:xsd="http://www.w3.org/2001/XMLSchema"><xsd:annotation><xsd:appinfo>'
           + doc(BS) + b"</xsd:appinfo></xsd:annotation></xsd:schema>")
    assert calc.parse_calculation(xsd) == EXPECTED


@pytest.mark.parametrize("names, expected", [
    (["a-2025.xsd", "a-2025_cal.xml", "a-2025_htm.xml"], "a-2025_cal.xml"),
    (["a-2025.xsd", "A-2025_CAL.XML"], "A-2025_CAL.XML"),
    (["a-2025.xsd", "a_cal.xml", "b_cal.xml"], None),             # multiple : jamais devine, pas de repli
    (["a-2025.xsd", "a-2025_htm.xml"], "a-2025.xsd"),             # repli sur l'unique schema
    (["a.xsd", "b.xsd"], None), (["a-2025_htm.xml"], None), ([], None),
])
def test_locate_calculation(names, expected):
    assert calc.locate_calculation(names) == expected


# ------------------------------------------------------------------ telechargement + cache
class FakeProvider:
    def __init__(self, files, fail=None):
        self.files, self.fail, self.calls = files, fail, []

    async def fetch(self, path, *, host="data", fresh_ttl, store=True):
        self.calls.append((path.rsplit("/", 1)[-1], host, store))
        if self.fail is not None:
            raise self.fail
        name = path.rsplit("/", 1)[-1]
        if name == "index.json":
            return json.dumps({"directory": {"item": [{"name": n} for n in self.files]}})
        return self.files[name]


@pytest.fixture
def fake(monkeypatch, tmp_path):
    monkeypatch.setenv("VALUE_MACHINE_CACHE", str(tmp_path))

    def install(files, fail=None):
        p = FakeProvider(files, fail)
        monkeypatch.setattr(provider, "get_provider", lambda: p)
        return p
    return install


def fetch(cik=753308, accession="0000753308-26-000015"):
    return asyncio.run(calc.fetch_calculation(cik, accession))


def test_fetch_reads_the_calculation_file_from_the_filing_folder(fake):
    p = fake({"nee_cal.xml": doc(BS).decode(), "nee.xsd": "<x/>"})
    assert fetch() == EXPECTED
    assert p.calls == [("index.json", "www", True), ("nee_cal.xml", "www", False)]


def test_fetch_is_served_from_disk_the_second_time_absence_included(fake):
    p = fake({"nee_cal.xml": doc(BS).decode()})
    assert fetch() == EXPECTED and fetch() == EXPECTED and len(p.calls) == 2
    q = fake({"nee_htm.xml": "<x/>"})
    assert fetch(accession="0000753308-25-000001") is None and fetch(accession="0000753308-25-000001") is None
    assert len(q.calls) == 1


def test_fetch_falls_back_to_the_schema_only_when_it_holds_links(fake):
    fake({"nee.xsd": doc(BS).decode()})
    assert fetch() == EXPECTED
    fake({"nee.xsd": "<xsd:schema xmlns:xsd='http://www.w3.org/2001/XMLSchema'/>"})
    assert fetch(accession="0000753308-25-000002") is None


def test_unreadable_calculation_file_is_unknown_without_falling_back_to_the_schema(fake):
    fake({"nee_cal.xml": "<broken", "nee.xsd": doc(BS).decode()})
    assert fetch() is None


def test_corrupt_or_other_version_cache_is_fetched_again(fake, tmp_path):
    p = fake({"nee_cal.xml": doc(BS).decode()})
    fetch()
    path = calc._cache_path(753308, "0000753308-26-000015")
    assert path.is_file() and tmp_path in path.parents
    path.write_bytes(b"corrompu")
    assert fetch() == EXPECTED and len(p.calls) == 4
    calc._dump(path, EXPECTED, version=calc.CALC_VERSION + 1)
    assert fetch() == EXPECTED and len(p.calls) == 6


def test_network_error_is_raised_and_nothing_is_cached(fake):
    fake({}, fail=EdgarError(ErrorCode.UPSTREAM_ERROR, "down"))
    with pytest.raises(EdgarError):
        fetch()
    p = fake({"nee_cal.xml": doc(BS).decode()})
    assert fetch() == EXPECTED and len(p.calls) == 2


def test_unreadable_folder_index_is_unknown_and_not_cached(fake, monkeypatch):
    p = fake({"nee_cal.xml": doc(BS).decode()})
    real = p.fetch

    async def broken(path, **kw):
        return "{" if path.endswith("index.json") else await real(path, **kw)
    monkeypatch.setattr(p, "fetch", broken)
    assert fetch() is None
    monkeypatch.setattr(p, "fetch", real)
    assert fetch() == EXPECTED


# ------------------------------------------------------------------ revision S12 : jamais d'echec garde en cache
@pytest.mark.parametrize("bad", ["<broken", "", "<html><body>Too many requests</body></html>",
                                 doc(link("r", loc("a", f"{US}#us-gaap_A"), arc("a", "missing"))).decode()])
def test_unreadable_calculation_file_is_not_cached(fake, bad):
    fake({"nee_cal.xml": bad})
    assert fetch() is None
    p = fake({"nee_cal.xml": doc(BS).decode()})
    assert fetch() == EXPECTED and len(p.calls) == 2


def test_readable_schema_without_links_is_cached_as_absent(fake):
    p = fake({"nee.xsd": "<xsd:schema xmlns:xsd='http://www.w3.org/2001/XMLSchema'/>"})
    assert fetch() is None and fetch() is None and len(p.calls) == 2


def test_unknown_encoding_is_unreadable_not_a_crash():
    assert calc.parse_calculation(b'<?xml version="1.0" encoding="x-nope"?>' + doc(BS)) is None
