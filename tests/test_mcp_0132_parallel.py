"""Appels paralleles (REGISTER S45.1) : memoire des fichiers bruts par appel, une lecture en cours par adresse, file unique des
requetes SEC, notifications de progression. Faux HTTP, aucun reseau."""
from __future__ import annotations

import asyncio
import contextvars
from collections import Counter
from itertools import pairwise

import httpx
import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from value_machine import pipeline
from value_machine.mcp import progress
from value_machine.mcp.errors import tool_errors
from value_machine.mcp.server import build_server
from value_machine.providers.sec_edgar import provider, raw_files, request_queue
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode

REAL_CLIENT = httpx.AsyncClient


class _Sec:
    """Vrai provider devant une fausse SEC : chemins demandes, requetes ouvertes, heures d'envoi ; ``hold`` retient les reponses."""

    def __init__(self, monkeypatch, *, interval=0.0, answer=None, delay=0.0):
        self.paths, self.starts, self.open, self.most = [], [], 0, 0
        self.answer, self.delay, self.hold = answer, delay, None
        monkeypatch.setattr(provider, "_MIN_INTERVAL", interval)
        monkeypatch.setattr(provider, "_backoff_delay", lambda attempt, exc: 0.0)
        monkeypatch.setattr(provider, "resolve_user_agent", lambda: "test agent")
        monkeypatch.setattr(provider.httpx, "AsyncClient", lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(self._reply)))
        self.p = provider.EdgarProvider()
        monkeypatch.setattr(provider, "get_provider", lambda: self.p)

    async def _reply(self, request):
        self.paths.append(request.url.path)
        self.starts.append(asyncio.get_running_loop().time())
        self.open += 1
        self.most = max(self.most, self.open)
        try:
            await asyncio.sleep(self.delay)
            if self.hold is not None:
                await self.hold.wait()
        finally:
            self.open -= 1
        return self.answer(request) if self.answer else httpx.Response(200, text=f"body {request.url.path}")

    def get(self, path, *, store=False, ttl=60.0):
        return self.p.fetch(path, host="www", fresh_ttl=ttl if store else 0, store=store)

    def idle(self):
        """Aucune place perdue, aucune lecture en cours, personne dans la file."""
        q = self.p._queue
        return (q.free, q.granted, q.waiting, self.p._flights) == (provider._MAX_CONCURRENCY, None, [], {})


async def _until(condition):
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.001)


async def _cancel(task):
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


# ------------------------------------------------------------------ memoire des fichiers bruts

def test_parallel_calls_do_not_push_each_other_out_of_the_raw_memory(monkeypatch):
    sec = _Sec(monkeypatch)

    async def call(i):
        with raw_files.scope():
            for _ in range(2):                        # deux lecteurs successifs des memes fichiers
                await asyncio.gather(*(raw_files.fetch(f"call{i}", f"{k}_pre.xml") for k in range(raw_files.KEEP)))

    async def run():
        await asyncio.gather(*(call(i) for i in range(8)))
    asyncio.run(run())
    assert max(Counter(sec.paths).values()) == 1 and len(sec.paths) == 8 * raw_files.KEEP
    assert not raw_files._recent                      # rien d'un appel dans la memoire du processus


def test_two_calls_on_the_same_filings_read_each_file_once(monkeypatch):
    """Le fichier lu par un appel ouvert sert a l'autre ; chacun garde le sien, et rien d'un appel ferme ne sert plus."""
    sec = _Sec(monkeypatch)

    async def run():
        with raw_files.scope():
            await raw_files.fetch("f", "a_pre.xml")
            await asyncio.create_task(second(), context=contextvars.Context())      # un autre appel, pas une tache fille
        await second()

    async def second():
        with raw_files.scope() as files:
            await raw_files.fetch("f", "a_pre.xml")
            assert list(files) == [("f", "a_pre.xml")]
    asyncio.run(run())
    assert sec.paths == ["/f/a_pre.xml"] * 2 and not raw_files._open


