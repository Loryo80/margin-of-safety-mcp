"""REGISTER S49.1 : un CUSIP commencant par une lettre (CINS, emetteur etranger) se demande en ID_CINS."""
from __future__ import annotations

import asyncio
import json

import httpx

from value_machine import disk_cache
from value_machine.providers import openfigi


def run(monkeypatch, cusips, cached=None):
    sent: list[dict] = []
    store = dict(cached or {})

    def handler(request):
        jobs = json.loads(request.content)
        sent.extend(jobs)
        return httpx.Response(200, json=[{"data": [{"ticker": "AAA"}]} for _ in jobs])

    real = httpx.AsyncClient
    monkeypatch.setattr(openfigi.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(disk_cache, "get", lambda ns, key, age: (store[key], 0) if key in store else None)
    monkeypatch.setattr(disk_cache, "put", lambda ns, key, value: store.__setitem__(key, value))
    out, reason = asyncio.run(openfigi.tickers(cusips))
    return sent, out, reason


def test_a_cins_is_asked_as_cins_and_a_cusip_unchanged(monkeypatch):
    sent, out, reason = run(monkeypatch, ["G1151C101", "037833100"])
    assert [(j["idType"], j["idValue"]) for j in sent] == [("ID_CINS", "G1151C101"), ("ID_CUSIP", "037833100")]
    assert out == {"G1151C101": "AAA", "037833100": "AAA"} and reason is None


def test_a_miss_cached_by_the_old_request_is_asked_again(monkeypatch):
    sent, out, _ = run(monkeypatch, ["G1151C101"], cached={"G1151C101": json.dumps({"ticker": None})})
    assert [j["idType"] for j in sent] == ["ID_CINS"] and out == {"G1151C101": "AAA"}
