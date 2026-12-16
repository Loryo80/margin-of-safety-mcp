"""Serveur margin-of-safety-mcp : squelette, enveloppe d'erreur, version, selftest, cache."""
from __future__ import annotations

import json
import os
from typing import Any

import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError
from mcp_helpers import call, err_payload

import value_machine
from value_machine import credentials
from value_machine.mcp import cachedir, errors, server
from value_machine.providers.fred import service as fred_service
from value_machine.providers.fred.errors import ErrorCode as FredErrorCode
from value_machine.providers.fred.errors import FredError
from value_machine.providers.prices import alpaca
from value_machine.providers.prices.pit import PriceError
from value_machine.providers.sec_edgar import service as sec_service
from value_machine.providers.sec_edgar.errors import EdgarError
from value_machine.providers.sec_edgar.errors import ErrorCode as EdgarErrorCode
from value_machine.quant.parser_xbrl import XbrlError


@pytest.fixture
def no_credentials(monkeypatch):
    for n in credentials.ENV_NAMES:
        monkeypatch.delenv(n, raising=False)


# ------------------------------------------------------------------ serveur

async def test_server_name_and_instructions():
    s = server.build_server()
    assert s.name == "margin-of-safety"
    text = s.instructions.lower()
    assert "read-only" in text and "no recommendation" in text and "buffett_review" in text


async def test_core_tools_listed_with_output_schema():
    async with Client(server.build_server()) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
    assert {"vm_version", "vm_selftest"} <= set(tools)


# ------------------------------------------------------------------ vm_version

async def test_version_reports_sources_without_values(monkeypatch, tmp_path):
    monkeypatch.setenv("FRED_API_KEY", "fred-SECRET-123")
    monkeypatch.setenv("VALUE_MACHINE_CACHE", str(tmp_path))
    r = await call("vm_version")
    assert not r.is_error
    sc = r.structured_content
    assert sc["sources"]["FRED_API_KEY"] is True
    assert set(sc["sources"]) == set(credentials.ENV_NAMES)
    assert sc["version"] == value_machine.__version__
    assert sc["cache_dir"] == str(tmp_path)
    assert "fred-SECRET-123" not in json.dumps(sc)
    assert "fred-SECRET-123" not in r.content[0].text


# ------------------------------------------------------------------ vm_selftest

def _forbid_network(monkeypatch):
    """SEC et Alpaca interdits ; FRED (toujours sonde) remplace par sa voie sans cle."""
    async def boom(*a, **k):
        raise AssertionError("no request expected")

    async def fred_keyless():
        return {"status": "ok", "probed": "GET fredgraph.csv for DGS10 -> parse -> range-check the latest value",
                "latest": {"date": "2026-12-04", "value": 4.1}}
    monkeypatch.setattr(sec_service, "selftest", boom)
    monkeypatch.setattr(fred_service, "selftest", fred_keyless)
    monkeypatch.setattr(alpaca, "fetch_bars", boom)


async def test_selftest_not_configured_makes_no_request(monkeypatch, no_credentials):
    _forbid_network(monkeypatch)
    r = await call("vm_selftest")
    assert not r.is_error
    nc = {"ok": False, "detail": "not_configured"}
    sc = r.structured_content
    assert sc["sec"] == nc and sc["alpaca"] == nc
    assert sc["fred"]["ok"] is True and "fredgraph.csv" in sc["fred"]["detail"]


async def test_selftest_alpaca_needs_both_keys(monkeypatch, no_credentials):
    _forbid_network(monkeypatch)
    monkeypatch.setenv("ALPACA_API_KEY", "only-the-key-id")
    r = await call("vm_selftest")
    assert r.structured_content["alpaca"] == {"ok": False, "detail": "not_configured"}