def test_the_raw_memory_is_inherited_nested_and_released(monkeypatch):
    sec = _Sec(monkeypatch)

    async def run():
        with raw_files.scope() as files:
            await asyncio.create_task(raw_files.fetch("f", "a_lab.xml"))
            with raw_files.scope() as inner:
                assert inner is files
                await raw_files.fetch("f", "a_lab.xml")
            assert len(files) == 1                    # la portee interieure ne vide rien
        assert not files
        await raw_files.fetch("f", "a_lab.xml")
    asyncio.run(run())
    assert sec.paths == ["/f/a_lab.xml"] * 2


def test_a_company_report_has_its_own_raw_memory(monkeypatch):
    seen = []

    async def report(ticker, **kw):
        seen.append(raw_files._scoped.get())
    monkeypatch.setattr(pipeline, "_company_report", report)
    asyncio.run(pipeline.company_report("X"))
    assert seen[0] is not None and raw_files._scoped.get() is None


# ------------------------------------------------------------------ une lecture en cours par adresse

def test_the_same_cached_url_is_asked_once(monkeypatch):
    sec = _Sec(monkeypatch, delay=0.01)

    async def run():
        got = await asyncio.gather(*(sec.get("tickers.json", store=True) for _ in range(8)))
        return [*got, await sec.get("tickers.json", store=True)]
    assert asyncio.run(run()) == ["body /tickers.json"] * 9
    assert sec.paths == ["/tickers.json"] and sec.idle()


def test_an_uncached_url_is_not_shared(monkeypatch):
    sec = _Sec(monkeypatch, delay=0.01)

    async def run():
        await asyncio.gather(sec.get("big.htm"), sec.get("big.htm"))
    asyncio.run(run())
    assert len(sec.paths) == 2


@pytest.mark.parametrize("victim", [0, 1])
def test_a_cancelled_waiter_does_not_stop_the_others(monkeypatch, victim):
    """Le premier demandeur (celui qui a lance la lecture) comme un suivant."""
    sec = _Sec(monkeypatch)

    async def run():
        sec.hold = asyncio.Event()
        tasks = [asyncio.create_task(sec.get("t", store=True)) for _ in range(3)]
        await _until(lambda: sec.paths)
        await _cancel(tasks.pop(victim))
        sec.hold.set()
        return await asyncio.gather(*tasks)
    assert asyncio.run(run()) == ["body /t"] * 2 and sec.paths == ["/t"] and sec.idle()


def test_a_read_nobody_waits_for_is_dropped_and_asked_again(monkeypatch):
    sec = _Sec(monkeypatch)

    async def run():
        sec.hold = asyncio.Event()
        tasks = [asyncio.create_task(sec.get("t", store=True)) for _ in range(2)]
        await _until(lambda: sec.paths)
        for task in tasks:
            await _cancel(task)
        assert sec.open == 0 and sec.idle() and len(asyncio.all_tasks()) == 1
        sec.hold.set()
        return await sec.get("t", store=True)
    assert asyncio.run(run()) == "body /t" and len(sec.paths) == 2


def test_a_waiter_still_there_asks_again_when_the_read_is_dropped(monkeypatch):
    sec = _Sec(monkeypatch)

    async def run():
        sec.hold = asyncio.Event()
        waiter = asyncio.create_task(sec.get("t", store=True))
        await _until(lambda: sec.paths)
        sec.p._flights["www:t"].task.cancel()
        await _until(lambda: len(sec.paths) == 2)
        sec.hold.set()
        return await waiter
    assert asyncio.run(run()) == "body /t" and sec.idle()


def test_a_failure_reaches_every_waiter_and_is_not_kept(monkeypatch):
    sec = _Sec(monkeypatch, delay=0.01, answer=lambda r: httpx.Response(404))

    async def run():
        got = await asyncio.gather(*(sec.get("gone", store=True) for _ in range(5)), return_exceptions=True)
        assert [e.code for e in got] == [ErrorCode.NO_RESULTS] * 5 and len(sec.paths) == 1
        sec.answer = None
        return await sec.get("gone", store=True)
    assert asyncio.run(run()) == "body /gone" and sec.idle()


