"""Archive XBRL d'un depot (0.1.36, REGISTER S51.3) : une requete au lieu d'une par fichier ; sans archive, lecture fichier par fichier."""
from __future__ import annotations

import asyncio
import io
import json
import zipfile

import httpx
import pytest
from test_cash_flow_labels import CAPEX, GAAP, TERSE, TEXTS, pre

from tests.providers.sec_edgar.unit.test_edgar_instance import XML
from value_machine.providers.sec_edgar import (
    balance_presentation,
    calculation,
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
PRE = pre([(GAAP + CAPEX, TERSE)], role=SHEET)
OLD, NEW = "0000000042-15-000001", "0000000042-26-000001"
LINKS = {"a-1_pre.xml": PRE, "a-1_lab.xml": TEXTS, "a-1_cal.xml": b"<linkbase/>", "a-1.xsd": b"<schema/>"}


def packed(files: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return out.getvalue()


class Sec:
    def __init__(self, files: dict[str, bytes], archive):
        self.files, self.archive, self.calls = files, archive, []

    async def fetch(self, path, **kw):
        name = path.rsplit("/", 1)[1]
        self.calls.append(name)
        if name == "index.json":
            return json.dumps({"directory": {"item": [{"name": n} for n in self.files]}})
        return self.files[name].decode()

    async def fetch_bytes(self, path, **kw):
        self.calls.append(path.rsplit("/", 1)[1])
        if isinstance(self.archive, Exception):
            raise self.archive
        return self.archive


@pytest.fixture
def sec(monkeypatch, tmp_path, real_archive):
    monkeypatch.setenv("VALUE_MACHINE_DISK_CACHE", "1")
    monkeypatch.setenv("VALUE_MACHINE_CACHE", str(tmp_path))

    def install(files, archive):
        p = Sec(files, archive)
        monkeypatch.setattr(provider, "get_provider", lambda: p)
        return p
    return install


def read_all(accession):
    async def go():
        return (await calculation.fetch_calculation(42, accession), await instance.fetch_instance(42, accession),
                await cash_flow_labels.fetch_labels(42, accession), await balance_presentation.fetch_presentation(42, accession),
                await sheet_labels(42, accession))
    return asyncio.run(go())


def test_an_old_filing_takes_one_request(sec):
    files = {**LINKS, "a-20150630.xml": XML}
    p = sec(files, packed(files))
    got = read_all(OLD)
    assert p.calls == [f"{OLD}-xbrl.zip"]
    assert got[1] == instance.parse_instance(XML) and None not in got[1:]


def test_an_inline_filing_takes_three(sec):
    p = sec({**LINKS, "a-20260630_htm.xml": XML}, packed({**LINKS, "a-20260630.htm": b"<html/>"}))
    assert None not in read_all(NEW)[1:]
    assert p.calls == [f"{NEW}-xbrl.zip", "index.json", "a-20260630_htm.xml"]


def test_an_old_instance_read_first_still_uses_the_archive(sec):
    files = {**LINKS, "a-20150630.xml": XML}
    p = sec(files, packed(files))
    assert asyncio.run(instance.fetch_instance(42, OLD)) and p.calls == [f"{OLD}-xbrl.zip"]


def test_a_recent_instance_alone_does_not_ask_for_the_archive(sec):
    p = sec({"a-20260630_htm.xml": XML}, packed({}))
    assert asyncio.run(instance.fetch_instance(42, NEW)) and p.calls == ["index.json", "a-20260630_htm.xml"]


@pytest.mark.parametrize("archive", [EdgarError(ErrorCode.NO_RESULTS, "HTTP 404"), b"not a zip"])
def test_without_a_readable_archive_the_files_are_read_one_by_one(sec, archive, monkeypatch, tmp_path):
    files = {**LINKS, "a-20150630.xml": XML}
    p = sec(files, archive)
    got = read_all(OLD)
    assert p.calls.count(f"{OLD}-xbrl.zip") == 1 and {"a-1_pre.xml", "a-1_lab.xml", "a-20150630.xml"} < set(p.calls)
    raw_files.clear()
    monkeypatch.setenv("VALUE_MACHINE_CACHE", str(tmp_path / "other"))
    sec(files, packed(files))
    assert got == read_all(OLD)


def test_an_outage_is_not_taken_for_a_missing_archive(sec):
    sec(LINKS, EdgarError(ErrorCode.TIMEOUT, "x"))
    with pytest.raises(EdgarError):
        asyncio.run(cash_flow_labels.fetch_labels(42, OLD))


def read_one(name):
    async def go():
        assert name in await raw_files.names("f/000000004215000001")
        return await raw_files.fetch("f/000000004215000001", name)
    return asyncio.run(go())


def test_line_ends_and_bytes_read_like_the_single_file(sec):
    sec({"a.xml": b"not read"}, packed({"a.xml": b"<a>\r\n\xe9</a>"}))
    assert read_one("a.xml") == "<a>\n\ufffd</a>"


def test_an_oversized_member_is_left_to_the_single_request(sec, monkeypatch):
    monkeypatch.setattr(raw_files, "MAX_MEMBER", 3)
    p = sec({"a.xml": b"<abc/>"}, packed({"a.xml": b"<abc/>"}))
    assert read_one("a.xml") == "<abc/>" and p.calls[-1] == "a.xml"


async def test_the_provider_returns_the_bytes(monkeypatch):
    p = provider.EdgarProvider()
    raw = bytes(range(256))
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=raw)))

    async def get_client():
        return client
    monkeypatch.setattr(p, "_get_client", get_client)
    assert await p.fetch_bytes("Archives/x.zip", host="www") == raw


# ------------------------------------------------------------------ relecture de la branche (2026-12-17)
@pytest.mark.parametrize("inside", [{}, {"a-1_lab.xml": TEXTS}])
def test_an_incomplete_archive_never_hides_a_file(sec, inside):
    files = {**LINKS, "a-20150630.xml": XML}
    sec(files, packed(inside))
    assert None not in read_all(OLD)[1:]


@pytest.mark.parametrize("error", [ValueError("negative seek value"), NotImplementedError("zip file version 17.6"), OSError("x")])
def test_any_damage_of_the_archive_falls_back(sec, monkeypatch, error):
    files = {**LINKS, "a-20150630.xml": XML}

    def broken(*a, **k):
        raise error
    sec(files, packed(files))
    with monkeypatch.context() as m:
        m.setattr(raw_files.zipfile, "ZipFile", broken)
        assert None not in read_all(OLD)[1:]


def test_a_damaged_member_is_read_alone(sec, monkeypatch):
    files = {**LINKS, "a-20150630.xml": XML}
    p = sec(files, packed(files))

    def broken(self, name, *a):
        raise ValueError("damaged")
    monkeypatch.setattr(zipfile.ZipFile, "read", broken)
    assert None not in read_all(OLD)[1:] and "a-1_pre.xml" in p.calls


def test_filings_without_archive_are_asked_once_even_when_many(sec):
    p = sec({"a.xsd": b"<a/>", **{f"{k}.xml": b"<a/>" for k in range(3)}}, EdgarError(ErrorCode.NO_RESULTS, "HTTP 404"))
    folders = [f"f/0000000042150000{i:02d}" for i in range(12)]

    async def go():
        for _ in range(3):
            for f in folders:
                await raw_files.names(f)
                await raw_files.fetch(f, "0.xml")
    asyncio.run(go())
    assert sum(c.endswith("-xbrl.zip") for c in p.calls) == len(folders)