async def test_selftest_probes_configured_sources_and_masks(monkeypatch, no_credentials):
    ua = "Probe Tester probe@example.invalid"
    monkeypatch.setenv("SEC_USER_AGENT", ua)
    monkeypatch.setenv("FRED_API_KEY", "fredkey-abcdef")
    monkeypatch.setenv("ALPACA_API_KEY", "alpaca-id-xyz")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "alpaca-secret-uvw")
    seen: dict[str, Any] = {}

    async def sec_ok():
        return {"status": "ok", "probed": "GET ticker map", "user_agent": ua}

    async def fred_fail():
        raise FredError(FredErrorCode.UPSTREAM_ERROR, "boom api_key=fredkey-abcdef")

    async def bars(symbol, start, end, **k):
        seen["args"] = (symbol, start, end)
        raise RuntimeError("denied for alpaca-secret-uvw")

    monkeypatch.setattr(sec_service, "selftest", sec_ok)
    monkeypatch.setattr(fred_service, "selftest", fred_fail)
    monkeypatch.setattr(alpaca, "fetch_bars", bars)
    r = await call("vm_selftest")
    sc = r.structured_content
    assert sc["sec"]["ok"] is True and sc["fred"]["ok"] is False and sc["alpaca"]["ok"] is False
    dumped = json.dumps(sc) + r.content[0].text
    for secret in (ua, "fredkey-abcdef", "alpaca-id-xyz", "alpaca-secret-uvw"):
        assert secret not in dumped
    assert "RuntimeError" in sc["alpaca"]["detail"] and "[redacted]" in sc["alpaca"]["detail"]
    symbol, start, end = seen["args"]
    assert symbol == "SPY" and (end - start).days == 10


async def test_selftest_alpaca_ok(monkeypatch, no_credentials):
    monkeypatch.setenv("ALPACA_API_KEY", "alpaca-id-xyz")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "alpaca-secret-uvw")

    async def bars(symbol, start, end, **k):
        return [object(), object()]
    monkeypatch.setattr(alpaca, "fetch_bars", bars)
    r = await call("vm_selftest")
    assert r.structured_content["alpaca"]["ok"] is True


# ------------------------------------------------------------------ cache

def test_cache_default_only_when_unset(monkeypatch, tmp_path):
    monkeypatch.setenv("VALUE_MACHINE_CACHE", str(tmp_path))
    assert cachedir.apply_default() == tmp_path
    monkeypatch.delenv("VALUE_MACHINE_CACHE")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    p = cachedir.apply_default()
    assert p.is_dir() and os.environ["VALUE_MACHINE_CACHE"] == str(p) and "margin-of-safety-mcp" in str(p)
    assert str(p).startswith(str(tmp_path))


@pytest.mark.parametrize("platform, expected", [
    ("win32", ("LOCALAPPDATA", "margin-of-safety-mcp", "Cache")),
    ("linux", ("XDG", "margin-of-safety-mcp")),
    ("darwin", ("HOME", "Library", "Caches", "margin-of-safety-mcp")),
])
def test_user_cache_dir_per_platform(monkeypatch, tmp_path, platform, expected):
    monkeypatch.setattr(cachedir.sys, "platform", platform)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "LOCALAPPDATA"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "XDG"))
    monkeypatch.setattr(cachedir.Path, "home", lambda: tmp_path / "HOME")
    assert cachedir.user_cache_dir() == tmp_path.joinpath(*expected)


def test_user_cache_dir_linux_without_xdg(monkeypatch, tmp_path):
    monkeypatch.setattr(cachedir.sys, "platform", "linux")
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    monkeypatch.setattr(cachedir.Path, "home", lambda: tmp_path)
    assert cachedir.user_cache_dir() == tmp_path / ".cache" / "margin-of-safety-mcp"


def test_cli_does_not_touch_cache_default(monkeypatch):
    monkeypatch.delenv("VALUE_MACHINE_CACHE", raising=False)
    pytest.importorskip("value_machine.cli")              # CLI de recherche : absente du depot public
    assert "VALUE_MACHINE_CACHE" not in os.environ


# ------------------------------------------------------------------ main

def test_main_version_prints_one_line(capsys):
    with pytest.raises(SystemExit) as e:
        server.main(["--version"])
    assert e.value.code == 0
    out = capsys.readouterr().out
    assert out.strip() == f"margin-of-safety-mcp {value_machine.__version__}"
    assert out.count("\n") == 1


def test_main_help_exits_zero(capsys):
    with pytest.raises(SystemExit) as e:
        server.main(["--help"])
    assert e.value.code == 0
    assert "margin-of-safety-mcp" in capsys.readouterr().out


