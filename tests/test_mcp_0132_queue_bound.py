"""Borne des lectures d'un depot sous appels paralleles (0.1.32) : les 20 s bornent la lecture, pas l'attente d'un tour dans la
file des requetes SEC (la sienne, celle d'une lecture partagee ou celle du porteur du verrou du depot). Faux HTTP, aucun reseau."""
from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import date
from types import SimpleNamespace

import httpx
import pytest
from test_mcp_0132_parallel import _cancel, _Sec, _until

from value_machine import pipeline
from value_machine.providers.sec_edgar import instance, provider, request_queue

FETCH_COVER = instance.fetch_cover                    # la vraie ; conftest la remplace pendant les tests
ACCESSION = "0-1-2"
FOLDER = "Archives/edgar/data/1/012"
XML_NAME = "a-20251231_htm.xml"
BOUND = 0.2                                           # borne reduite des trois lectures
BACKLOG = 20                                          # requetes de l'appel ancien : 20 x 0,02 s de file, deux fois la borne


def _context(cid, member=""):
    segment = (f'<segment><xbrldi:explicitMember dimension="us-gaap:StatementClassOfStockAxis">us-gaap:{member}'
               '</xbrldi:explicitMember></segment>') if member else ""
    return (f'<context id="{cid}"><entity><identifier scheme="s">1</identifier>{segment}</entity>'
            '<period><instant>2025-12-31</instant></period></context>')


XML = ('<xbrl xmlns="http://www.xbrl.org/2003/instance" xmlns:xbrldi="http://xbrl.org/2006/xbrldi" '
       'xmlns:us-gaap="http://fasb.org/us-gaap/2025" xmlns:dei="http://xbrl.sec.gov/dei/2025">'
       + _context("c") + _context("a", "CommonClassAMember") + _context("b", "CommonClassBMember")
       + '<unit id="usd"><measure>iso4217:USD</measure></unit><unit id="sh"><measure>shares</measure></unit>'
       '<us-gaap:PreferredStockValue contextRef="c" unitRef="usd">9</us-gaap:PreferredStockValue>'
       '<dei:EntityCommonStockSharesOutstanding contextRef="a" unitRef="sh">1</dei:EntityCommonStockSharesOutstanding>'
       '<dei:EntityCommonStockSharesOutstanding contextRef="b" unitRef="sh">2</dei:EntityCommonStockSharesOutstanding>'
       '<dei:Security12bTitle contextRef="c">American Depositary Shares</dei:Security12bTitle>'
       '<dei:TradingSymbol contextRef="c">AB</dei:TradingSymbol></xbrl>').encode()


async def _class_sum():
    found = await pipeline.read_class_sum("AB", 1, ACCESSION)
    return None if found is None else found.total


async def _absent():
    return await pipeline.prove_absent("AB", 1, ACCESSION, ("goodwill", "preferred"), (date(2025, 12, 31),))


async def _listing():
    row = SimpleNamespace(original=SimpleNamespace(accession=ACCESSION), original_form="10-K")
    found, warnings = await pipeline.read_listing(SimpleNamespace(rows=[row], cik_padded="0000000001", ticker="AB"))
    return found.basis, warnings


# (lecture, reponse quand le depot est lu, reponse quand la lecture est coupee)
READS = [
    pytest.param(_class_sum, 3.0, None, id="class_sum"),
    pytest.param(_absent, {"goodwill": True, "preferred": False}, {"goodwill": None, "preferred": None}, id="absence"),
    pytest.param(_listing, ("ads", ()), ("unknown", ("listing_basis_unchecked",)), id="listing"),
]


class _Filing(_Sec):
    """Un depot (index et instance) ; ``slow`` : duree de la reponse HTTP d'un fichier ; ``asked`` : fichiers demandes."""

    def __init__(self, monkeypatch, *, slow=None):
        super().__init__(monkeypatch, interval=0.02, answer=self._file)
        self.slow, self.asked = slow or {}, []
        # un test qui ferme une boucle sans annuler ses taches en laisse la trace : seul le reste de ce test compte
        self.waits, self.bounds = set(request_queue._waits), set(request_queue._bounds)
        for name in ("CLASS_READ_TIMEOUT_SECONDS", "ABSENCE_READ_TIMEOUT_SECONDS", "LISTING_READ_TIMEOUT_SECONDS"):
            monkeypatch.setattr(pipeline, name, BOUND)
        monkeypatch.setattr(instance, "fetch_cover", FETCH_COVER)

    def _file(self, request):
        name = request.url.path.rsplit("/", 1)[1]
        if name == "index.json":
            return httpx.Response(200, text=json.dumps({"directory": {"item": [{"name": XML_NAME}]}}))
        return httpx.Response(200, content=XML if name == XML_NAME else b"x")

    async def _reply(self, request):
        name = request.url.path.rsplit("/", 1)[1]
        self.asked.append(name)
        await asyncio.sleep(self.slow.get(name, 0))
        return await super()._reply(request)


async def _older_call(sec, n=BACKLOG, go=None):
    """Appel ancien : ``n`` requetes mises en file (apres ``go``)."""
    with request_queue.call_scope():
        if go is not None:
            await go.wait()
        await asyncio.gather(*(sec.get(f"old/{i}") for i in range(n)))


@contextlib.contextmanager
def _later_call():
    """Appel plus recent qui a deja fait ses requetes prioritaires : les suivantes passent apres celles de l'appel ancien."""
    with request_queue.call_scope() as call:
        call.queued = request_queue.FIRST
        yield


async def _backlogged(sec):
    older = asyncio.create_task(_older_call(sec))
    await _until(lambda: len(sec.p._queue.waiting) >= BACKLOG - 5)
    return older