def test_a_shared_outage_is_recorded_in_each_response(monkeypatch):
    """Cinq essais en tout, pas cinq par appel ; chaque reponse retient la panne et ne redemande pas l'adresse."""
    sec = _Sec(monkeypatch, answer=lambda r: httpx.Response(503))

    async def call():
        with provider.outage_scope() as scope:
            for _ in range(2):
                with pytest.raises(EdgarError):
                    await sec.get("t", store=True)
            return list(scope.failed), scope.outage is not None, scope.leader

    async def run():
        return await asyncio.gather(*(call() for _ in range(3)))
    assert asyncio.run(run()) == [(["https://www.sec.gov/t"], True, None)] * 3
    assert len(sec.paths) == provider._MAX_RETRIES


def test_a_read_cut_short_by_another_response_is_tried_again(monkeypatch):
    """L'appel A, deja en panne, n'a droit qu'a un essai ; l'appel B, sain, qui partage sa lecture garde ses cinq essais."""
    seen = Counter()

    def answer(request):
        seen[request.url.path] += 1
        ok = request.url.path == "/t" and seen["/t"] >= 3
        return httpx.Response(200, text="ok") if ok else httpx.Response(503)
    sec = _Sec(monkeypatch, answer=answer, delay=0.005)

    async def broken(started):
        with provider.outage_scope():
            with pytest.raises(EdgarError):
                await sec.get("down")
            sec.hold = asyncio.Event()
            read = asyncio.create_task(sec.get("t", store=True))
            await _until(lambda: sec.p._flights)
            started.set()
            await _until(lambda: sec.p._flights["www:t"].waiting == 2)          # B attend la lecture de A
            sec.hold.set()
            with pytest.raises(EdgarError):
                await read

    async def healthy(started):
        await started.wait()
        with provider.outage_scope() as scope:
            return await sec.get("t", store=True), scope.outage, scope.failed

    async def run():
        started = asyncio.Event()
        return (await asyncio.gather(broken(started), healthy(started)))[1]
    assert asyncio.run(run()) == ("ok", None, {}) and seen["/t"] == 3 and sec.idle()


def test_a_stale_copy_covers_a_shared_failure(monkeypatch):
    sec = _Sec(monkeypatch)

    async def run():
        await sec.get("t", store=True)
        sec.answer = lambda r: httpx.Response(503)
        return await asyncio.gather(*(sec.get("t", store=True, ttl=0) for _ in range(3)))
    assert asyncio.run(run()) == ["body /t"] * 3


def test_a_closed_loop_leaves_nothing_to_the_next_one(monkeypatch):
    """Boucle fermee sans annuler ses taches : lectures, file et minuteur restent ; la boucle suivante repart de zero."""
    sec = _Sec(monkeypatch, interval=0.3)

    async def left():
        sec.hold = asyncio.Event()
        sec.left = [asyncio.create_task(sec.get(f"t{i}", store=True)) for i in range(6)]
        await _until(lambda: sec.paths)
        await asyncio.sleep(0.01)
    loop = asyncio.new_event_loop()
    loop.run_until_complete(left())
    loop.close()
    sec.hold = None
    monkeypatch.setattr(provider, "_MIN_INTERVAL", 0.0)

    async def again():
        return await asyncio.wait_for(asyncio.gather(*(sec.get(f"t{i}", store=True) for i in range(6))), 5)
    assert asyncio.run(again()) == [f"body /t{i}" for i in range(6)] and sec.idle()


def test_the_pace_holds_from_one_loop_to_the_next(monkeypatch):
    sec = _Sec(monkeypatch, interval=0.2)
    for i in range(2):
        asyncio.run(sec.get(f"{i}"))
    assert sec.starts[1] - sec.starts[0] >= 0.2 - 0.032


def test_an_unfinished_read_does_not_survive_its_event_loop(monkeypatch):
    sec = _Sec(monkeypatch)

    async def left_behind():
        sec.hold = asyncio.Event()
        sec.left = [asyncio.create_task(sec.get(f"t{i}", store=True)) for i in range(6)]
        await _until(lambda: len(sec.paths) == provider._MAX_CONCURRENCY)
    asyncio.run(left_behind())
    sec.hold = None

    async def again():
        return await asyncio.wait_for(asyncio.gather(*(sec.get(f"t{i}", store=True) for i in range(6))), 5)
    for _ in range(2):
        assert asyncio.run(again()) == [f"body /t{i}" for i in range(6)]
    assert sec.idle()


