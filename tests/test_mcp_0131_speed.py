"""Vitesse d'un appel a froid (0.1.31) : exercices corriges plusieurs a la fois, memes resultats que l'un apres l'autre,
un seul telechargement et une seule analyse par fichier, rythme SEC inchange, panne jamais gardee ni cachee."""
from __future__ import annotations

import asyncio
import collections
import json
import random
import time
from datetime import date
from itertools import pairwise

import httpx
import pytest
from test_cash_flow_labels import CAPEX, GAAP, TERSE, TEXTS, _Provider, pre

from value_machine import pipeline
from value_machine.providers.sec_edgar import (
    balance_sheet_labels,
    calculation,
    cash_flow_labels,
    filing_lock,
    instance,
    off_loop,
    provider,
)
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode
from value_machine.quant import financials_10y as f10

OUTAGE, ABSENT = ErrorCode.TIMEOUT, ErrorCode.NO_RESULTS


def _rows(n):
    return [f10.FinancialYear(date(2010 + i, 12, 31), {"i": i, "read": None}) for i in range(n)]


class _Files:
    """Une lecture S43 par exercice ; ``codes`` : exercices en erreur. Les lectures se terminent dans le desordre."""

    def __init__(self, codes=None, fatal=(), seed=1):
        self.codes, self.fatal, self.random = codes or {}, fatal, random.Random(seed)
        self.calls, self.running, self.most = [], 0, 0

    async def fetch(self, cik, accession):
        self.calls.append(accession)
        self.running += 1
        self.most = max(self.most, self.running)
        try:
            for _ in range(self.random.randrange(1, 12)):
                await asyncio.sleep(0)
        finally:
            self.running -= 1
        if accession in self.codes:
            raise EdgarError(self.codes[accession], "x")
        return f"file {accession}"

    async def correct(self, row, reads):
        i = row["i"]
        row.values["read"] = await pipeline._s43_read(reads, self.fetch, 1, i)
        row.values["second"] = await pipeline._s43_read(reads, self.fetch, 1, 100 + i)
        if i in self.fatal:
            raise EdgarError(ErrorCode.UPSTREAM_ERROR, f"row {i}")


async def _one_after_the_other(rows, correct):
    reads = pipeline.S43Reads()
    for row in rows:
        await correct(row, reads)
    return rows


@pytest.mark.parametrize("codes", [
    {}, {0: OUTAGE}, {5: OUTAGE}, {105: OUTAGE}, {11: OUTAGE}, {111: OUTAGE}, {3: OUTAGE, 4: OUTAGE, 6: OUTAGE},
    {6: OUTAGE, 3: OUTAGE}, {2: ABSENT, 104: ABSENT}, {2: ABSENT, 7: OUTAGE}], ids=str)
@pytest.mark.parametrize("seed", range(6))
def test_same_rows_as_one_after_the_other(codes, seed):
    """Panne S43 comprise : les exercices SUIVANTS sautent ces lectures, les precedents non, quel que soit l'ordre d'arrivee."""
    got = asyncio.run(pipeline.corrected_rows(_rows(12), _Files(codes, seed=seed).correct))
    assert got == asyncio.run(_one_after_the_other(_rows(12), _Files(codes).correct))


def test_rows_run_together_but_never_more_than_the_bound():
    files = _Files()
    asyncio.run(pipeline.corrected_rows(_rows(12), files.correct))
    assert files.most == pipeline.ROWS_AT_ONCE > 1
    assert sorted(files.calls) == sorted([*range(12), *range(100, 112)])     # chaque fichier demande une fois


def test_after_an_outage_no_s43_file_is_asked_again():
    files = _Files({0: OUTAGE})
    asyncio.run(pipeline.corrected_rows(_rows(12), files.correct))
    assert files.calls.count(0) == 1 and len(files.calls) == len(set(files.calls))
    assert set(files.calls) <= {*range(pipeline.ROWS_AT_ONCE), *range(100, 100 + pipeline.ROWS_AT_ONCE)}


