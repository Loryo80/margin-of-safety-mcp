"""Revue de code 2026-12-07 : chaque defaut corrige a son test.

Regle 6 (CLAUDE.md) : 2 = erreur outil/fournisseur, 3 = donnee manquante ; une erreur sur
un ticker n'arrete jamais les autres. Regle des caches : un cache ne fait jamais echouer
une analyse (corrompu -> refaire, ecriture impossible -> ignoree)."""
from __future__ import annotations

import asyncio
import gzip
import json
import time
from datetime import date

import httpx
import pytest

from value_machine import cli, disk_cache, pipeline
from value_machine.providers.fred.errors import ErrorCode as FredCode
from value_machine.providers.fred.errors import FredError
from value_machine.providers.prices import alpaca
from value_machine.providers.prices.pit import PriceError
from value_machine.providers.sec_edgar import instance


@pytest.fixture
def ua(monkeypatch):
    monkeypatch.setenv("SEC_USER_AGENT", "ValueMachineTests research (tests@value-machine.invalid)")


# ------------------------------------------------------------------ 1. FRED dans `vm value`

@pytest.mark.parametrize("exc,code", [
    (FredError(FredCode.TIMEOUT, "lent"), 2),
    (FredError(FredCode.UPSTREAM_ERROR, "503"), 2),
    (FredError(FredCode.INVALID_CREDENTIALS, "cle refusee"), 2),
    (FredError(FredCode.MISSING_CREDENTIALS, "pas de cle"), 3),
    (FredError(FredCode.NO_RESULTS, "vide"), 3),
    (alpaca.PriceProviderError("HTTP 503"), 2),
    (alpaca.PriceAuthError("refuse"), 2),
    (PriceError("split incoherent"), 3),
])
def test_value_errors_map_to_exit_codes_and_never_crash(ua, monkeypatch, capsys, exc, code):
    async def boom(*a, **k):
        raise exc
    monkeypatch.setattr(pipeline, "valuation_report", boom)
    assert cli.main(["value", "x"]) == code
    capsys.readouterr().out.encode("ascii")


def test_value_continues_after_a_fred_outage_on_one_ticker(ua, monkeypatch, capsys):
    async def maybe(ticker, **k):
        raise FredError(FredCode.TIMEOUT, "lent") if ticker == "a" else PriceError("x")
    monkeypatch.setattr(pipeline, "valuation_report", maybe)
    assert cli.main(["value", "a", "b"]) == 2
    out = capsys.readouterr().out
    assert "ERROR FRED [TIMEOUT]" in out and "ERROR prix : x" in out and "A=2 ; B=3" in out


# ------------------------------------------------------------------ 2-3. Alpaca : reseau et HTTP

def _client(handler):
    return httpx.AsyncClient(base_url="https://x", transport=httpx.MockTransport(handler))


def _paged(handler):
    async def go():
        async with _client(handler) as c:
            return await alpaca._paged(c, "/v2/stocks/X/bars", {}, "bars")
    return asyncio.run(go())


def test_network_failure_is_a_provider_error():
    def handler(request):
        raise httpx.ConnectError("wifi coupe", request=request)
    with pytest.raises(alpaca.PriceProviderError, match="network failure"):
        _paged(handler)


@pytest.mark.parametrize("status", [429, 500, 502, 503])
def test_rate_limit_and_5xx_are_provider_errors(status):
    with pytest.raises(alpaca.PriceProviderError):
        _paged(lambda r: httpx.Response(status, text="indisponible"))


def test_404_is_missing_data_not_a_provider_error():
    with pytest.raises(PriceError) as e:
        _paged(lambda r: httpx.Response(404, text="not found"))
    assert not isinstance(e.value, alpaca.PriceProviderError)


@pytest.mark.parametrize("body", ["<html>proxy</html>", "[1, 2]"])
def test_unexpected_body_is_a_provider_error(body):
    with pytest.raises(alpaca.PriceProviderError):
        _paged(lambda r: httpx.Response(200, text=body))


def test_auth_errors():
    with pytest.raises(alpaca.PriceAuthError, match="refused the credentials"):
        _paged(lambda r: httpx.Response(401, text="unauthorized"))
    with pytest.raises(alpaca.PriceAuthError, match="outside the subscription"):
        _paged(lambda r: httpx.Response(403, text='{"message":"subscription does not permit"}'))


# ------------------------------------------------------------------ 4. actions sur titres illisibles

BARS = [{"t": "2024-01-02", "c": 10.0}, {"t": "2024-01-03", "c": 5.0}]


@pytest.mark.parametrize("actions", [
    {"forward_splits": [{"symbol": "X", "ex_date": "2024-01-03", "new_rate": 2, "old_rate": 0}]},
    {"forward_splits": [{"symbol": "X", "ex_date": "2024-01-03", "new_rate": -2, "old_rate": 1}]},
    {"forward_splits": [{"symbol": "X", "new_rate": 2, "old_rate": 1}]},
    {"forward_splits": [{"symbol": "X", "ex_date": "pas une date", "new_rate": 2, "old_rate": 1}]},
    {"reverse_splits": [{"symbol": "X", "ex_date": "2024-01-03", "new_rate": None, "old_rate": 1}]},
    {"cash_dividends": [{"symbol": "X", "ex_date": "2024-01-03"}]},
    {"cash_dividends": [{"symbol": "X", "ex_date": "2024-01-03", "rate": "abc"}]},
])
def test_malformed_corporate_action_is_a_price_error(actions):
    with pytest.raises(PriceError):
        alpaca.merge(BARS, actions, "X")


