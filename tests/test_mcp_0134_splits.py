"""REGISTER S48.1 (K3) : une division d'action entre deux 13F n'est ni un achat ni une vente.

Chiffres reels : CIK 1128251, CUSIP 861896108 (StoneX), rapports 2026-06-30 et 2026-09-30 relus a la SEC ; clotures
Alpaca (sip) brutes et ajustees des divisions aux memes dates (118.50 / 79.00 puis 64.64 / 64.64).
"""
from __future__ import annotations

from datetime import date

import pytest

from value_machine.providers import openfigi
from value_machine.providers.prices import alpaca
from value_machine.providers.prices.pit import PriceError
from value_machine.providers.sec_edgar import service
from value_machine.providers.sec_edgar import thirteen_f_splits as sp

CUSIP = "861896108"
PRIOR_DAY, CURRENT_DAY = date(2026, 6, 30), date(2026, 9, 30)
CLOSES = {("raw", PRIOR_DAY): 118.5, ("split", PRIOR_DAY): 79.0, ("raw", CURRENT_DAY): 64.64, ("split", CURRENT_DAY): 64.64}
EVENT = {"cusip": CUSIP, "symbol": "SNEX", "ex_date": "2026-07-20", "new_rate": 1.5, "old_rate": 1}


def row(shares=11605, value=1375193, rows_combined=1, **more):
    return {"issuer": "STONEX GROUP INC", "cusip": CUSIP, "class": "COM", "shares": shares, "value_usd": value,
            "rows_combined": rows_combined, **more}


BEFORE, AFTER = row(), row(17407, 1125188)


def period(day, *positions):
    return {"report_date": day.isoformat(), "positions": list(positions)}


def delta(before=BEFORE, after=AFTER, **kw):
    return service._holdings_delta(period(CURRENT_DAY, after), period(PRIOR_DAY, before), **kw)


@pytest.fixture
def market(monkeypatch):
    """Alpaca et OpenFIGI simules avec les reponses reelles ; ``events`` et ``closes`` modifiables."""
    state = {"events": [EVENT], "closes": dict(CLOSES), "asked": [], "figi": {CUSIP: "SNEX"}}

    async def split_events(start, end):
        state["window"] = (start, end)
        if isinstance(state["events"], Exception):
            raise state["events"]
        return state["events"]

    async def closes_on(symbols, day, adjustment, lookback_days):
        state["asked"].append((tuple(symbols), day, adjustment, lookback_days))
        return {s: state["closes"][(adjustment, day)] for s in symbols if (adjustment, day) in state["closes"]}

    async def tickers(cusips):
        return {c: state["figi"][c] for c in cusips if c in state["figi"]}, None

    monkeypatch.setattr(alpaca, "split_events", split_events)
    monkeypatch.setattr(alpaca, "closes_on", closes_on)
    monkeypatch.setattr(openfigi, "tickers", tickers)
    return state


async def factors(before=BEFORE, after=AFTER):
    return await sp.read_factors({CUSIP: before}, {CUSIP: after}, PRIOR_DAY, CURRENT_DAY)


# ------------------------------------------------------------------ comparaison (pure)

def test_three_for_two_is_not_a_purchase():
    d = delta(factors={CUSIP: 1.5})
    assert d["increased"] == [] and d["reduced"] == []       # 11605 x 1.5 = 17407.5, depose 17407 : fraction payee
    (s,) = d["splits"]
    assert s["flags"] == ["split"] and s["split_factor"] == 1.5
    assert (s["shares_before_reported"], s["shares_before"], s["shares_after"]) == (11605, 17407.5, 17407)
    assert d["counts"] == {"new": 0, "exited": 0, "increased": 0, "reduced": 0, "splits": 1, "split_suspected": 0}


def test_a_trade_on_top_of_a_split_is_counted_on_the_multiplied_shares():
    d = delta(after=row(17405, 1125188), factors={CUSIP: 1.5})
    (r,) = d["reduced"]
    assert (r["shares_before"], r["shares_after"], r["shares_before_reported"]) == (17407.5, 17405, 11605)
    assert r["flags"] == ["split"] and r["split_factor"] == 1.5 and d["increased"] == []


def test_one_share_of_rounding_per_filed_row_is_tolerated():
    assert delta(after=row(17406, 1125188), factors={CUSIP: 1.5})["reduced"]                  # 1.5 action, 1 ligne
    assert delta(after=row(17406, 1125188, rows_combined=2), factors={CUSIP: 1.5})["reduced"] == []


def test_same_share_count_across_a_split_is_a_sale():
    d = delta(after=row(11605, 750117), factors={CUSIP: 1.5})
    assert [r["shares_before"] for r in d["reduced"]] == [17407.5]


