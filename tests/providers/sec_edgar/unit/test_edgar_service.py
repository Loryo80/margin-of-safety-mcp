"""Service-layer tests: the decisions BETWEEN the network and the parser — which
documents get fetched, how many, what the answer admits to omitting, and the two
unit/path traps that would otherwise be invisible.
"""
from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from value_machine.providers.sec_edgar import service
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode


@pytest.fixture(autouse=True)
def frozen_today(monkeypatch):
    """Pin 'today' so the fixtures' dates stay inside every window.

    Without this these tests rot silently: the recorded filings are dated 2026-07,
    so a `months=3` window stops matching them once real time moves on, and the suite
    would start asserting on empty results while still passing the shape checks.
    """
    monkeypatch.setattr(service, "_today", lambda: date(2026, 7, 25))


@pytest.fixture
def routes(fixture):
    return {
        "company_tickers.json": fixture("company_tickers.json"),
        "submissions/CIK0001045810.json": fixture("submissions_nvda.json"),
        "wf-form4_176.xml": fixture("form4.xml"),
        "wf-form4_177.xml": fixture("form4.xml"),
        "companyconcept": fixture("companyconcept_revenues.json"),
    }


# ---------------------------------------------------------------- resolution

async def test_unknown_ticker_says_what_it_does_and_does_not_mean(patched_fetch, routes):
    patched_fetch(routes)
    with pytest.raises(EdgarError) as exc:
        await service.resolve_ticker("ZZZZ")
    assert exc.value.code is ErrorCode.UNKNOWN_TICKER
    # The message must not let a reader conclude "this company filed nothing".
    assert "does NOT mean" in exc.value.message


async def test_share_class_punctuation_is_suggested(patched_fetch, routes):
    """SEC writes BRK-B; a caller reading a quote feed has BRK.B. Without the hint
    this is an unexplained miss on a company that obviously files."""
    patched_fetch(routes)
    with pytest.raises(EdgarError) as exc:
        await service.resolve_ticker("BRK.B")
    assert "BRK-B" in (exc.value.fields.get("suggestions") or [])


@pytest.mark.parametrize(
    "raw,expected",
    [(320193, "0000320193"), ("320193", "0000320193"), ("CIK0000320193", "0000320193")],
)
def test_cik_normalization_accepts_the_forms_that_appear_in_filings(raw, expected):
    assert service._normalize_cik(raw) == expected


def test_cik_normalization_rejects_a_non_cik():
    with pytest.raises(EdgarError):
        service._normalize_cik("NVDA")


# ---------------------------------------------------------------- Archives paths

def test_xsl_prefix_is_stripped_to_reach_the_raw_xml():
    """`primaryDocument` for a Form 4 points at the XSL-RENDERED HTML. Fetching that
    path and handing it to an XML parser is the single most likely way this server
    silently returns nothing for every insider query."""
    assert service._raw_ownership_path("xslF345X03/wf-form4_176.xml") == "wf-form4_176.xml"
    assert service._raw_ownership_path("wf-form4_176.xml") == "wf-form4_176.xml"
    assert service._raw_ownership_path(None) is None


def test_archive_paths_use_the_unpadded_cik():
    """data.sec.gov wants CIK0000320193; www.sec.gov/Archives wants 320193. Padding
    the Archives path 404s — and a 404 is a legitimate answer elsewhere here, so it
    would surface as 'no such filing' rather than as the path bug it is."""
    assert service._archive_dir(1045810, "0001045810-26-000210") == (
        "Archives/edgar/data/1045810/000104581026000210"
    )
    assert service._archive_dir("0001045810", "0001045810-26-000210").startswith(
        "Archives/edgar/data/1045810/"
    )


# ---------------------------------------------------------------- insider sweep

async def test_insider_summary_counts_only_open_market_rows(patched_fetch, routes):
    """The fixture has one P (1000 sh @ 206.43), one F (tax withholding) and one M
    (option exercise), per Form 4 — across two filings, so doubled.

    A summary that counted all acquisitions would report 12,000 shares "bought" when
    2,000 were actually purchased. That number is plausible, wrong, and is exactly
    what a summarized insider feed reports.
    """
    patched_fetch(routes)
    result = await service.insider_transactions("NVDA", months=3)
    summary = result["summary"]
    assert summary["open_market_buys"] == 2
    assert summary["open_market_sells"] == 0
    assert summary["buy_shares"] == 2000
    assert summary["buy_value_usd"] == pytest.approx(412860.0)
    assert summary["net_value_usd"] == pytest.approx(412860.0)
    # The excluded rows are COUNTED, not hidden — 2 F + 2 M.
    assert summary["non_open_market_rows"] == 4
    assert summary["distinct_buyers"] == 1


