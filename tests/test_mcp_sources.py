"""Outils sources du serveur MCP : vm_filings, vm_insiders, vm_holdings_13f, vm_macro.

Hors ligne : chaque service est remplace par un faux qui note ses arguments et rend une
reponse fixe ; on verifie les arguments transmis, les bornes (-> INVALID_PARAMS) et que la
reponse du service arrive telle quelle. vm_macro porte en plus la garde des droits : series
sous licence (ICE BofA, SOFR) refusees ou retirees sans VM_ALLOW_LICENSED_SERIES=1.
"""
from __future__ import annotations

import pytest
from mcp_helpers import call, err_payload

from value_machine.mcp.tools_sources import LICENSED_SERIES, PUBLIC_GROUPS
from value_machine.providers.fred import provider as fred_provider
from value_machine.providers.fred import service as fred
from value_machine.providers.sec_edgar import service


def _recorder(monkeypatch, module, name, response):
    """Remplace ``module.name`` par un faux async qui note ses arguments et rend ``response``."""
    seen: list[tuple[tuple, dict]] = []

    async def fake(*args, **kwargs):
        seen.append((args, kwargs))
        return response
    monkeypatch.setattr(module, name, fake)
    return seen


def _code(r) -> str:
    assert r.is_error
    return err_payload(r)["error"]["code"]


# ------------------------------------------------------------------ vm_filings

_FILINGS = {"ticker": "GOOGL", "cik": 1652044, "filings": [{"form": "10-K", "accession": "a"}],
            "filings_matched": 1, "filings_shown": 1, "truncated": False}


async def test_filings_passes_arguments_and_returns_service_payload(monkeypatch):
    seen = _recorder(monkeypatch, service, "filings", _FILINGS)
    r = await call("vm_filings", {"ticker": "googl", "forms": ["10-K", "8-K"], "months": 24,
                                  "response_format": "detailed", "page": 3})
    assert not r.is_error and r.structured_content == _FILINGS
    assert seen == [(("googl", ["10-K", "8-K"], 24), {"limit": 40, "response_format": "detailed", "page": 3})]


async def test_filings_defaults(monkeypatch):
    seen = _recorder(monkeypatch, service, "filings", _FILINGS)
    await call("vm_filings", {"ticker": "GOOGL"})
    assert seen == [(("GOOGL", None, 12), {"limit": 40, "response_format": "concise", "page": 1})]


@pytest.mark.parametrize("months", [0.5, 61, -1])
async def test_filings_months_out_of_bounds(monkeypatch, months):
    seen = _recorder(monkeypatch, service, "filings", _FILINGS)
    r = await call("vm_filings", {"ticker": "GOOGL", "months": months})
    assert _code(r) == "INVALID_PARAMS" and seen == []


async def test_filings_bad_format(monkeypatch):
    _recorder(monkeypatch, service, "filings", _FILINGS)
    r = await call("vm_filings", {"ticker": "GOOGL", "response_format": "full"})
    assert _code(r) == "INVALID_PARAMS"


# ------------------------------------------------------------------ vm_insiders

_INSIDERS = {"ticker": "GOOGL", "summary": {"open_market_buys": 0}, "transactions": [],
             "filings_matched": 0, "filings_examined": 0, "truncated": False}


async def test_insiders_passes_arguments_and_returns_service_payload(monkeypatch):
    seen = _recorder(monkeypatch, service, "insider_transactions", _INSIDERS)
    r = await call("vm_insiders", {"ticker": "GOOGL", "months": 6, "open_market_only": True,
                                   "response_format": "detailed"})
    assert not r.is_error and r.structured_content == _INSIDERS
    assert seen == [(("GOOGL",), {"months": 6, "open_market_only": True,
                                  "response_format": "detailed", "page": 1, "max_filings": 40})]


async def test_insiders_defaults(monkeypatch):
    seen = _recorder(monkeypatch, service, "insider_transactions", _INSIDERS)
    await call("vm_insiders", {"ticker": "GOOGL"})
    assert seen == [(("GOOGL",), {"months": 12, "open_market_only": False,
                                  "response_format": "concise", "page": 1, "max_filings": 40})]


async def test_insiders_exposes_covered_since_and_no_max_filings(monkeypatch):
    payload = {**_INSIDERS, "truncated": True, "covered_since": "2026-06-15",
               "truncation_note": "45 Form 4 filings matched but only the 40 most recent were read."}
    _recorder(monkeypatch, service, "insider_transactions", payload)
    r = await call("vm_insiders", {"ticker": "GOOGL"})
    assert r.structured_content["covered_since"] == "2026-06-15"
    assert "max_filings" not in r.structured_content["truncation_note"]