def test_main_runs_stdio_after_cache_default(monkeypatch, tmp_path):
    monkeypatch.delenv("VALUE_MACHINE_CACHE", raising=False)
    monkeypatch.setattr(cachedir, "user_cache_dir", lambda: tmp_path / "vm-cache")
    ran = {}

    class Fake:
        def run(self, transport):
            ran["transport"] = transport
            ran["cache"] = os.environ.get("VALUE_MACHINE_CACHE")
    logged = {}
    monkeypatch.setattr(server.logging, "basicConfig", lambda **k: logged.update(k))
    monkeypatch.setenv("VM_LOG_LEVEL", "not-a-level")
    monkeypatch.setattr(server, "build_server", lambda: Fake())
    server.main([])
    assert ran == {"transport": "stdio", "cache": str(tmp_path / "vm-cache")}
    assert logged["stream"] is server.sys.stderr and logged["level"] == "WARNING"


def test_main_log_level_from_env(monkeypatch, tmp_path):
    monkeypatch.setenv("VALUE_MACHINE_CACHE", str(tmp_path))
    monkeypatch.setenv("VM_LOG_LEVEL", "debug")
    logged = {}
    monkeypatch.setattr(server.logging, "basicConfig", lambda **k: logged.update(k))
    monkeypatch.setattr(server, "build_server", lambda: type("F", (), {"run": lambda self, t: None})())
    server.main([])
    assert logged["level"] == "DEBUG"


async def test_debug_log_never_shows_a_credential(monkeypatch, tmp_path):
    """VM_LOG_LEVEL=DEBUG : httpx journalise l'URL complete (api_key=...) ; rien ne doit sortir."""
    import io
    import logging

    import httpx

    from value_machine.providers.fred import provider as fred_provider

    key = "fred-SECRET-key-0042"
    monkeypatch.setenv("VALUE_MACHINE_CACHE", str(tmp_path))
    monkeypatch.setenv("VM_LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("FRED_API_KEY", key)
    monkeypatch.setattr(server, "build_server", lambda: type("F", (), {"run": lambda self, t: None})())
    root = logging.getLogger()
    third = {n: logging.getLogger(n).level for n in ("httpx", "httpcore")}
    old_level = root.level
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)          # ce que basicConfig fait hors pytest (racine sans handler)
    prov = fred_provider.FredProvider()
    prov._client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, text="{}")))
    try:
        server.main([])
        await prov.fetch("series/observations", host="api", params={"series_id": "DGS10"},
                         fresh_ttl=0)
        logging.getLogger("value_machine.probe").debug("GET %s", f"https://x/?api_key={key}")
    finally:
        await prov.aclose()
        root.removeHandler(handler)
        root.setLevel(old_level)
        for name, level in third.items():
            logging.getLogger(name).setLevel(level)
        mask_filter = getattr(server, "SecretMaskFilter", None)
        for h in root.handlers:
            for f in [f for f in h.filters if mask_filter and isinstance(f, mask_filter)]:
                h.removeFilter(f)
    out = stream.getvalue()
    assert key not in out
    assert "GET https://x/?api_key=[redacted]" in out


def test_no_print_in_mcp_package():
    pkg = os.path.dirname(server.__file__)
    for name in os.listdir(pkg):
        if name.endswith(".py"):
            with open(os.path.join(pkg, name), encoding="utf-8") as f:
                assert "print(" not in f.read(), name


# ------------------------------------------------------------------ erreurs

async def test_tool_error_envelope():
    @errors.tool_errors
    async def boom():
        raise EdgarError(EdgarErrorCode.UNKNOWN_TICKER, "ZZZZ is not in SEC's map")
    with pytest.raises(ToolError) as e:
        await boom()
    err = json.loads(str(e.value))["error"]
    assert err["code"] == "UNKNOWN_TICKER" and err["message"] == "ZZZZ is not in SEC's map"
    assert isinstance(err["retryable"], bool)


@pytest.mark.parametrize("exc, code", [
    (PriceError("serie trouee"), "PRICE_ERROR"),
    (XbrlError("conflict: two values"), "XBRL_ERROR"),
])
async def test_non_provider_codes(exc, code):
    @errors.tool_errors
    async def boom():
        raise exc
    with pytest.raises(ToolError) as e:
        await boom()
    err = json.loads(str(e.value))["error"]
    assert err["code"] == code and err["message"] == str(exc) and err["retryable"] is False