@pytest.mark.parametrize("seed", range(6))
def test_the_error_raised_is_the_one_of_the_first_row(seed):
    files = _Files(fatal=(4, 5, 9), seed=seed)

    async def run():
        with pytest.raises(EdgarError, match="row 4"):
            await pipeline.corrected_rows(_rows(12), files.correct)
        return [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    assert asyncio.run(run()) == [] and files.running == 0                   # aucune tache ne survit


def test_the_given_rows_are_not_changed_and_a_dropped_row_restarts_from_its_first_state():
    rows, seen = _rows(6), []

    async def correct(row, reads):
        seen.append((row["i"], row["read"]))
        row.values["read"] = "touched"
        row.sources["x"] = "touched"
        await pipeline._s43_read(reads, _Files({0: OUTAGE}).fetch, 1, row["i"])
    asyncio.run(pipeline.corrected_rows(rows, correct))
    assert rows == _rows(6) and {read for _, read in seen} == {None}
    assert len(seen) > 6                                                      # des exercices ont bien ete repris


def test_cancelling_the_call_stops_every_row():
    files = _Files()

    async def run():
        call = asyncio.create_task(pipeline.corrected_rows(_rows(12), files.correct))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert files.running > 0
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        return len(asyncio.all_tasks())
    assert asyncio.run(run()) == 1 and files.running == 0


# ------------------------------------------------------------------ rapport entier

async def test_a_report_is_the_same_with_one_row_at_a_time(issuer_offline, monkeypatch):
    issuer_offline("MSFT")
    together = await pipeline.company_report("MSFT", years=10)
    monkeypatch.setattr(pipeline, "ROWS_AT_ONCE", 1)
    assert await pipeline.company_report("MSFT", years=10) == together


def test_no_filing_history_task_survives_a_failed_year(issuer_offline, monkeypatch):
    issuer_offline("MSFT")
    started = []

    async def slow_history(cik, since):
        started.append(1)
        await asyncio.sleep(30)

    async def bad_row(cf, cik, row):
        raise EdgarError(OUTAGE, "row")
    monkeypatch.setattr(pipeline.history, "filing_history", slow_history)
    monkeypatch.setattr(pipeline, "prove_debt_in_filing", bad_row)

    async def run():
        with pytest.raises(EdgarError, match="row"):
            await asyncio.wait_for(pipeline.company_report("MSFT", years=10), 10)
        return [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    assert asyncio.run(run()) == [] and started == [1]


def test_a_parse_left_by_a_dropped_year_writes_whole_files_only(sec, monkeypatch):
    """Un appel abandonne pendant l'analyse : le fil finit et ecrit plus tard des fichiers entiers, egaux a une analyse
    complete ; la lecture suivante les prend sans requete."""
    p = sec({"a-20251231_htm.xml": XML})
    real, parsing = instance._facts, []

    def slow_facts(events):
        parsing.append(1)
        time.sleep(0.2)
        return real(events)
    monkeypatch.setattr(instance, "_facts", slow_facts)

    async def dropped():
        call = asyncio.create_task(instance.fetch_instance(1, "0-1-2"))
        while not parsing:
            await asyncio.sleep(0.01)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        assert not instance._facts_path(1, "0-1-2").exists()               # pas encore ecrit
        await off_loop.run(lambda: None)                                   # le fil a fini son analyse
    asyncio.run(dropped())
    monkeypatch.setattr(instance, "_facts", real)
    assert instance._load_facts(instance._facts_path(1, "0-1-2")) == instance.parse_instance(XML)
    assert instance._load_xml(instance._cache_path(1, "0-1-2")) == XML
    assert instance._load_lease(1, "0-1-2", "leaseloc", dict) == {"current": ["DebtCurrent"]}
    calls = len(p.calls)
    assert asyncio.run(instance.fetch_instance(1, "0-1-2")) == instance.parse_instance(XML) and len(p.calls) == calls


async def test_an_error_of_the_filing_history_is_raised_and_one_of_a_row_comes_first(issuer_offline, monkeypatch):
    issuer_offline("MSFT")

    async def no_history(cik, since):
        raise EdgarError(OUTAGE, "history")

    async def bad_row(cf, cik, row):
        await asyncio.sleep(0.01)                     # apres l'echec de l'historique
        raise EdgarError(OUTAGE, f"row {row.fiscal_year_end}")
    monkeypatch.setattr(pipeline.history, "filing_history", no_history)
    with pytest.raises(EdgarError, match="history"):
        await pipeline.company_report("MSFT", years=10)
    monkeypatch.setattr(pipeline, "prove_debt_in_filing", bad_row)
    with pytest.raises(EdgarError, match="row "):
        await pipeline.company_report("MSFT", years=10)


# ------------------------------------------------------------------ fichiers : une lecture, une analyse

G = "http://fasb.org/us-gaap/2025"
XML = (f'<xbrl xmlns="http://www.xbrl.org/2003/instance" xmlns:us-gaap="{G}"><context id="c"><period><instant>2025-12-31</instant>'
       '</period></context><unit id="u"><measure>iso4217:USD</measure></unit><us-gaap:Cash contextRef="c" unitRef="u">5</us-gaap:Cash>'
       '<us-gaap:FinanceLeaseLiabilityCurrentStatementOfFinancialPositionExtensibleList contextRef="c">'
       f'{G}#DebtCurrent</us-gaap:FinanceLeaseLiabilityCurrentStatementOfFinancialPositionExtensibleList>'
       '<us-gaap:LeasesTextBlock contextRef="c">The capital lease is included in debt</us-gaap:LeasesTextBlock></xbrl>').encode()
LOCATIONS, NOTES = {"current": ("DebtCurrent",)}, ("The capital lease is included in debt",)
CAL = (b'<linkbase xmlns="http://www.xbrl.org/2003/linkbase" xmlns:xlink="http://www.w3.org/1999/xlink">'
       b'<calculationLink xlink:role="r"/></linkbase>')


class _Slow(_Provider):
    async def fetch(self, path, **kw):
        await asyncio.sleep(0)
        return await super().fetch(path, **kw)


@pytest.fixture
def sec(monkeypatch, tmp_path):
    monkeypatch.setattr(instance, "cache_dir", lambda: tmp_path)

    def serve(files):
        p = _Slow(files)
        monkeypatch.setattr(provider, "get_provider", lambda: p)
        return p
    return serve


@pytest.fixture
def real_readers(monkeypatch):
    """Les lecteurs de location et de libelles d'origine : conftest les remplace par « absent »."""
    return (filing_lock.one_reader(_original(balance_sheet_labels, "fetch_labels")), instance)


def _original(module, name):
    import importlib.util
    spec = importlib.util.spec_from_file_location(f"{module.__name__}_copy", module.__file__)
    copy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(copy)
    return getattr(copy, name).__wrapped__


def test_two_rows_on_one_filing_download_it_once(sec):
    p = sec({"a-20251231_htm.xml": XML, "a_cal.xml": CAL})

    async def both():
        return await asyncio.gather(*(f(1, "0-1-2") for f in (instance.fetch_instance, calculation.fetch_calculation) * 2))
    facts, _, again, _ = asyncio.run(both())
    assert facts == again and [f.value for f in facts] == [5.0]
    assert sorted(c for c in p.calls if c != "index.json") == ["a-20251231_htm.xml", "a_cal.xml"]


def test_a_failed_reader_frees_the_filing_and_nothing_is_kept(sec, tmp_path):
    p = sec({"a-20251231_htm.xml": EdgarError(OUTAGE, "x")})

    async def two_readers():
        return await asyncio.gather(*(instance.fetch_instance(1, "0-1-2") for _ in range(2)), return_exceptions=True)
    kept = [asyncio.run(two_readers()) for _ in range(2)]        # deux boucles asyncio, erreurs (et leurs verrous) gardees
    assert {type(e) for pair in kept for e in pair} == {EdgarError}
    assert p.calls.count("a-20251231_htm.xml") == 4 and not list(tmp_path.rglob("*.gz"))
    p.files["a-20251231_htm.xml"] = XML
    assert asyncio.run(instance.fetch_instance(1, "0-1-2"))[0].value == 5.0


def test_the_facts_kept_in_memory_follow_the_file_and_cannot_be_changed_by_a_caller(sec, monkeypatch):
    sec({"a-20251231_htm.xml": XML})
    first = asyncio.run(instance.fetch_instance(1, "0-1-2"))
    reads = []
    real = instance._load_facts
    monkeypatch.setattr(instance, "_load_facts", lambda path: reads.append(path) or real(path))
    first.clear()                                     # liste de l'analyse, puis liste relue en memoire
    asyncio.run(instance.fetch_instance(1, "0-1-2")).clear()
    again = asyncio.run(instance.fetch_instance(1, "0-1-2"))
    assert len(again) == 1 and reads == []
    path = instance._facts_path(1, "0-1-2")
    instance._dump_facts(path, [*again, *again])      # fichier change : relu
    assert len(asyncio.run(instance.fetch_instance(1, "0-1-2"))) == 2 and reads == [path]
    for i in range(instance.KEEP_FACTS + 2):
        instance._dump_facts(p := path.with_name(f"{i}.facts.json.gz"), again)
        instance._cached_facts(p)
    assert len(instance._recent_facts) == instance.KEEP_FACTS


def test_lease_locations_come_from_the_parse_of_the_facts(sec, monkeypatch):
    assert instance.parse_lease_locations(XML) == LOCATIONS and instance.parse_lease_notes(XML) == NOTES
    p = sec({"a-20251231_htm.xml": XML})
    asyncio.run(instance.fetch_instance(1, "0-1-2"))
    monkeypatch.setattr(instance, "parse_lease_locations", None)              # plus jamais analyse
    assert asyncio.run(instance.fetch_lease_locations(1, "0-1-2")) == LOCATIONS
    assert p.calls == ["index.json", "a-20251231_htm.xml"]


@pytest.mark.parametrize("kind, name, other", [
    ("leaseloc", "LEASE_LOCATION_LISTS", {"Other": "current"}), ("leaseloc", "_locations", lambda events: {}),
    ("leaseloc", "_line_name", lambda token, prefixes: token), ("leasenotes", "_NOTE", __import__("re").compile("lease")),
    ("leasenotes", "parse_lease_notes", lambda xml: ())])
def test_the_lease_cache_version_follows_every_rule(monkeypatch, kind, name, other):
    before = instance.lease_version(kind)
    assert getattr(instance, name) in instance.lease_rules(kind)
    monkeypatch.setattr(instance, name, other)
    assert instance.lease_version(kind) != before


def test_kept_lease_values_follow_their_xml(sec, monkeypatch):
    sec({"a-20251231_htm.xml": XML})
    asyncio.run(instance.fetch_instance(1, "0-1-2"))
    assert instance._load_lease(1, "0-1-2", "leaseloc", dict) == {"current": ["DebtCurrent"]}
    xml = instance._cache_path(1, "0-1-2")
    xml.write_bytes(xml.read_bytes() + b"\0")         # XML change : la valeur gardee ne vaut plus
    assert instance._load_lease(1, "0-1-2", "leaseloc", dict) is None
    xml.unlink()                                      # XML absent : ignoree, et rien n'est garde sans lui
    assert instance._load_lease(1, "0-1-2", "leaseloc", dict) is None
    instance._dump_lease(1, "0-1-2", "leasenotes", ("x",))
    assert not instance._lease_path(1, "0-1-2", "leasenotes").exists()


@pytest.mark.parametrize("change", ["version", "corrupt", "type"])
def test_kept_lease_locations_of_another_version_or_unreadable_are_read_again(sec, monkeypatch, change):
    sec({"a-20251231_htm.xml": XML})
    asyncio.run(instance.fetch_instance(1, "0-1-2"))
    path = instance._lease_path(1, "0-1-2", "leaseloc")
    if change == "version":
        payload = {"version": "another", "xml": instance._xml_state(1, "0-1-2"), "value": {"current": ["Wrong"]}}
        path.write_bytes(instance.gzip.compress(json.dumps(payload).encode()))
    elif change == "type":
        instance._dump_lease(1, "0-1-2", "leaseloc", ("Wrong",))
    else:
        path.write_bytes(b"\x1f\x8bgarbage")
    assert asyncio.run(instance.fetch_lease_locations(1, "0-1-2")) == LOCATIONS
    assert json.loads(instance.gzip.decompress(path.read_bytes()))["value"] == {"current": ["DebtCurrent"]}


def test_both_label_readers_parse_the_two_files_once(sec, monkeypatch, real_readers):
    sheet_labels, _ = real_readers
    files = {"a_pre.xml": pre([(GAAP + CAPEX, TERSE)], role="http://x.com/role/ConsolidatedBalanceSheets"), "a_lab.xml": TEXTS}
    p = sec(files)
    parsed = []
    real = cash_flow_labels._root
    monkeypatch.setattr(cash_flow_labels, "_root", lambda xml: parsed.append(xml) or real(xml))

    async def both():
        return await asyncio.gather(cash_flow_labels.fetch_labels(1, "0-1-2"), sheet_labels(1, "0-1-2"))
    flows, sheets = asyncio.run(both())
    assert len(parsed) == 2 and p.calls == ["index.json", "a_pre.xml", "a_lab.xml"]
    assert flows == cash_flow_labels.parse_labels(files["a_pre.xml"], TEXTS)
    assert sheets == balance_sheet_labels.parse_labels(files["a_pre.xml"], TEXTS)


# ------------------------------------------------------------------ rythme SEC

def test_rows_together_keep_the_sec_pace_and_the_request_bound(monkeypatch):
    """Intervalle minimal entre deux depots de requete et nombre de requetes ouvertes, nouveaux essais compris."""
    starts, open_now, most = [], 0, 0

    async def handler(request):
        nonlocal open_now, most
        starts.append(asyncio.get_running_loop().time())
        open_now += 1
        most = max(most, open_now)
        await asyncio.sleep(0.25)
        open_now -= 1
        return httpx.Response(503 if len(starts) == 3 else 200, text="x")

    monkeypatch.setattr(provider, "_MIN_INTERVAL", 0.1)
    monkeypatch.setattr(provider, "_backoff_delay", lambda attempt, exc: 0.0)
    monkeypatch.setattr(provider, "resolve_user_agent", lambda: "test agent")
    p, real = provider.EdgarProvider(), httpx.AsyncClient
    monkeypatch.setattr(provider.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler)))

    async def correct(row, reads):
        for k in range(2):
            await p.fetch(f"{row['i']}/{k}", host="www", fresh_ttl=0, store=False)
    asyncio.run(pipeline.corrected_rows(_rows(4), correct))
    assert len(starts) == 4 * 2 + 1 and 1 < most <= provider._MAX_CONCURRENCY
    # l'horloge de Windows avance par pas d'environ 16 ms : deux pas de marge sur un ecart de 100 ms
    assert min(b - a for a, b in pairwise(starts)) >= 0.1 - 0.032