@pytest.mark.parametrize("months", [0, 25])
async def test_insiders_months_out_of_bounds(monkeypatch, months):
    seen = _recorder(monkeypatch, service, "insider_transactions", _INSIDERS)
    r = await call("vm_insiders", {"ticker": "GOOGL", "months": months})
    assert _code(r) == "INVALID_PARAMS" and seen == []


# ------------------------------------------------------------------ vm_holdings_13f

_HOLDINGS = {"cik": 1067983, "institution": "BERKSHIRE HATHAWAY INC", "quarters_requested": 2,
             "quarters_returned": 2, "periods": [{"positions": []}, {"positions": []}]}


async def test_holdings_passes_arguments_and_returns_service_payload(monkeypatch):
    seen = _recorder(monkeypatch, service, "institution_holdings", _HOLDINGS)
    r = await call("vm_holdings_13f", {"cik": "1067983", "quarters": 4, "min_value_usd": 1e6,
                                       "response_format": "detailed"})
    assert not r.is_error and r.structured_content == _HOLDINGS
    assert seen == [(("1067983",), {"quarters": 4, "min_value_usd": 1e6,
                                    "response_format": "detailed"})]


async def test_holdings_defaults(monkeypatch):
    seen = _recorder(monkeypatch, service, "institution_holdings", _HOLDINGS)
    await call("vm_holdings_13f", {"cik": "CIK0001067983"})
    assert seen == [(("CIK0001067983",), {"quarters": 2, "min_value_usd": 0,
                                          "response_format": "concise"})]


@pytest.mark.parametrize("args", [{"quarters": 0}, {"quarters": 9}, {"min_value_usd": -1}])
async def test_holdings_bounds(monkeypatch, args):
    seen = _recorder(monkeypatch, service, "institution_holdings", _HOLDINGS)
    r = await call("vm_holdings_13f", {"cik": "1067983", **args})
    assert _code(r) == "INVALID_PARAMS" and seen == []


async def test_holdings_bad_cik_is_invalid_params():
    # Le service valide le CIK avant tout appel reseau (EdgarError INVALID_PARAMS).
    r = await call("vm_holdings_13f", {"cik": "berkshire"})
    assert _code(r) == "INVALID_PARAMS"


# ------------------------------------------------------------------ vm_macro

def _row(sid: str) -> dict:
    return {"series_id": sid, "latest": {"date": "2026-12-04", "value": 4.1}}


def _snapshot(groups: list[str]) -> dict:
    rows = {g: [_row(e["id"]) for e in fred.SERIES_GROUPS[g]] for g in groups}
    return {"source": {"path": "fredgraph-csv"}, "as_of": "2026-12-08", "groups": rows,
            "series_failed": ["SOFR"] if "rates" in groups else [],
            "series_failed_count": 1 if "rates" in groups else 0, "note": "n"}


@pytest.fixture
def snapshot(monkeypatch):
    seen: list[list[str]] = []

    async def fake(groups=None, percentile_years=5.0):
        seen.append(list(groups))
        return _snapshot(list(groups))
    monkeypatch.setattr(fred, "snapshot", fake)
    return seen


@pytest.fixture
def no_licensed(monkeypatch):
    monkeypatch.delenv("VM_ALLOW_LICENSED_SERIES", raising=False)


def test_public_groups_are_real_groups_without_credit():
    assert set(PUBLIC_GROUPS) == {"rates", "inflation", "employment"}
    assert set(PUBLIC_GROUPS) <= set(fred.SERIES_GROUPS)
    assert "SOFR" in LICENSED_SERIES
    assert {e["id"] for e in fred.SERIES_GROUPS["credit"]} <= LICENSED_SERIES


async def test_macro_refuses_credit_by_default(no_licensed, snapshot):
    r = await call("vm_macro", {"groups": ["credit"]})
    assert r.is_error and "licen" in r.content[0].text.lower()
    err = err_payload(r)["error"]
    assert err["code"] == "LICENSED_SERIES_DISABLED" and err["retryable"] is False
    assert snapshot == []


async def test_macro_unknown_group_stays_invalid_params(no_licensed, snapshot):
    r = await call("vm_macro", {"groups": ["nope"]})
    assert _code(r) == "INVALID_PARAMS" and snapshot == []


@pytest.mark.parametrize("flag", ["0", "true", "yes", ""])
async def test_macro_opt_in_is_exactly_one(monkeypatch, snapshot, flag):
    monkeypatch.setenv("VM_ALLOW_LICENSED_SERIES", flag)
    r = await call("vm_macro", {"groups": ["Credit"]})
    assert _code(r) == "LICENSED_SERIES_DISABLED" and snapshot == []


async def test_macro_default_is_public_groups(no_licensed, snapshot):
    r = await call("vm_macro", {})
    assert not r.is_error and snapshot == [list(PUBLIC_GROUPS)]
    assert set(r.structured_content["groups"]) == set(PUBLIC_GROUPS)