@pytest.mark.parametrize("new,old", [(2, 0), (-2, 1), (0, 1), (2, -1)])
def test_non_positive_split_rates_are_rejected_explicitly(new, old):
    actions = {"forward_splits": [{"symbol": "X", "ex_date": "2024-01-03", "new_rate": new, "old_rate": old}]}
    with pytest.raises(PriceError, match="non-positive rate"):
        alpaca.merge(BARS, actions, "X")


def test_missing_keys_message_is_english(monkeypatch):
    for n in ("ALPACA_API_KEY", "ALPACA_SECRET_KEY"):
        monkeypatch.delenv(n, raising=False)
    with pytest.raises(alpaca.PriceAuthError, match="ALPACA_API_KEY / ALPACA_SECRET_KEY are not set"):
        alpaca.credentials()


def test_other_symbols_and_non_dict_entries_are_ignored():
    bars = alpaca.merge(BARS, {"forward_splits": ["bruit", {"symbol": "Y", "ex_date": "?", "new_rate": 0,
                                                            "old_rate": 0}]}, "X")
    assert [b.split_ratio for b in bars] == [1.0, 1.0]


# ------------------------------------------------------------------ 5. cache de prix corrompu

def test_corrupted_price_cache_is_refetched_not_fatal(tmp_path, monkeypatch):
    monkeypatch.setenv(instance.CACHE_ENV, str(tmp_path))
    monkeypatch.setenv(alpaca.KEY_ENV, "k")
    monkeypatch.setenv(alpaca.SECRET_ENV, "s")
    calls = []

    async def fake(client, path, params, key):
        calls.append(path)
        return BARS if key == "bars" else {}

    monkeypatch.setattr(alpaca, "_paged", fake)
    args = ("X", date(2024, 1, 2), date(2024, 1, 3))
    asyncio.run(alpaca.fetch_bars(*args, today=date(2026, 1, 1)))
    cache = alpaca._cache_path("X", *args[1:])
    for broken in (b"", b"\x1f\x8b\x08\x00" + b"\x00" * 6 + b"garbage", gzip.compress(b"{}"),
                   gzip.compress(json.dumps({"fetched_on": "2025-01-01", "bars": [{"day": "x"}]}).encode())):
        cache.write_bytes(broken)
        n = len(calls)
        assert len(asyncio.run(alpaca.fetch_bars(*args, today=date(2026, 1, 1)))) == 2
        assert len(calls) == n + 2                          # re-telecharge, cache repare
    assert not list(cache.parent.glob("*.tmp"))


# ------------------------------------------------------------------ 6. zlib.error

def _corrupt_gzip() -> bytes:
    good = gzip.compress(b"x" * 5000)
    return good[:12] + bytes(b ^ 0xFF for b in good[12:40]) + good[40:]


def test_deflate_corruption_is_a_cache_miss(tmp_path, monkeypatch):
    monkeypatch.setenv(instance.CACHE_ENV, str(tmp_path))
    monkeypatch.setenv(disk_cache.ENV_DISABLE, "1")
    disk_cache.put("sec", "k", "v")
    next((tmp_path / "http" / "sec").iterdir()).write_bytes(_corrupt_gzip())
    assert disk_cache.get("sec", "k", 60) is None
    p = tmp_path / "f.facts.json.gz"
    p.write_bytes(_corrupt_gzip())
    assert instance._load_facts(p) is None


# ------------------------------------------------------------------ 7. ecriture impossible

def test_write_atomic_failure_is_reported_not_raised(tmp_path):
    blocker = tmp_path / "fichier"
    blocker.write_text("x")
    assert disk_cache.write_atomic(blocker / "sous" / "a.gz", b"data") is False
    assert disk_cache.write_atomic(tmp_path / "ok" / "a.gz", b"data") is True
    assert not list(tmp_path.rglob("*.tmp"))


def test_write_atomic_does_not_collide_with_another_writer_temp_file(tmp_path):
    target = tmp_path / "a.json.gz"
    target.with_suffix(".tmp").mkdir()                      # fichier temporaire d'un autre processus
    (tmp_path / "a.json.gz.tmp").mkdir()
    assert disk_cache.write_atomic(target, b"data") and target.read_bytes() == b"data"


def test_unwritable_facts_cache_still_returns_the_parsed_facts(tmp_path, monkeypatch):
    from tests.providers.sec_edgar.unit.test_edgar_instance import XML
    monkeypatch.setenv(instance.CACHE_ENV, str(tmp_path))
    xml_path = instance._cache_path(42, "acc")
    xml_path.parent.mkdir(parents=True)
    xml_path.write_bytes(gzip.compress(XML))
    instance._facts_path(42, "acc").mkdir()                   # impossible d'y ecrire un fichier
    facts = asyncio.run(instance.fetch_instance(42, "acc"))
    assert facts == instance.parse_instance(XML)