async def test_insider_sweep_fetches_the_raw_xml_path(patched_fetch, routes):
    """Asserts on the REQUEST, not just the answer: the service must ask for the
    de-XSL'd path. Nothing about the returned shape would reveal this being wrong."""
    calls = patched_fetch(routes)
    await service.insider_transactions("NVDA", months=3)
    ownership_calls = [p for _, p in calls if "form4" in p]
    assert ownership_calls
    assert all("xslF345X03" not in p for p in ownership_calls)


async def test_truncation_is_reported_never_silent(patched_fetch, routes):
    """A capped sweep that looks complete is this repo's #1 failure class. `truncated`
    plus a note naming what was NOT read is the contract."""
    patched_fetch(routes)
    result = await service.insider_transactions("NVDA", months=3, max_filings=1)
    assert result["filings_matched"] == 2
    assert result["filings_examined"] == 1
    assert result["truncated"] is True
    assert "not examined" in result["truncation_note"]


async def test_an_untruncated_sweep_says_so(patched_fetch, routes):
    """The negative control: a check that fires either way proves nothing."""
    patched_fetch(routes)
    result = await service.insider_transactions("NVDA", months=3)
    assert result["truncated"] is False
    assert "truncation_note" not in result


def _many_form4_routes(fixture, n, files=()):
    """A submissions index with `n` Form 4s filed one per day, newest 2026-07-24; ``files``
    non vide = SEC pagine l'historique (older_filings_available)."""
    days = [date(2026, 7, 24) - timedelta(days=i) for i in range(n)]
    index = {
        "cik": 1045810, "name": "NVIDIA CORP", "tickers": ["NVDA"],
        "filings": {"recent": {
            "accessionNumber": [f"0001045810-26-{900 + i:06d}" for i in range(n)],
            "filingDate": [d.isoformat() for d in days],
            "reportDate": [d.isoformat() for d in days],
            "form": ["4"] * n,
            "primaryDocument": [f"xslF345X03/synth-f4_{i}.xml" for i in range(n)],
            "primaryDocDescription": ["FORM 4"] * n,
            "items": [""] * n,
            "size": [8000] * n,
        }, "files": list(files)},
    }
    return days, {
        "company_tickers.json": fixture("company_tickers.json"),
        "submissions/CIK0001045810.json": json.dumps(index),
        "synth-f4_": fixture("form4.xml"),
    }


async def test_truncation_note_uses_real_counts_and_no_phantom_parameter(patched_fetch, fixture):
    """Finding #8: the note advised `max_filings`, which vm_insiders does not expose;
    `covered_since` says how far back the slice actually reaches."""
    days, routes_ = _many_form4_routes(fixture, 45)
    patched_fetch(routes_)
    result = await service.insider_transactions("NVDA", months=3)
    assert result["filings_matched"] == 45 and result["filings_examined"] == 40
    assert result["truncated"] is True
    assert result["covered_since"] == days[39].isoformat()
    assert result["summary"]["coverage"] == {
        "covered_since": result["covered_since"], "filings_matched": result["filings_matched"],
        "filings_examined": result["filings_examined"], "complete": False}
    assert "max_filings" not in result["truncation_note"]
    assert result["truncation_note"] == (
        "45 Form 4 filings matched but only the 40 most recent were read; older "
        "transactions in this window were not examined. Narrow months for a complete picture."
    )


async def test_covered_since_when_sec_recent_slice_cuts_the_window(patched_fetch, fixture):
    """Revue : la page recente de SEC s'arrete au 2026-07-15, a l'interieur de la fenetre de
    3 mois ; covered_since le dit meme sans troncature par max_filings."""
    days, routes_ = _many_form4_routes(fixture, 10, files=[{"name": "CIK0001045810-submissions-001.json"}])
    patched_fetch(routes_)
    result = await service.insider_transactions("NVDA", months=3)
    assert result["truncated"] is False and result["older_filings_available"] is True
    assert result["covered_since"] == days[-1].isoformat() == "2026-07-15"