# ------------------------------------------------------------------ file unique des requetes

async def _queued(sec, calls):
    """``calls`` : (nom, nombre de requetes), dans l'ordre d'arrivee ; toutes en file avant le premier depart utile."""
    sec.hold = asyncio.Event()
    plugs = [asyncio.create_task(sec.get(f"plug{i}")) for i in range(provider._MAX_CONCURRENCY)]
    await _until(lambda: sec.open == provider._MAX_CONCURRENCY)

    async def call(name, n):
        with request_queue.call_scope():
            await asyncio.gather(*(sec.get(f"{name}/{i}") for i in range(n)))
    tasks = [asyncio.create_task(call(*c)) for c in calls]
    await _until(lambda: len(sec.p._queue.waiting) == sum(n for _, n in calls))
    sec.hold.set()
    await asyncio.gather(*plugs, *tasks)
    return [p.split("/")[1] for p in sec.paths[provider._MAX_CONCURRENCY:]]


def test_the_first_ten_requests_of_each_call_then_the_oldest_call(monkeypatch):
    sec = _Sec(monkeypatch)
    order = asyncio.run(_queued(sec, [("a", 14), ("b", 14), ("c", 3)]))
    assert request_queue.FIRST == 10
    assert order == ["a"] * 10 + ["b"] * 10 + ["c"] * 3 + ["a"] * 4 + ["b"] * 4
    assert sec.idle()


def test_late_requests_follow_the_order_of_the_calls(monkeypatch):
    """Les requetes au-dela des dix premieres d'un appel plus ancien passent avant celles d'un appel plus recent, meme arrivees apres."""
    sec = _Sec(monkeypatch)

    async def run():
        sec.hold = asyncio.Event()
        plugs = [asyncio.create_task(sec.get(f"plug{i}")) for i in range(provider._MAX_CONCURRENCY)]
        await _until(lambda: sec.open == provider._MAX_CONCURRENCY)
        second, later = asyncio.Event(), []

        async def call(name, n, before=None, after=None):
            with request_queue.call_scope():
                now = [asyncio.create_task(sec.get(f"{name}/{i}")) for i in range(n)]
                if after:
                    after.set()
                if before:
                    await before.wait()
                    later.extend(asyncio.create_task(sec.get(f"{name}/x{i}")) for i in range(3))
                await asyncio.gather(*now)
        a = asyncio.create_task(call("a", 10, before=second))
        await asyncio.sleep(0)
        b = asyncio.create_task(call("b", 13, after=second))
        await _until(lambda: len(sec.p._queue.waiting) == 26)
        sec.hold.set()
        await asyncio.gather(*plugs, a, b, *later)
    asyncio.run(run())
    order = [p.split("/")[1] for p in sec.paths[provider._MAX_CONCURRENCY:]]
    assert order == ["a"] * 10 + ["b"] * 10 + ["a"] * 3 + ["b"] * 3


def test_requests_outside_a_call_keep_their_order(monkeypatch):
    sec = _Sec(monkeypatch)

    async def run():
        await asyncio.gather(*(sec.get(f"{i}") for i in range(30)))
    asyncio.run(run())
    assert sec.paths == [f"/{i}" for i in range(30)] and sec.most <= provider._MAX_CONCURRENCY


def test_a_request_outside_a_call_is_not_starved(monkeypatch):
    sec = _Sec(monkeypatch)

    async def run():
        sec.hold = asyncio.Event()
        with request_queue.call_scope():
            busy = [asyncio.create_task(sec.get(f"call/{i}")) for i in range(40)]
        await _until(lambda: len(sec.p._queue.waiting) == 36)
        alone = asyncio.create_task(sec.get("alone"))
        await _until(lambda: len(sec.p._queue.waiting) == 37)
        sec.hold.set()
        await asyncio.gather(alone, *busy)
    asyncio.run(run())
    assert sec.paths.index("/alone") == request_queue.FIRST