# ------------------------------------------------------------------ analyse hors de la boucle

def test_parsing_leaves_the_loop_free_one_file_at_a_time():
    running, most, ticks = 0, 0, 0

    def work(value):
        nonlocal running, most
        running += 1
        most = max(most, running)
        time.sleep(0.05)
        running -= 1
        if value is None:
            raise EdgarError(ErrorCode.PARSE_FAILED, "x")
        return value

    async def tick():
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0)

    async def run():
        beat = asyncio.create_task(tick())
        got = await asyncio.gather(*(off_loop.run(work, v) for v in (1, None, 3)), return_exceptions=True)
        beat.cancel()
        return got
    one, error, three = asyncio.run(run())
    assert (one, three) == (1, 3) and error.code == ErrorCode.PARSE_FAILED
    assert most == 1 and ticks > 10


def test_an_unreadable_instance_is_an_error_and_leaves_no_file(sec, tmp_path):
    sec({"a-20251231_htm.xml": b"<not-closed"})
    with pytest.raises(EdgarError) as err:
        asyncio.run(instance.fetch_instance(1, "0-1-2"))
    assert err.value.code == ErrorCode.PARSE_FAILED and not list(tmp_path.rglob("*.gz"))


def test_a_schema_holding_everything_is_downloaded_once(sec):
    schema = (b'<schema xmlns="http://www.w3.org/2001/XMLSchema">' + CAL + pre([(GAAP + CAPEX, TERSE)]) + TEXTS + b"</schema>")
    p = sec({"a.xsd": schema})

    async def both():
        await calculation.fetch_calculation(1, "0-1-2")
        return await cash_flow_labels.fetch_labels(1, "0-1-2")
    assert asyncio.run(both()) and p.calls == ["index.json", "a.xsd", "index.json"]