async def test_covered_since_null_when_sec_slice_reaches_past_the_window(patched_fetch, fixture):
    _, routes_ = _many_form4_routes(fixture, 10, files=[{"name": "CIK0001045810-submissions-001.json"}])
    patched_fetch(routes_)
    result = await service.insider_transactions("NVDA", months=0.1)    # depuis le 2026-07-22
    assert result["older_filings_available"] is True and result["truncated"] is False
    assert result["covered_since"] is None


async def test_covered_since_is_null_when_not_truncated(patched_fetch, routes):
    # revue : la page recente NVDA (fixture) remonte au 2026-05-28 et SEC a des pages
    # anciennes ; une fenetre de 1 mois (depuis le 2026-06-24) est donc lue en entier.
    patched_fetch(routes)
    result = await service.insider_transactions("NVDA", months=1)
    assert "covered_since" in result and result["covered_since"] is None


async def test_nvda_three_months_is_cut_by_the_sec_recent_slice(patched_fetch, routes):
    patched_fetch(routes)
    result = await service.insider_transactions("NVDA", months=3)
    assert result["truncated"] is False and result["covered_since"] == "2026-05-28"


async def test_one_unreadable_filing_is_counted_not_swallowed(patched_fetch, fixture):
    """A skipped filing is a transaction the reader believes did not happen."""
    patched_fetch({
        "company_tickers.json": fixture("company_tickers.json"),
        "submissions/CIK0001045810.json": fixture("submissions_nvda.json"),
        "wf-form4_176.xml": fixture("form4.xml"),
        "wf-form4_177.xml": "<html>gone</html>",
    })
    result = await service.insider_transactions("NVDA", months=3)
    assert len(result["unreadable_filings"]) == 1
    assert result["unreadable_filings"][0]["accession"] == "0001045810-26-000209"
    # And the readable half still came back.
    assert result["summary"]["open_market_buys"] == 1


async def test_open_market_only_filters_rows_but_not_the_summary(patched_fetch, routes):
    """The flag is a DISPLAY control; the summary must be invariant to it.

    Otherwise `non_open_market_rows` reads 0 exactly when those rows were suppressed
    rather than when they were absent — two calls over identical filings disagreeing
    about how much of the activity was compensation plumbing.
    """
    patched_fetch(routes)
    filtered = await service.insider_transactions(
        "NVDA", months=3, open_market_only=True, response_format="detailed"
    )
    unfiltered = await service.insider_transactions(
        "NVDA", months=3, open_market_only=False, response_format="detailed"
    )
    assert all(t["is_open_market"] for t in filtered["transactions"])
    assert len(filtered["transactions"]) == 2
    assert len(unfiltered["transactions"]) == 6
    # Same filings read => same summary, whichever rows were displayed.
    assert filtered["summary"] == unfiltered["summary"]
    assert filtered["summary"]["non_open_market_rows"] == 4


# ---------------------------------------------------------------- filings index

async def test_filings_returns_item_codes_and_a_document_url(patched_fetch, routes):
    patched_fetch(routes)
    result = await service.filings("NVDA", forms=["8-K"], months=6)
    assert result["filings_matched"] == 1
    row = result["filings"][0]
    assert row["items"] == "2.02,9.01"
    assert row["url"].startswith("https://www.sec.gov/Archives/edgar/data/1045810/")


async def test_an_unrecognized_form_is_flagged_not_silently_empty(patched_fetch, routes):
    """'10K' matches nothing and would read as 'this company never filed a 10-K' —
    the most confident wrong answer this tool can give."""
    patched_fetch(routes)
    result = await service.filings("NVDA", forms=["10K"], months=6)
    assert result["unrecognized_forms"] == ["10K"]
    assert "zero_result_hint" in result


async def test_older_filings_availability_is_surfaced(patched_fetch, routes):
    """An absence is not evidence when SEC paginated the history away."""
    patched_fetch(routes)
    result = await service.filings("NVDA", months=6)
    assert result["older_filings_available"] is True


# ---------------------------------------------------------------- 13F units trap