def test_pace_and_bound_hold_across_calls_and_loops(monkeypatch):
    """Intervalle minimal entre deux departs (nouveaux essais et changement de boucle compris), quatre requetes ouvertes au plus."""
    seen = Counter()

    def answer(request):
        seen[request.url.path] += 1
        return httpx.Response(503 if seen[request.url.path] == 1 and request.url.path.endswith("2") else 200, text="x")
    sec = _Sec(monkeypatch, interval=0.05, delay=0.15, answer=answer)

    async def call(name):
        with request_queue.call_scope():
            await asyncio.gather(*(sec.get(f"{name}{i}") for i in range(4)))

    async def run(names):
        await asyncio.gather(*(call(n) for n in names))
    asyncio.run(run("ab"))
    asyncio.run(run("c"))
    assert len(sec.starts) == 12 + 3 and 1 < sec.most <= provider._MAX_CONCURRENCY
    # l'horloge de Windows avance par pas d'environ 16 ms : deux pas de marge
    assert min(b - a for a, b in pairwise(sec.starts)) >= 0.05 - 0.032


@pytest.mark.parametrize("interval", [0.0, 0.004])
def test_cancelled_requests_lose_no_slot(monkeypatch, interval):
    """Annulations a tous les moments : en file, place accordee mais pas encore partie, requete ouverte."""
    sec = _Sec(monkeypatch, interval=interval, delay=0.002)

    async def run():
        for turns in range(40):
            tasks = [asyncio.create_task(sec.get(f"{turns}/{i}", store=i % 2 == 0)) for i in range(7)]
            for _ in range(turns):
                await asyncio.sleep(0)
            for task in tasks[turns % 3::2]:
                task.cancel()
            await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 5)
            assert sec.idle(), turns
        return await asyncio.wait_for(sec.get("last"), 5)
    assert asyncio.run(run()) == "body /last" and sec.most <= provider._MAX_CONCURRENCY


def test_a_granted_request_cancelled_before_it_leaves_gives_its_turn_back():
    async def run():
        q = request_queue.RequestQueue(1, lambda: 0.0)
        rank = request_queue.rank()
        async with q.request():
            first, second = (asyncio.create_task(q.turn(rank, slot=True)) for _ in range(2))
            await asyncio.sleep(0)
        assert q.granted is not None and q.free == 0 and len(q.waiting) == 1      # tour donne a ``first``, pas encore repris
        await _cancel(first)
        await asyncio.wait_for(second, 1)
        return q.free, q.granted, q.waiting
    assert asyncio.run(run()) == (0, None, [])


def test_a_waiter_cancelled_just_before_its_turn_is_skipped():
    async def run():
        q = request_queue.RequestQueue(1, lambda: 0.0)
        async with q.request():
            first, second = (asyncio.create_task(q.turn(request_queue.rank(), slot=True)) for _ in range(2))
            await asyncio.sleep(0)
            first.cancel()                            # son tour n'est pas encore rendu quand la place se libere
        await asyncio.wait_for(second, 1)
        with pytest.raises(asyncio.CancelledError):
            await first
        return q.free, q.granted, q.waiting
    assert asyncio.run(run()) == (0, None, [])


def test_the_tool_boundary_sets_the_call_and_the_raw_memory():
    seen = []

    @tool_errors
    async def tool(fail):
        seen.append((request_queue.current(), raw_files._scoped.get()))
        if fail:
            raise ValueError("x")

    async def run():
        await asyncio.gather(tool(False), tool(False))
        with pytest.raises(ToolError):
            await tool(True)
        return request_queue.current(), raw_files._scoped.get()
    assert asyncio.run(run()) == (None, None)
    assert len({c.order for c, _ in seen}) == 3 and len({id(f) for _, f in seen[:2]}) == 2
    assert [c.order for c, _ in seen] == sorted(c.order for c, _ in seen)


# ------------------------------------------------------------------ progression

def _tool(server, body):
    """Outil de test enregistre comme ceux du serveur."""
    @server.tool()
    @tool_errors
    async def slow() -> str:
        """Test tool."""
        return await body()
    return server