# ------------------------------------------------------------------ panne SEC : une seule par reponse

REAL_CLIENT = httpx.AsyncClient          # avant tout remplacement (un test en installe plusieurs)
OUTAGE_REPLIES = {"503": lambda: httpx.Response(503, text="down"), "429": lambda: httpx.Response(429, text="slow down"),
                  "403": lambda: httpx.Response(403, text="Request Rate Threshold Exceeded")}


def _down_sec(monkeypatch, tmp_path, reply, answer=None):
    """Vrai provider (nouveaux essais compris, attentes a 0) devant une SEC en panne ; compte requetes et lectures par fichier."""
    requests, reads = [], []
    monkeypatch.setattr(provider, "_MIN_INTERVAL", 0.0)
    monkeypatch.setattr(provider, "_backoff_delay", lambda attempt, exc: 0.0)
    monkeypatch.setattr(provider, "resolve_user_agent", lambda: "test agent")
    monkeypatch.setattr(instance, "cache_dir", lambda: tmp_path)

    async def handler(request):
        requests.append(request.url.path)
        await asyncio.sleep(0.005)
        return answer(request) if answer else OUTAGE_REPLIES[reply]()
    monkeypatch.setattr(provider.httpx, "AsyncClient", lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler)))
    p = provider.EdgarProvider()
    live = p._fetch_live

    async def counted(url):
        reads.append(url)
        return await live(url)
    monkeypatch.setattr(p, "_fetch_live", counted)
    monkeypatch.setattr(provider, "get_provider", lambda: p)
    return p, requests, reads