async def test_macro_drops_sofr(no_licensed, snapshot):
    r = await call("vm_macro", {"groups": ["rates"]})
    assert not r.is_error
    s = r.structured_content
    ids = [row["series_id"] for row in s["groups"]["rates"]]
    assert "DGS10" in ids and "SOFR" not in ids
    assert "SOFR" not in s["series_failed"] and s["series_failed_count"] == 0
    assert "SOFR" not in str(s)


@pytest.mark.parametrize("degraded, kept", [(["SOFR"], None), (["SOFR", "DGS10"], ["DGS10"])])
async def test_macro_drops_sofr_from_metadata_degraded(monkeypatch, no_licensed, degraded, kept):
    async def fake(groups=None, percentile_years=5.0):
        return {**_snapshot(list(groups)), "metadata_degraded": degraded,
                "metadata_degraded_note": "units null"}
    monkeypatch.setattr(fred, "snapshot", fake)
    s = (await call("vm_macro", {"groups": ["rates"]})).structured_content
    if kept is None:
        assert "metadata_degraded" not in s and "metadata_degraded_note" not in s
    else:
        assert s["metadata_degraded"] == kept and s["metadata_degraded_note"] == "units null"
    assert "SOFR" not in str(s)


async def test_macro_licensed_opt_in(monkeypatch, snapshot):
    monkeypatch.setenv("VM_ALLOW_LICENSED_SERIES", "1")
    r = await call("vm_macro", {"groups": ["rates", "credit"]})
    assert not r.is_error and snapshot == [["rates", "credit"]]
    s = r.structured_content
    assert "SOFR" in [row["series_id"] for row in s["groups"]["rates"]]
    assert [row["series_id"] for row in s["groups"]["credit"]] == [
        e["id"] for e in fred.SERIES_GROUPS["credit"]]


async def test_macro_unknown_group(no_licensed, snapshot):
    r = await call("vm_macro", {"groups": ["housing"]})
    assert _code(r) == "INVALID_PARAMS" and snapshot == []


def test_fred_never_sends_sec_user_agent(monkeypatch):
    monkeypatch.setenv("SEC_USER_AGENT", "Some Body someone@example.org")
    monkeypatch.delenv("FRED_USER_AGENT", raising=False)
    ua = fred_provider._user_agent()
    assert "someone@example.org" not in ua and "Some Body" not in ua


# ------------------------------------------------------------------ reponse trop grande

_HUGE = {"rows": ["x" * 1000] * 200}


@pytest.mark.parametrize("tool, name, args, lever", [
    ("vm_filings", "filings", {"ticker": "GOOGL"}, "months"),
    ("vm_insiders", "insider_transactions", {"ticker": "GOOGL"}, "months"),
    ("vm_holdings_13f", "institution_holdings", {"cik": "1067983"}, "min_value_usd"),
])
async def test_oversized_names_the_right_lever(monkeypatch, tool, name, args, lever):
    _recorder(monkeypatch, service, name, _HUGE)
    r = await call(tool, args)
    err = err_payload(r)["error"]
    assert err["code"] == "INVALID_PARAMS" and err["retryable"] is False
    assert lever in err["message"] and "years" not in err["message"]


async def test_macro_oversized_names_groups(monkeypatch, no_licensed):
    async def fake(groups=None, percentile_years=5.0):
        return {**_snapshot(list(groups)), **_HUGE}
    monkeypatch.setattr(fred, "snapshot", fake)
    err = err_payload(await call("vm_macro", {}))["error"]
    assert err["code"] == "INVALID_PARAMS" and "groups" in err["message"]


# ------------------------------------------------------------------ enregistrement

async def test_source_tools_are_listed():
    from mcp import Client

    from value_machine.mcp.server import build_server
    async with Client(build_server()) as c:
        names = {t.name for t in (await c.list_tools()).tools}
    assert {"vm_filings", "vm_insiders", "vm_holdings_13f", "vm_macro"} <= names


@pytest.mark.parametrize("tool, name", [("vm_filings", "filings"), ("vm_insiders", "insider_transactions")])
async def test_page_below_one_is_refused_before_any_read(monkeypatch, tool, name):
    seen = _recorder(monkeypatch, service, name, {})
    for page in (0, -1):
        assert _code(await call(tool, {"ticker": "GOOGL", "page": page})) == "INVALID_PARAMS"
    assert seen == []


async def test_insiders_page_is_passed(monkeypatch):
    seen = _recorder(monkeypatch, service, "insider_transactions", _INSIDERS)
    await call("vm_insiders", {"ticker": "GOOGL", "page": 2})
    assert seen[0][1]["page"] == 2
