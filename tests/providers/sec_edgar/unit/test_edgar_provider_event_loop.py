"""A shared provider must survive several asyncio.run() calls in one process.

A batch process may call the in-process service several times, each through its own
asyncio.run(). A client, semaphore or lock bound to the first (now closed) event loop broke every
later call: 'RuntimeError: Event loop is closed' (2026-11-06)."""
from __future__ import annotations

import asyncio
import time

from value_machine.providers.sec_edgar import provider


def test_a_second_event_loop_gets_a_fresh_client():
    p = provider.EdgarProvider()
    c1 = asyncio.run(p._get_client())
    c2 = asyncio.run(p._get_client())
    assert c2 is not c1


def test_the_same_event_loop_reuses_one_client():
    p = provider.EdgarProvider()

    async def twice():
        return await p._get_client(), await p._get_client()

    a, b = asyncio.run(twice())
    assert a is b


def test_the_queue_works_under_contention_in_a_second_event_loop(monkeypatch):
    p = provider.EdgarProvider()

    async def hold():
        await p._get_client()
        async with p._queue.request():
            await asyncio.sleep(0.001)

    async def contend():
        await asyncio.gather(*(hold() for _ in range(provider._MAX_CONCURRENCY + 3)))

    monkeypatch.setattr(provider, "_MIN_INTERVAL", 0.0)
    asyncio.run(contend())
    asyncio.run(contend())          # raised "bound to a different event loop" before the fix


def test_cache_and_pacing_state_survive_a_new_event_loop():
    p = provider.EdgarProvider()
    asyncio.run(p._get_client())
    p._cache["k"] = provider._CacheEntry(fetched_at=time.monotonic(), text="t")
    p._queue.last_at = 123.0
    asyncio.run(p._get_client())
    assert p._cache["k"].text == "t" and p._queue.last_at == 123.0