def test_factor_one_leaves_the_row_as_before():
    d = delta(factors={CUSIP: 1.0})
    (r,) = d["increased"]
    assert (r["shares_before"], r["shares_after"]) == (11605, 17407) and "flags" not in r and d["splits"] == []


@pytest.mark.parametrize("before, after", [(BEFORE, AFTER), (row(17407, 1125188), row(11605, 1375193))])
def test_unread_factor_and_three_for_two_shape_is_suspected_not_a_trade(before, after):
    d = delta(before, after)
    assert d["increased"] == [] and d["reduced"] == []
    (s,) = d["split_suspected"]
    assert s["flags"] == ["split_suspected"] and s["shares_before"] == before["shares"]
    assert d["counts"]["split_suspected"] == 1


@pytest.mark.parametrize("after", [
    row(17407, 2062730),            # valeur x1.5 : les actions ont ete achetees
    row(17407, None),               # valeur illisible : rien ne prouve la stabilite
    row(18000, 1125188),            # x1.55 : hors des 3 %
    row(23210, 1375193),            # x2 : K3 ne suspecte que 1.5 et 2/3
])
def test_other_shapes_stay_trades_when_the_factor_is_unread(after):
    d = delta(after=after)
    assert len(d["increased"]) == 1 and d["split_suspected"] == []


# ------------------------------------------------------------------ lecture du facteur

async def test_factor_is_read_from_raw_over_adjusted_closes(market):
    found, unchecked, reason = await factors()
    assert found == {CUSIP: 1.5} and unchecked == set() and reason is None
    assert market["window"] == (date(2026, 6, 23), date(2026, 10, 7))
    assert sorted((d, a) for _, d, a, _ in market["asked"]) == sorted(CLOSES_KEYS)
    assert {lookback for *_, lookback in market["asked"]} == {10}


CLOSES_KEYS = [(PRIOR_DAY, "raw"), (PRIOR_DAY, "split"), (CURRENT_DAY, "raw"), (CURRENT_DAY, "split")]


@pytest.mark.parametrize("raw_over_adjusted, expected", [
    (1.5004, 1.5), (0.6666, 2 / 3), (1.0049, 1.0), (0.9951, 1.0), (1.0501, 21 / 20), (0.05001, 0.05),
])
def test_factor_snapping(raw_over_adjusted, expected):
    assert sp.snap_factor(raw_over_adjusted) == pytest.approx(expected, rel=1e-12)


async def test_no_listed_event_and_no_suspicious_shape_reads_no_price(market):
    market["events"] = []
    found, unchecked, reason = await factors(after=row(12000, 775680))
    assert found == {} and unchecked == set() and reason is None and market["asked"] == []


async def test_suspicious_line_without_event_is_priced_through_openfigi(market):
    market["events"] = []
    market["closes"][("split", PRIOR_DAY)] = 118.5             # aucune division : facteur 1, c'est un achat
    found, _, _ = await factors()
    assert found == {CUSIP: 1.0}


async def test_events_are_matched_on_old_and_new_cusip(market):
    market["events"] = [{"old_cusip": CUSIP, "new_cusip": "000000000", "symbol": "SNEX", "new_rate": 1.5, "old_rate": 1}]
    found, _, _ = await factors(after=row(12000, 775680))      # pas suspecte : seul l'evenement la designe
    assert found == {CUSIP: 1.5}


async def test_listing_unreadable_flags_the_suspects(market):
    market["events"] = alpaca.PriceAuthError("not set")
    market["closes"] = {}
    found, _, reason = await factors()
    assert found == {} and reason == "alpaca_not_configured_or_refused"


async def test_provider_failure_never_raises(market):
    market["events"] = PriceError("boom")
    market["closes"] = {}
    assert (await factors())[2] == "alpaca_unavailable"


async def test_listed_line_without_close_is_marked_unchecked(market):
    del market["closes"][("split", PRIOR_DAY)]
    found, unchecked, _ = await factors(after=row(12000, 775680))
    assert found == {} and unchecked == {CUSIP}
    d = delta(after=row(12000, 775680), factors=found, unchecked=unchecked)
    assert d["increased"][0]["flags"] == ["split_unchecked"]


# ------------------------------------------------------------------ outil complet

def _institution(monkeypatch, tables):
    async def submissions(cik):
        return {"name": "DUPONT", "filings": [
            {"form": "13F-HR", "report_date": d.isoformat(), "filing_date": "2026-10-23", "accession": d.isoformat()}
            for d in tables]}

    async def quarter(cik, documents, out):
        out.append({"accession": documents[0]["accession"], "value_units": "dollars", "amendment_type": None})
        return [dict(r) for r in tables[date.fromisoformat(documents[0]["report_date"])]]

    monkeypatch.setattr(service, "_submissions", submissions)
    monkeypatch.setattr(service, "_select", lambda filings, forms: filings)
    monkeypatch.setattr(service, "_quarter_positions", quarter)