def _quick(monkeypatch, every=0.02, heartbeat=0.06):
    monkeypatch.setattr(progress, "EVERY_S", every)
    monkeypatch.setattr(progress, "HEARTBEAT_S", heartbeat)


def _reporters():
    return [t for t in asyncio.all_tasks() if t.get_name() == progress.TASK_NAME]


async def test_progress_follows_the_sec_requests(monkeypatch):
    sec = _Sec(monkeypatch, delay=0.01)
    _quick(monkeypatch)
    got = []

    async def body():
        for i in range(12):
            await sec.get(f"{i}")
        await asyncio.sleep(0.25)                     # plus aucune requete : battements seulement
        return "done"

    async def on_progress(value, total, message):
        got.append((value, total, message))
    async with Client(_tool(build_server(), body), mode="legacy") as c:      # vrai message JSON-RPC, avec jeton
        result = await c.call_tool("slow", {}, progress_callback=on_progress)
        assert not _reporters()
    assert result.content[0].text == "done"
    values = [v for v, _, _ in got]
    assert len(values) >= 4 and all(a < b for a, b in pairwise(values)) and 12 <= values[-1] < 13
    assert all(t is None and m.isascii() and len(m) < 80 for _, t, m in got)
    assert got[-1][2] == "Still working: 12 SEC requests completed"


async def test_no_token_no_reporter(monkeypatch):
    _quick(monkeypatch)
    seen = []

    async def body():
        await asyncio.sleep(0.05)
        seen.extend(_reporters())
        return "done"
    async with Client(_tool(build_server(), body)) as c:                    # protocole recent : ``_meta`` toujours present
        assert (await c.call_tool("slow", {})).content[0].text == "done"
    assert not seen


async def _with_context(tool, report):
    """``tool`` sous un contexte MCP dont l'envoi est ``report``."""
    class Context:
        class request_context:
            meta = {"progress_token": 1}  # noqa: RUF012
        report_progress = staticmethod(report)
    with progress.tool_context(Context()):
        return await tool()


async def test_a_failing_or_stuck_client_changes_nothing(monkeypatch):
    _quick(monkeypatch, 0.005, 0.005)

    @tool_errors
    async def tool():
        await asyncio.sleep(0.05)
        return "done"

    async def broken(*a):
        raise RuntimeError("gone")

    async def stuck(*a):
        await asyncio.Event().wait()
    for report in (broken, stuck):
        assert await asyncio.wait_for(_with_context(tool, report), 1) == "done"
        assert not _reporters()


@pytest.mark.parametrize("how", ["error", "cancel"])
async def test_the_reporter_ends_with_a_failed_or_cancelled_tool(monkeypatch, how):
    _quick(monkeypatch, 0.005, 0.005)
    sent = []

    @tool_errors
    async def tool():
        await asyncio.sleep(0.03)
        if how == "error":
            raise ValueError("x")
        await asyncio.Event().wait()

    async def report(*a):
        sent.append(a)
    task = asyncio.create_task(_with_context(tool, report))
    await _until(lambda: sent)
    if how == "cancel":
        await _cancel(task)
    else:
        with pytest.raises(ToolError):
            await task
    assert not _reporters()


async def test_the_throttle(monkeypatch):
    """Beaucoup de requetes, peu d'envois ; sans requete, un battement seulement apres ``HEARTBEAT_S``."""
    _quick(monkeypatch, 0.05, 10.0)
    sent = []

    @tool_errors
    async def tool():
        for _ in range(40):
            request_queue.current().completed += 1
            await asyncio.sleep(0.005)
        await asyncio.sleep(0.2)

    async def report(*a):
        sent.append(a)
    loop = asyncio.get_running_loop()
    start = loop.time()
    await _with_context(tool, report)
    periods = (loop.time() - start) / progress.EVERY_S
    assert 2 <= len(sent) <= periods + 1 and sent[-1][0] == 40     # une par periode au plus, aucun battement


async def test_the_tool_list_is_unchanged_by_the_context():
    async with Client(build_server()) as c:
        for t in (await c.list_tools()).tools:
            assert not {"ctx", "context"} & set(t.input_schema.get("properties", {}))