async def _year(p, row, reads):
    """Un exercice : lecture hors S43 (erreur avalee), lecture S43, puis regles de dette sur son depot (vrais lecteurs)."""
    i, got = row["i"], {}
    try:
        await p.fetch(f"plain/{i}", host="www", fresh_ttl=0, store=False)
    except EdgarError as exc:
        got["plain"] = exc.code
    got["s43"] = await pipeline._s43_read(reads, lambda c, a: p.fetch(f"s43/{a}", host="www", fresh_ttl=0, store=False), 1, i)
    files = pipeline.DebtFiles(1, f"0-0-{i}")
    got["roles"], got["facts"] = await files.get("roles"), await files.get("facts")
    got["debt"] = (files.unavailable, sorted(files.unreadable))
    row.values["got"] = got


@pytest.mark.parametrize("reply", sorted(OUTAGE_REPLIES))
def test_an_outage_is_asked_once_per_response_with_the_same_values(monkeypatch, tmp_path, reply):
    """Borne : requetes <= celles d'avant (exercices l'un apres l'autre) + les requetes deja parties a la premiere panne,
    au plus ``_MAX_CONCURRENCY - 1`` ; un fichier tombe en panne n'est jamais redemande ; memes valeurs."""
    p, requests, reads = _down_sec(monkeypatch, tmp_path, reply)
    before = asyncio.run(_one_after_the_other(_rows(8), lambda row, r: _year(p, row, r)))
    sequential = len(requests)
    p, requests, reads = _down_sec(monkeypatch, tmp_path, reply)
    together = asyncio.run(pipeline.corrected_rows(_rows(8), lambda row, r: _year(p, row, r)))
    assert [r["got"] for r in together] == [r["got"] for r in before]
    assert len(requests) <= sequential + provider._MAX_CONCURRENCY - 1
    assert len(reads) == len(set(reads))                                     # aucun fichier redemande
    assert not [u for u in requests if "/s43/" in u][1:]                     # au plus une lecture S43, celle qui decouvre
    assert not list(tmp_path.rglob("*.gz"))                                  # rien de la panne sur disque