# ------------------------------------------------------------------ 8. version de l'extraction

def test_facts_from_another_extraction_version_are_ignored(tmp_path, monkeypatch):
    p = tmp_path / "a.facts.json.gz"
    f = [instance.InstanceFact("Cash", "us-gaap", 1.0, "USD", None, date(2025, 1, 1))]
    assert instance._dump_facts(p, f) and instance._load_facts(p) == f
    monkeypatch.setattr(instance, "FACTS_VERSION", instance.FACTS_VERSION + 1)
    assert instance._load_facts(p) is None
    p.write_bytes(gzip.compress(json.dumps([["Cash", "us-gaap", 1.0, "USD", None, "2025-01-01", []]]).encode()))
    assert instance._load_facts(p) is None                     # ancien format sans version


def test_corrupted_xml_cache_is_downloaded_again(tmp_path, monkeypatch):
    from tests.providers.sec_edgar.unit.test_edgar_instance import XML
    monkeypatch.setenv(instance.CACHE_ENV, str(tmp_path))
    xml_path = instance._cache_path(42, "acc")
    xml_path.parent.mkdir(parents=True)
    xml_path.write_bytes(_corrupt_gzip())
    calls = []

    class P:
        async def fetch(self, path, **k):
            calls.append(path)
            if path.endswith("index.json"):
                return json.dumps({"directory": {"item": [{"name": "a-20250101_htm.xml"}]}})
            return XML.decode()

    monkeypatch.setattr(instance.provider, "get_provider", lambda: P())
    assert asyncio.run(instance.fetch_instance(42, "acc")) == instance.parse_instance(XML)
    assert len(calls) == 2 and instance._load_xml(xml_path) == XML


# ------------------------------------------------------------------ 9. fraicheur disque -> memoire

def test_disk_hit_keeps_its_age_in_the_memory_cache(monkeypatch):
    from value_machine.providers.sec_edgar import provider as sec
    p = sec.EdgarProvider()
    monkeypatch.setattr(disk_cache, "get", lambda ns, key, ttl: ("corps", 3500.0))

    async def no_network(url):
        raise AssertionError("pas de reseau attendu")

    monkeypatch.setattr(p, "_fetch_live", no_network)
    before = time.monotonic()
    assert asyncio.run(p.fetch("api/x", host="data", fresh_ttl=3600)) == "corps"
    assert p._cache["data:api/x"].fetched_at <= before - 3499


def test_unparseable_cached_xml_is_downloaded_again(tmp_path, monkeypatch):
    from tests.providers.sec_edgar.unit.test_edgar_instance import XML
    monkeypatch.setenv(instance.CACHE_ENV, str(tmp_path))
    xml_path = instance._cache_path(42, "acc")
    xml_path.parent.mkdir(parents=True)
    xml_path.write_bytes(gzip.compress(b"<broken"))          # gzip valide, XML invalide
    calls = []

    class P:
        async def fetch(self, path, **k):
            calls.append(path)
            if path.endswith("index.json"):
                return json.dumps({"directory": {"item": [{"name": "a-20250101_htm.xml"}]}})
            return XML.decode()

    monkeypatch.setattr(instance.provider, "get_provider", lambda: P())
    assert asyncio.run(instance.fetch_instance(42, "acc")) == instance.parse_instance(XML)
    assert len(calls) == 2


def test_alpaca_retries_then_succeeds(_no_alpaca_wait):
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) < 3:
            return httpx.Response(429, text="slow down", headers={"Retry-After": "7"})
        return httpx.Response(200, json={"bars": [{"t": "2020-01-02", "c": 1.0}]})
    assert _paged(handler) == [{"t": "2020-01-02", "c": 1.0}]
    assert len(calls) == 3 and _no_alpaca_wait.count(7.0) == 2


def test_alpaca_gives_up_after_max_attempts(_no_alpaca_wait):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(503, text="down")
    with pytest.raises(alpaca.PriceProviderError, match="503"):
        _paged(handler)
    assert len(calls) == alpaca.MAX_ATTEMPTS == 5
    assert [w for w in _no_alpaca_wait if w >= 2.0] == [2.0, 4.0, 8.0, 16.0]


def test_alpaca_404_not_retried():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(404, text="nope")
    with pytest.raises(PriceError):
        _paged(handler)
    assert len(calls) == 1


def test_alpaca_pacing_spaces_requests(monkeypatch, _no_alpaca_wait):
    monkeypatch.setattr(alpaca, "MIN_INTERVAL", 0.5)
    monkeypatch.setattr(alpaca.time, "monotonic", lambda: 100.0)

    async def go():
        for _ in range(3):
            await alpaca._pace()
    asyncio.run(go())
    assert _no_alpaca_wait == [0.5, 1.0]


def test_alpaca_symbol_mapping():
    assert alpaca.alpaca_symbol(" bf-b ") == "BF.B" and alpaca.alpaca_symbol("META") == "META"