@pytest.mark.parametrize(
    "filed,raw,expected",
    [
        # Before the 2023 amendments the column is THOUSANDS.
        (date(2022, 11, 14), 1500000, 1_500_000_000),
        # On and after the cutover it is whole dollars.
        (date(2023, 1, 3), 1500000, 1_500_000),
        (date(2026, 5, 15), 1500000, 1_500_000),
    ],
)
def test_thirteen_f_value_units_switch_at_the_2023_cutover(filed, raw, expected):
    """Off by 1000x, entirely plausible, and nothing raises. The single most dangerous
    number in this package."""
    assert service._thirteen_f_value_usd(raw, filed) == expected


def test_thirteen_f_value_is_none_when_the_filing_date_is_unknown():
    """A missing number is recoverable; a number wrong by 1000x is not, and nothing
    about the wrong one looks wrong. So it refuses to guess."""
    assert service._thirteen_f_value_usd(1500000, None) is None


# ---------------------------------------------------------------- 13F delta

def _period(report_date, positions):
    return {"report_date": report_date, "filing_date": report_date, "positions": positions}


def test_holdings_delta_compares_on_cusip_not_issuer_name():
    """The same security is spelled differently across filings. Comparing on the name
    manufactures an 'exit' AND a 'new position' for every cosmetic re-spelling."""
    current = _period("2026-06-30", [
        {"issuer": "Alphabet Inc.", "cusip": "02079K305", "shares": 100, "value_usd": 20},
    ])
    prior = _period("2026-03-31", [
        {"issuer": "ALPHABET INC", "cusip": "02079K305", "shares": 80, "value_usd": 16},
    ])
    delta = service._holdings_delta(current, prior)
    assert delta["counts"] == {"new": 0, "exited": 0, "increased": 1, "reduced": 0, "splits": 0, "split_suspected": 0}
    assert delta["increased"][0]["shares_before"] == 80
    assert delta["increased"][0]["shares_after"] == 100


def test_holdings_delta_splits_new_exited_increased_reduced():
    current = _period("2026-06-30", [
        {"issuer": "NEW", "cusip": "AAA", "shares": 10, "value_usd": 100},
        {"issuer": "UP", "cusip": "BBB", "shares": 50, "value_usd": 500},
        {"issuer": "DOWN", "cusip": "CCC", "shares": 5, "value_usd": 50},
    ])
    prior = _period("2026-03-31", [
        {"issuer": "UP", "cusip": "BBB", "shares": 20, "value_usd": 200},
        {"issuer": "DOWN", "cusip": "CCC", "shares": 40, "value_usd": 400},
        {"issuer": "GONE", "cusip": "DDD", "shares": 7, "value_usd": 70},
    ])
    delta = service._holdings_delta(current, prior)
    assert delta["counts"] == {"new": 1, "exited": 1, "increased": 1, "reduced": 1, "splits": 0, "split_suspected": 0}
    assert delta["new_positions"][0]["cusip"] == "AAA"
    assert delta["exited_positions"][0]["cusip"] == "DDD"


def test_holdings_delta_carries_the_scope_caveat():
    """A 13F 'exit' can be a position that left 13F scope rather than one that sold."""
    delta = service._holdings_delta(_period("a", []), _period("b", []))
    assert "shorts" in delta["caveat"] or "no shorts" in delta["caveat"]


# ---------------------------------------------------------------- XBRL facts

async def test_company_facts_reports_an_untagged_concept_as_absent_not_zero(
    patched_fetch, fixture
):
    """A bank has no R&D line. Returning 0 for it would be a fact about the parser."""
    patched_fetch({
        "company_tickers.json": fixture("company_tickers.json"),
        "companyconcept/CIK0001045810/us-gaap/Revenues.json": fixture(
            "companyconcept_revenues.json"
        ),
    })
    result = await service.company_facts(
        "NVDA", concepts=["Revenues", "ResearchAndDevelopmentExpense"]
    )
    assert "Revenues" in result["concepts"]
    assert [u["concept"] for u in result["unavailable_concepts"]] == [
        "ResearchAndDevelopmentExpense"
    ]
    assert "ResearchAndDevelopmentExpense" not in result["concepts"]


async def test_company_facts_raises_when_nothing_at_all_is_tagged(patched_fetch, fixture):
    patched_fetch({"company_tickers.json": fixture("company_tickers.json")})
    with pytest.raises(EdgarError) as exc:
        await service.company_facts("NVDA", concepts=["NotATag"])
    assert exc.value.code is ErrorCode.NO_RESULTS


# ---------------------------------------------------------------- selftest