def test_the_outage_scope_belongs_to_one_response(monkeypatch, tmp_path):
    p, requests, _ = _down_sec(monkeypatch, tmp_path, "503")

    async def twice():
        for _ in range(2):
            with provider.outage_scope(), pytest.raises(EdgarError):
                await p.fetch("one", host="www", fresh_ttl=0, store=False)
        return provider.recorded_outage()
    assert asyncio.run(twice()) is None and len(requests) == 2 * provider._MAX_RETRIES


def test_a_request_that_recovers_lets_the_waiting_ones_retry(monkeypatch, tmp_path):
    """Un echec passager n'est pas une panne : les requetes qui attendaient le verdict reessaient normalement."""
    seen = collections.Counter()

    def answer(request):
        seen[request.url.path] += 1
        return httpx.Response(200, text="ok") if seen[request.url.path] > 1 else httpx.Response(503, text="down")
    p, requests, _ = _down_sec(monkeypatch, tmp_path, "503", answer)

    async def all_four():
        with provider.outage_scope():
            got = await asyncio.gather(*(p.fetch(f"f{i}", host="www", fresh_ttl=0, store=False) for i in range(4)))
            return got, provider.recorded_outage()
    got, outage = asyncio.run(all_four())
    assert got == ["ok"] * 4 and outage is None and len(requests) == 8