def _nothing_left(sec):
    return sec.idle() and set(request_queue._waits) <= sec.waits and request_queue._bounds <= sec.bounds


async def _timed(read):
    start = asyncio.get_running_loop().time()
    return await read(), asyncio.get_running_loop().time() - start


@pytest.mark.parametrize("read, whole, cut", READS)
def test_waiting_behind_an_older_call_is_not_counted(monkeypatch, read, whole, cut):
    sec = _Filing(monkeypatch)

    async def run():
        older = await _backlogged(sec)
        with _later_call():
            got, took = await _timed(read)
        await older
        return got, took
    got, took = asyncio.run(run())
    assert got == whole and took > 1.5 * BOUND and _nothing_left(sec)      # la file a bien dure plus que la borne


@pytest.mark.parametrize("read, whole, cut", READS)
def test_the_queue_wait_of_a_shared_fetch_is_not_counted(monkeypatch, read, whole, cut):
    """L'index du depot est deja demande par un autre appel, en file : la lecture bornee le suit."""
    sec = _Filing(monkeypatch)

    async def other():
        with _later_call():
            return await sec.p.fetch(f"{FOLDER}/index.json", host="www", fresh_ttl=provider.TTL_ARCHIVE_DOC)

    async def run():
        older = await _backlogged(sec)
        owner = asyncio.create_task(other())
        await _until(lambda: sec.p._flights)
        flight = next(iter(sec.p._flights.values()))
        with _later_call():
            reader = asyncio.create_task(_timed(read))
        await _until(lambda: flight.waiting == 2)
        got, took = await reader
        await asyncio.gather(older, owner)
        return got, took
    got, took = asyncio.run(run())
    assert got == whole and took > 1.5 * BOUND and sec.asked.count("index.json") == 1 and _nothing_left(sec)


@pytest.mark.parametrize("read, whole, cut", READS)
def test_the_queue_wait_of_the_reader_holding_the_filing_is_not_counted(monkeypatch, read, whole, cut):
    """Un autre appel lit deja le depot (lecture non bornee), ses requetes en file : la lecture bornee attend le verrou."""
    sec = _Filing(monkeypatch)

    async def holder():
        with _later_call():
            return await instance.fetch_instance(1, ACCESSION)

    async def run():
        older = await _backlogged(sec)
        first = asyncio.create_task(holder())
        await _until(lambda: sec.p._flights)
        with _later_call():
            got, took = await _timed(read)
        await asyncio.gather(older, first)
        return got, took
    got, took = asyncio.run(run())
    assert got == whole and took > 1.5 * BOUND and sec.asked.count(XML_NAME) == 1 and _nothing_left(sec)


@pytest.mark.parametrize("backlog", [0, BACKLOG])
@pytest.mark.parametrize("read, whole, cut", READS)
def test_a_slow_read_is_still_cut(monkeypatch, read, whole, cut, backlog):
    sec = _Filing(monkeypatch, slow={XML_NAME: 3.0})

    async def run():
        older = asyncio.create_task(_older_call(sec, backlog))
        await asyncio.sleep(0)
        with _later_call():
            got, took = await _timed(read)
        await older
        return got, took
    got, took = asyncio.run(run())
    assert got == cut and BOUND - 0.05 < took < 2.5 and _nothing_left(sec)


def test_the_reading_time_adds_up_around_a_queue_wait(monkeypatch):
    """Index et instance durent chacun moins que la borne, ensemble plus ; entre les deux, la file d'un appel ancien."""
    sec = _Filing(monkeypatch, slow={"index.json": 0.3, XML_NAME: 0.3})
    monkeypatch.setattr(pipeline, "ABSENCE_READ_TIMEOUT_SECONDS", 0.5)     # marges larges : l'horloge de Windows avance par pas

    async def run():
        go = asyncio.Event()
        older = asyncio.create_task(_older_call(sec, 20, go))
        await asyncio.sleep(0)
        with _later_call():
            reader = asyncio.create_task(_absent())
        await _until(lambda: "index.json" in sec.asked)
        go.set()
        got = await reader
        await older
        return got
    assert asyncio.run(run()) == {"goodwill": None, "preferred": None}
    assert sec.asked.index(XML_NAME) > sec.asked.index("19") and _nothing_left(sec)


@pytest.mark.parametrize("where", ["queue", "lock"])
def test_a_cancelled_bounded_read_gives_its_turn_back(monkeypatch, where):
    sec = _Filing(monkeypatch)

    async def holder():
        with _later_call():
            return await instance.fetch_instance(1, ACCESSION)

    async def run():
        older = await _backlogged(sec)
        others = [older]
        if where == "lock":
            others.append(asyncio.create_task(holder()))
            await _until(lambda: sec.p._flights)
        with _later_call():
            reader = asyncio.create_task(_absent())
        await asyncio.sleep(1.5 * BOUND)
        assert not reader.done()
        await _cancel(reader)
        await asyncio.gather(*others)
        return await asyncio.wait_for(sec.get("last"), 5)
    assert asyncio.run(run()) == "x" and _nothing_left(sec)


def test_an_answer_is_the_same_alone_and_behind_older_calls(monkeypatch, tmp_path):
    """La meme lecture seule puis derriere deux appels anciens (chaque fois sans cache) : meme reponse."""
    def ask(older_calls):
        monkeypatch.setenv("VALUE_MACHINE_CACHE", str(tmp_path / f"cache{older_calls}"))
        sec = _Filing(monkeypatch)

        async def run():
            older = [asyncio.create_task(_older_call(sec, 20)) for _ in range(older_calls)]
            await asyncio.sleep(0)
            with _later_call():
                got = await _listing()
            await asyncio.gather(*older)
            return got
        return asyncio.run(run())
    assert ask(0) == ask(2) == ("ads", ())