async def test_selftest_asserts_a_known_answer_not_merely_a_successful_parse(
    patched_fetch, fixture
):
    """A probe that only checks 'it parsed' passes while the shape changes underneath.
    CLAUDE.md rule 1: a probe of the wrong path always reads healthy."""
    patched_fetch({"company_tickers.json": fixture("company_tickers.json")})
    result = await service.selftest()
    assert result["status"] == "ok"
    assert result["issuers_in_map"] == 5

    # Same fetch, same parse, wrong answer -> must fail.
    wrong = json.dumps({"0": {"cik_str": 999, "ticker": "AAPL", "title": "Not Apple"}})
    patched_fetch({"company_tickers.json": wrong})
    with pytest.raises(EdgarError) as exc:
        await service.selftest()
    assert exc.value.code is ErrorCode.PARSE_FAILED


async def test_company_facts_lets_a_direct_caller_read_more_than_the_tool_cap(
    patched_fetch, fixture, monkeypatch
):
    """An MCP tool may cap an agent at 40 observations; a direct in-process caller
    may read up to MAX_FACT_PERIODS (about 13 per fiscal year)."""
    from value_machine.providers.sec_edgar import parsers
    patched_fetch({
        "company_tickers.json": fixture("company_tickers.json"),
        "companyconcept/CIK0001045810/us-gaap/Revenues.json": fixture(
            "companyconcept_revenues.json"),
    })
    obs = [{"period_start": None, "period_end": f"20{10 + i // 12:02d}-{i % 12 + 1:02d}-28",
            "value": i, "filed": "2026-01-01", "unit": "USD"} for i in range(150)]
    monkeypatch.setattr(parsers, "parse_company_concept",
                        lambda payload: {"label": "x", "units": "USD", "observations": obs})
    got = await service.company_facts("NVDA", concepts=["Revenues"], periods=100,
                                      response_format="detailed")
    assert len(got["concepts"]["Revenues"]["observations"]) == 100
    capped = await service.company_facts("NVDA", concepts=["Revenues"], periods=500,
                                         response_format="detailed")
    assert len(capped["concepts"]["Revenues"]["observations"]) == service.MAX_FACT_PERIODS == 120


# ---------------------------------------------------------------- the engine's complete read

async def test_max_rows_none_returns_every_row_and_the_default_still_trims(patched_fetch, routes):
    """The MCP response must stay bounded (100 rows), but the ENGINE reads in process and a cap
    there silently drops the older rows of a heavy filer: META, 183 rows in 90 days, was judged on
    the newest 100 (2026-11-10). max_rows=None is the complete read."""
    patched_fetch(routes)
    full = await service.insider_transactions("NVDA", months=3, response_format="detailed",
                                              max_rows=None)
    assert full["transactions_shown"] == full["transactions_total"] == 6
    trimmed = await service.insider_transactions("NVDA", months=3, response_format="detailed",
                                                 max_rows=2)
    assert trimmed["transactions_shown"] == 2 and trimmed["transactions_total"] == 6


async def test_rows_carry_holding_line_and_plan_flag_and_holdings_carry_the_owner(patched_fetch, routes):
    patched_fetch(routes)
    p = await service.insider_transactions("NVDA", months=3, response_format="detailed", max_rows=None)
    row = p["transactions"][0]
    assert "direct_or_indirect" in row and "is_10b5_1_plan" in row
    assert isinstance(p["holdings"], list)
    for h in p["holdings"]:
        assert h["owner_group"] and h["accession"] and h["filing_date"]


async def test_coverage_complete_is_false_when_a_filing_is_unreadable(patched_fetch, routes):
    """Revue de branche : fenetre lue en entier mais un Form 4 illisible -> pas complete."""
    patched_fetch({**routes, "wf-form4_177.xml": "<html>gone</html>"})
    result = await service.insider_transactions("NVDA", months=1)
    assert result["covered_since"] is None and result["truncated"] is False
    assert len(result["unreadable_filings"]) == 1
    assert result["summary"]["coverage"]["complete"] is False


async def test_coverage_complete_is_true_when_every_filing_is_readable(patched_fetch, routes):
    patched_fetch(routes)
    result = await service.insider_transactions("NVDA", months=1)
    cov = result["summary"]["coverage"]
    assert result["covered_since"] is None and result["truncated"] is False
    assert result["unreadable_filings"] == []
    assert cov["complete"] is True and cov["covered_since"] is None