@pytest.mark.parametrize("code", ["OUT_OF_SCOPE", "NO_ANNUAL_FINANCIALS", "UNSUPPORTED_FILER"])
def test_xbrl_error_with_a_scope_code_keeps_it(code):
    p = errors.payload_for(XbrlError("x", code=code))["error"]
    assert p["code"] == code and p["message"] == "x" and p["retryable"] is False


def test_xbrl_error_without_code_stays_xbrl_error():
    assert XbrlError("x").code is None
    assert errors.payload_for(XbrlError("x"))["error"]["code"] == "XBRL_ERROR"


async def test_fred_error_envelope():
    code = FredErrorCode.UPSTREAM_ERROR

    @errors.tool_errors
    async def boom():
        raise FredError(code, "fred said no")
    with pytest.raises(ToolError) as e:
        await boom()
    assert json.loads(str(e.value))["error"]["code"] == code.value


async def test_secret_values_redacted_in_envelope(monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", "abcd1234efgh")

    @errors.tool_errors
    async def boom():
        raise FredError(FredErrorCode.UPSTREAM_ERROR, 'GET ...?api_key=abcd1234efgh "quoted"')
    with pytest.raises(ToolError) as e:
        await boom()
    assert "abcd1234efgh" not in str(e.value)
    assert "[redacted]" in json.loads(str(e.value))["error"]["message"]


def test_mask_skips_short_values(monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", "abc")
    monkeypatch.setenv("ALPACA_API_KEY", "longer-key-1")
    assert errors.mask("abc longer-key-1") == "abc [redacted]"


def test_mask_longest_secret_first(monkeypatch):
    monkeypatch.setenv("ALPACA_API_KEY", "abcd1234")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "abcd1234WXYZ")
    assert errors.mask("k=abcd1234WXYZ") == "k=[redacted]"


async def test_direct_tool_error_is_masked(monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", "direct-secret-77")

    @errors.tool_errors
    async def boom():
        raise ToolError('{"error": {"code": "X", "message": "direct-secret-77"}}')
    with pytest.raises(ToolError) as e:
        await boom()
    assert "direct-secret-77" not in str(e.value) and "[redacted]" in str(e.value)


async def test_tool_errors_passes_through_success():
    @errors.tool_errors
    async def fine(x: int) -> dict[str, Any]:
        return {"x": x}
    assert await fine(3) == {"x": 3}


async def test_unexpected_error_is_generic_envelope(caplog, monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", "fredkey-in-log-9")
    s = server.build_server()

    @s.tool()
    @errors.tool_errors
    async def vm_test_boom() -> dict[str, Any]:
        raise RuntimeError("secret detail fredkey-in-log-9")

    async with Client(s) as c:
        r = await c.call_tool("vm_test_boom", {})
    assert r.is_error
    err = err_payload(r)["error"]
    assert err["code"] == "INTERNAL_ERROR" and err["retryable"] is False
    assert "secret detail" not in r.content[0].text
    assert "fredkey-in-log-9" not in caplog.text
    assert "RuntimeError" in caplog.text


async def test_provider_error_through_client():
    s = server.build_server()

    @s.tool()
    @errors.tool_errors
    async def vm_test_unknown(ticker: str) -> dict[str, Any]:
        raise EdgarError(EdgarErrorCode.UNKNOWN_TICKER, f"{ticker} is not in SEC's map")

    async with Client(s) as c:
        r = await c.call_tool("vm_test_unknown", {"ticker": "ZZZZ"})
    assert r.is_error and err_payload(r)["error"]["code"] == "UNKNOWN_TICKER"


# ------------------------------------------------------------------ version du paquet

def test_package_version_fallback(monkeypatch):
    from importlib import metadata
    calls = []

    def fake(name):
        calls.append(name)
        raise metadata.PackageNotFoundError(name)
    monkeypatch.setattr(metadata, "version", fake)
    import tomllib
    from pathlib import Path
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    expected = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"]
    assert value_machine._read_version() == expected  # repli du source = version du paquet
    assert calls == ["value-machine", "margin-of-safety-mcp"]