@pytest.mark.parametrize("fmt", ["concise", "detailed"])
async def test_holdings_tool_reports_the_split(market, monkeypatch, fmt):
    _institution(monkeypatch, {CURRENT_DAY: [AFTER], PRIOR_DAY: [BEFORE]})
    out = await service.institution_holdings("1128251", response_format=fmt)
    assert out["changes"]["increased"] == [] and out["changes"]["splits"][0]["split_factor"] == 1.5
    (position,) = out["periods"][0]["positions"]
    assert position["flags"] == ["split"] and position["split_factor"] == 1.5
    assert "flags" not in out["periods"][1]["positions"][0]
    assert "warnings" not in out


async def test_holdings_tool_warns_when_splits_cannot_be_checked(market, monkeypatch):
    market["events"] = alpaca.PriceAuthError("not set")
    market["closes"] = {}
    _institution(monkeypatch, {CURRENT_DAY: [AFTER], PRIOR_DAY: [BEFORE]})
    out = await service.institution_holdings("1128251")
    assert out["warnings"] == ["thirteen_f_split_check_unavailable"]
    assert out["periods"][0]["positions"][0]["flags"] == ["split_suspected"]


async def test_min_value_filters_the_split_lists_too(market, monkeypatch):
    _institution(monkeypatch, {CURRENT_DAY: [AFTER], PRIOR_DAY: [BEFORE]})
    out = await service.institution_holdings("1128251", min_value_usd=2_000_000)
    assert out["changes"]["splits"] == [] and out["changes"]["counts"]["splits"] == 1


# ------------------------------------------------------------------ fournisseur

async def test_split_events_are_flattened_across_kinds_and_pages(monkeypatch):
    seen = []

    async def paged(client, path, params, key):
        seen.append((path, params, key))
        return {"forward_splits": [EVENT], "reverse_splits": [{"symbol": "X"}]}

    monkeypatch.setattr(alpaca, "_paged", paged)
    monkeypatch.setattr(alpaca, "credentials", lambda: {})
    out = await alpaca.split_events(date(2026, 6, 23), date(2026, 10, 7))
    assert out == [EVENT, {"symbol": "X"}]
    path, params, key = seen[0]
    assert path == "/v1/corporate-actions" and key == "corporate_actions"
    assert params["types"] == "forward_split,reverse_split,stock_dividend"
    assert (params["start"], params["end"]) == ("2026-06-23", "2026-10-07")


async def test_closes_on_takes_the_last_session_and_retries_one_by_one(monkeypatch):
    calls = []

    async def paged(client, path, params, key):
        calls.append(params)
        if "," in params["symbols"]:
            raise PriceError("HTTP 400")
        if params["symbols"] == "BAD":
            raise PriceError("HTTP 400")
        return {"SNEX": [{"t": "2026-06-29T04:00:00Z", "c": 1.0}, {"t": "2026-06-30T04:00:00Z", "c": 79.0}]}

    monkeypatch.setattr(alpaca, "_paged", paged)
    monkeypatch.setattr(alpaca, "credentials", lambda: {})
    assert await alpaca.closes_on(["SNEX", "BAD"], PRIOR_DAY, "split", 10) == {"SNEX": 79.0}
    assert calls[0]["adjustment"] == "split" and calls[0]["feed"] == "sip"
    assert (calls[0]["start"], calls[0]["end"]) == ("2026-06-20", "2026-06-30")


async def test_multi_symbol_bars_are_read_as_a_dictionary_across_pages(monkeypatch):
    pages = [{"bars": {"SNEX": [{"t": "2026-06-29T04:00:00Z", "c": 80.0}]}, "next_page_token": "x"},
             {"bars": {"SNEX": [{"t": "2026-06-30T04:00:00Z", "c": 79.0}]}, "next_page_token": None}]

    class Reply:
        status_code, text = 200, ""

        def json(self):
            return pages.pop(0)

    async def get(client, path, q):
        return Reply()

    monkeypatch.setattr(alpaca, "_get", get)
    monkeypatch.setattr(alpaca, "credentials", lambda: {})
    assert await alpaca.closes_on(["SNEX"], PRIOR_DAY, "split", 10) == {"SNEX": 79.0}


async def test_a_later_split_adjusts_both_dates_and_cancels(market):
    # Une division par 2 posterieure aux deux rapports : Alpaca divise par 2 les DEUX clotures ajustees reelles.
    market["closes"][("split", PRIOR_DAY)] = 79.0 / 2
    market["closes"][("split", CURRENT_DAY)] = 64.64 / 2
    assert (await factors())[0] == {CUSIP: 1.5}