def test_the_outage_codes_are_those_of_s43():
    assert provider.OUTAGE_CODES == pipeline.S43_OUTAGES


def test_after_an_outage_a_failed_file_is_not_asked_and_a_new_one_gets_one_try(monkeypatch, tmp_path):
    p, requests, _ = _down_sec(monkeypatch, tmp_path, "503")

    async def run():
        with provider.outage_scope():
            for path in ("first", "first", "second"):
                with pytest.raises(EdgarError):
                    await p.fetch(path, host="www", fresh_ttl=0, store=False)
            return provider.recorded_outage()
    outage = asyncio.run(run())
    assert outage is not None and requests == ["/first"] * provider._MAX_RETRIES + ["/second"]


def test_after_an_outage_no_debt_rule_file_is_asked(monkeypatch, tmp_path):
    p, requests, _ = _down_sec(monkeypatch, tmp_path, "503")

    async def run():
        with provider.outage_scope():
            with pytest.raises(EdgarError):
                await p.fetch("first", host="www", fresh_ttl=0, store=False)
            files = pipeline.DebtFiles(1, "0-0-1")
            return await files.get("roles"), files.unavailable, files.unreadable
    assert asyncio.run(run()) == (None, True, {"roles"}) and requests == ["/first"] * provider._MAX_RETRIES
