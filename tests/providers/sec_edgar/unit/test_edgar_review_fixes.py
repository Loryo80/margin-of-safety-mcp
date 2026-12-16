"""Tests for the 2026-07-25 `/code-review` findings.

Grouped by provenance rather than by module: the review is why they exist.

**This file MIXES regressions with controls, and the difference is marked on each
one.** An earlier header claimed "each test here fails against the code as it stood
before that review" — measured, that was false for four of them. The claim mattered
more than the miscount: a reader trusts a suite in proportion to what its header
promises, and a blanket promise that is 64% true is worse than an honest split,
because it launders the controls into evidence they are not.

    REGRESSION — goes red against the pre-fix code. This is proof the fix does
                 something.
    CONTROL    — passes both before and after. Proves the fix did not break a
                 neighbouring behaviour, or guards against a plausible WRONG fix.
                 Valuable, but it is not evidence the bug existed.

Verify the split by checking the pre-fix sources out of `b29e1eb` and running this
file against them; do not take the labels on trust.
"""
from __future__ import annotations

from datetime import date

import pytest

from value_machine.providers.sec_edgar import parsers, service


@pytest.fixture(autouse=True)
def frozen_today(monkeypatch):
    """Pin 'today' so the recorded fixtures stay inside every `months=` window.

    The fixtures are dated 2026-07, so a `months=3` window stops matching them once
    real time moves on and the tests index an empty list (IndexError on 2026-11-05).
    Same pin as test_edgar_service.py -- conftest has no shared copy.
    """
    monkeypatch.setattr(service, "_today", lambda: date(2026, 7, 25))


# ------------------------------------------------- derivative rows in the summary

def _row(**kw):
    base = {
        "security": "Common Stock", "date": "2026-06-01", "code": "P",
        "code_meaning": "open-market or private purchase", "acquired_or_disposed": "A",
        "shares": 1000, "price_per_share": 100.0, "value_usd": 100_000.0,
        "shares_owned_after": 5000, "is_derivative": False, "is_open_market": True,
        "owner": "SMITH JANE", "owner_roles": ["director"],
        "accession": "0000000000-26-000001", "filing_date": "2026-06-02",
    }
    base.update(kw)
    return base


def test_derivative_P_rows_are_excluded_from_the_open_market_totals():
    """A `P` on Form 4's Table II is an OPTION/WARRANT purchase.

    It is priced at a premium or strike and counted in CONTRACT shares, so summing it
    beside common-stock buys reports money that was never spent on the equity. The
    concrete case: options over 50,000 shares at a $2 premium surfacing as a $100k
    "open-market purchase" of stock that never happened.

    Before the fix `buys` filtered on `code == "P"` alone, over a list that
    deliberately merges both tables — so this test's `buy_value_usd` was 200_000.
    """
    summary = service._insider_summary([
        _row(),  # genuine common-stock purchase
        _row(security="Employee Stock Option (Right to Buy)", is_derivative=True,
             shares=50_000, price_per_share=2.0, value_usd=100_000.0),
    ])
    assert summary["open_market_buys"] == 1
    assert summary["buy_shares"] == 1000
    assert summary["buy_value_usd"] == pytest.approx(100_000.0)
    assert summary["net_value_usd"] == pytest.approx(100_000.0)


def test_the_excluded_derivative_rows_are_counted_not_hidden():
    """Same discipline as `non_open_market_rows`: a bound must be REPORTED."""
    summary = service._insider_summary([
        _row(),
        _row(code="S", is_derivative=True, value_usd=999.0),
        _row(is_derivative=True, value_usd=999.0),
    ])
    assert summary["derivative_open_market_rows_excluded"] == 2
    assert "NON-DERIVATIVE" in summary["basis"]


def test_derivative_sales_do_not_inflate_net_selling():
    """The mirror case — a derivative `S` must not read as stock being sold."""
    summary = service._insider_summary([
        _row(code="S", acquired_or_disposed="D", value_usd=50_000.0),
        _row(code="S", acquired_or_disposed="D", is_derivative=True, value_usd=500_000.0),
    ])
    assert summary["open_market_sells"] == 1
    assert summary["sell_value_usd"] == pytest.approx(50_000.0)
    assert summary["distinct_sellers"] == 1


# --------------------------------------------- min_value_usd phantom adds / exits

def _pos(cusip, value, shares=100):
    return {"issuer": f"ISS-{cusip}", "cusip": cusip, "class": "COM",
            "shares": shares, "value_usd": value}


def test_a_markdown_across_the_threshold_is_not_reported_as_an_exit():
    """`min_value_usd` is a DISPLAY filter applied per quarter.

    Comparing two independently-filtered sets turns a threshold crossing into a trade
    the fund never made: $12M -> $8M at min=$10M drops out of `now`, stays in `was`,
    and reads as an EXIT. That is the same artefact CUSIP-matching exists to prevent,
    reintroduced one layer up. The delta must compare UNFILTERED sets.
    """
    current = {"positions": [], "_all_positions": [_pos("AAA", 8_000_000, shares=100)]}
    prior = {"positions": [_pos("AAA", 12_000_000, shares=100)],
             "_all_positions": [_pos("AAA", 12_000_000, shares=100)]}
    delta = service._holdings_delta(current, prior)
    assert delta["exited_positions"] == [], "a markdown is not an exit"
    assert delta["new_positions"] == []
    # Share count is unchanged, so it is not an increase or a reduction either.
    assert delta["increased"] == [] and delta["reduced"] == []


def test_a_markup_across_the_threshold_is_not_reported_as_a_new_position():
    current = {"positions": [_pos("BBB", 12_000_000)],
               "_all_positions": [_pos("BBB", 12_000_000)]}
    prior = {"positions": [], "_all_positions": [_pos("BBB", 8_000_000)]}
    delta = service._holdings_delta(current, prior)
    assert delta["new_positions"] == [], "a markup is not a new position"


def test_a_real_exit_is_still_reported():
    """CONTROL (passes pre-fix). The fix must not buy its correctness by blinding
    the delta to genuine exits."""
    current = {"positions": [], "_all_positions": []}
    prior = {"positions": [_pos("CCC", 12_000_000)],
             "_all_positions": [_pos("CCC", 12_000_000)]}
    delta = service._holdings_delta(current, prior)
    assert [p["cusip"] for p in delta["exited_positions"]] == ["CCC"]


def test_delta_falls_back_to_positions_when_the_unfiltered_set_is_absent():
    """CONTROL (passes pre-fix). Defensive: a period dict built elsewhere (an error
    row) must not KeyError."""
    current = {"positions": [_pos("DDD", 1)]}
    prior = {"positions": []}
    delta = service._holdings_delta(current, prior)
    assert [p["cusip"] for p in delta["new_positions"]] == ["DDD"]


# ------------------------------------------------------ joint Form 4 owner attribution

def test_a_joint_filing_counts_as_ONE_buyer_not_several():
    """CONTROL (passes pre-fix — `owners[0]` already collapsed a group to one name).

    A fund + its GP on one Form 4 is ONE economic decision. Counting each co-filer
    separately turns a single filing into 2-3 "distinct buyers", which is how a
    `distinct_buyers >= 3` cluster test manufactures conviction out of one filing.
    That over-count is the dangerous direction — it fabricates a signal rather than
    hiding one — so this guards against a plausible WRONG fix, not against the bug.
    """
    joint = {"owner": "ACME FUND LP", "owner_group": "ACME FUND LP + ACME GP LLC"}
    summary = service._insider_summary([
        _row(**joint), _row(**joint), _row(**joint),
    ])
    assert summary["open_market_buys"] == 3
    assert summary["distinct_buyers"] == 1, "one joint filing is one buyer"


def test_separate_filers_still_count_separately():
    """CONTROL (passes pre-fix). The fix must not collapse genuine clusters."""
    summary = service._insider_summary([
        _row(owner="SMITH JANE", owner_group="SMITH JANE"),
        _row(owner="JONES SAM", owner_group="JONES SAM"),
        _row(owner="LEE ALEX", owner_group="LEE ALEX"),
    ])
    assert summary["distinct_buyers"] == 3


def test_the_same_person_leading_two_different_groups_is_not_merged():
    """The under-count direction: keying on `owners[0]` alone merges distinct filers
    whenever one person heads more than one filing group."""
    summary = service._insider_summary([
        _row(owner="SMITH JANE", owner_group="SMITH JANE + TRUST A"),
        _row(owner="SMITH JANE", owner_group="SMITH JANE + TRUST B"),
    ])
    assert summary["distinct_buyers"] == 2


# ------------------------------------------- info-table candidate ordering (#7)

_INFO_TABLE_XML = """<?xml version="1.0"?>
<informationTable xmlns="http://www.sec.gov/edgar/document/thirteenf/informationtable">
  <infoTable>
    <nameOfIssuer>ACME CORP</nameOfIssuer>
    <titleOfClass>COM</titleOfClass>
    <cusip>000000000</cusip>
    <value>12345</value>
    <shrsOrPrnAmt><sshPrnamt>100</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
  </infoTable>
</informationTable>"""

_NOT_AN_INFO_TABLE = """<?xml version="1.0"?><edgarSubmission><headerData/></edgarSubmission>"""

_INDEX = """{"directory": {"item": [
  {"name": "coverpage.xml"},
  {"name": "form13fInfoTable.xml"}
]}}"""


async def test_info_table_tries_every_candidate_not_just_the_first(patched_fetch):
    """`index.json` item order is not contractual.

    A filing agent that names its cover page anything other than `primary_doc*.xml`
    leaves that document FIRST in the candidate list. Taking `candidates[0]` then
    fails the parse for that quarter and the whole holdings delta degrades to
    UNCHECKED — while the real information table sits at `candidates[1]`, unread.
    """
    patched_fetch({
        "index.json": _INDEX,
        "coverpage.xml": _NOT_AN_INFO_TABLE,     # first candidate, parses as nothing
        "form13fInfoTable.xml": _INFO_TABLE_XML,  # the real one, second
    })
    rows = await service._info_table(1234, {"accession": "0000000000-26-000001"})
    assert [r["issuer"] for r in rows] == ["ACME CORP"]


async def test_when_no_candidate_parses_the_error_says_what_was_tried(patched_fetch):
    """A total failure must name the documents attempted — otherwise the next reader
    cannot tell 'wrong filing' from 'SEC changed the schema'."""
    patched_fetch({
        "index.json": _INDEX,
        "coverpage.xml": _NOT_AN_INFO_TABLE,
        "form13fInfoTable.xml": _NOT_AN_INFO_TABLE,
    })
    with pytest.raises(Exception) as exc:
        await service._info_table(1234, {"accession": "0000000000-26-000001"})
    message = getattr(exc.value, "message", str(exc.value))
    assert "coverpage.xml" in message and "form13fInfoTable.xml" in message


def test_owner_key_falls_back_so_a_buyer_is_never_silently_dropped():
    """A row without `owner_group` must still be counted. A dropped buyer reads as a
    weaker cluster — a wrong answer wearing the costume of caution."""
    assert service._owner_key({"owner": "SOLO PERSON"}) == "SOLO PERSON"
    assert service._owner_key({}) is None
    summary = service._insider_summary([_row()])  # no owner_group key at all
    assert summary["distinct_buyers"] == 1


# ============================================================================
# END-TO-END coverage of the PRODUCTION paths the unit tests above only imply.
#
# The tests above feed hand-built dicts to `_insider_summary` / `_holdings_delta`.
# That proves the counters, and nothing about the code that BUILDS their input —
# so `owner_group` was asserted on a string the test itself wrote, and the whole
# of `institution_holdings` (the `_all_positions` split, the strip, the truncation
# recompute) had no coverage at all. These run through the real functions over the
# provider's single network seam.
# ============================================================================

_JOINT_FORM4 = """<?xml version="1.0"?>
<ownershipDocument>
  <documentType>4</documentType>
  <periodOfReport>2026-07-15</periodOfReport>
  <issuer><issuerCik>0001045810</issuerCik><issuerName>NVIDIA CORP</issuerName>
    <issuerTradingSymbol>NVDA</issuerTradingSymbol></issuer>
  <reportingOwner>
    <reportingOwnerId><rptOwnerCik>0000000001</rptOwnerCik>
      <rptOwnerName>ACME FUND LP</rptOwnerName></reportingOwnerId>
    <reportingOwnerRelationship><isDirector>0</isDirector><isOfficer>0</isOfficer>
      <isTenPercentOwner>1</isTenPercentOwner></reportingOwnerRelationship>
  </reportingOwner>
  <reportingOwner>
    <reportingOwnerId><rptOwnerCik>0000000002</rptOwnerCik>
      <rptOwnerName>ACME GP LLC</rptOwnerName></reportingOwnerId>
    <reportingOwnerRelationship><isDirector>1</isDirector><isOfficer>0</isOfficer>
      <isTenPercentOwner>0</isTenPercentOwner></reportingOwnerRelationship>
  </reportingOwner>
  <nonDerivativeTable>
    <nonDerivativeTransaction>
      <securityTitle><value>Common Stock</value></securityTitle>
      <transactionDate><value>2026-07-14</value></transactionDate>
      <transactionCoding><transactionFormType>4</transactionFormType>
        <transactionCode>P</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>1000</value></transactionShares>
        <transactionPricePerShare><value>200.00</value></transactionPricePerShare>
        <transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode>
      </transactionAmounts>
      <postTransactionAmounts>
        <sharesOwnedFollowingTransaction><value>5000</value></sharesOwnedFollowingTransaction>
      </postTransactionAmounts>
    </nonDerivativeTransaction>
  </nonDerivativeTable>
</ownershipDocument>"""


@pytest.fixture()
def routes(fixture):
    """Local copy — `routes` lives in test_edgar_service.py, not conftest."""
    return {
        "company_tickers.json": fixture("company_tickers.json"),
        "submissions/CIK0001045810.json": fixture("submissions_nvda.json"),
        "wf-form4_176.xml": fixture("form4.xml"),
        "wf-form4_177.xml": fixture("form4.xml"),
        "companyconcept": fixture("companyconcept_revenues.json"),
    }


async def test_a_JOINT_form4_is_assembled_with_every_owner(patched_fetch, routes):
    """REGRESSION — exercises the code that BUILDS `owner_group`, not a hand-written one.

    The unit tests above assert that a counter keyed on `owner_group` counts
    correctly when handed that field. Nothing there touches the assembly at
    `insider_transactions`, which is where finding #10's bug actually lived
    (`owner: result["owners"][0]["name"]`, dropping the rest).
    """
    joint_routes = dict(routes)
    joint_routes["wf-form4_176.xml"] = _JOINT_FORM4
    joint_routes["wf-form4_177.xml"] = _JOINT_FORM4
    patched_fetch(joint_routes)

    result = await service.insider_transactions("NVDA", months=3)
    txn = result["transactions"][0]

    assert txn["owners"] == ["ACME FUND LP", "ACME GP LLC"], "every reporting owner is kept"
    assert txn["is_joint_filing"] is True
    assert txn["owner_group"] == "ACME FUND LP + ACME GP LLC", "sorted, so it is stable"
    assert txn["owner"] == "ACME FUND LP", "primary retained for display"
    # Two filings of the SAME group is still one buyer.
    assert result["summary"]["distinct_buyers"] == 1


async def test_a_single_owner_filing_is_not_marked_joint(patched_fetch, routes):
    """CONTROL. The ordinary case must not acquire a joint flag."""
    patched_fetch(routes)
    result = await service.insider_transactions("NVDA", months=3)
    txn = result["transactions"][0]
    assert txn["is_joint_filing"] is False
    assert txn["owners"] == ["DOE JANE"]
    assert txn["owner_group"] == "DOE JANE"


# ------------------------------------------- institution_holdings, end to end

_SUBMISSIONS_13F = """{"cik": 1234567, "name": "ACME CAPITAL",
 "filings": {"recent": {
   "form": ["13F-HR", "13F-HR"],
   "accessionNumber": ["0001234567-26-000002", "0001234567-26-000001"],
   "filingDate": ["2026-05-15", "2026-02-14"],
   "reportDate": ["2026-03-31", "2025-12-31"],
   "primaryDocument": ["primary_doc.xml", "primary_doc.xml"]
 }, "files": []}}"""


def _infotable(*rows: tuple[str, str, int, int]) -> str:
    body = "".join(
        f"<infoTable><nameOfIssuer>{n}</nameOfIssuer><titleOfClass>COM</titleOfClass>"
        f"<cusip>{c}</cusip><value>{v}</value>"
        f"<shrsOrPrnAmt><sshPrnamt>{s}</sshPrnamt><sshPrnamtType>SH</sshPrnamtType>"
        f"</shrsOrPrnAmt></infoTable>"
        for n, c, v, s in rows
    )
    return ('<?xml version="1.0"?><informationTable xmlns="http://www.sec.gov/edgar/'
            f'document/thirteenf/informationtable">{body}</informationTable>')


_IDX = ('{"directory": {"item": [{"name": "primary_doc.xml"}, '
        '{"name": "form13fInfoTable.xml"}]}}')


async def test_an_unreadable_quarter_degrades_instead_of_crashing(patched_fetch):
    """REGRESSION — this raised `KeyError: 'positions_reported'` and killed the call.

    The error period built when `_info_table` fails carries no `positions_reported`,
    so the concise block's new `positions_truncated` computation crashed on it. `_tool`
    renders that as a message-less "UPSTREAM_ERROR: Unexpected error:" — and it took
    out the `changes -> UNCHECKED` degradation designed for exactly this case, which
    sits two branches above. Reachable in practice: the index.json fetch is outside
    the candidate loop, and a 13F-HR/A amendment may carry no information table.
    """
    patched_fetch({
        "submissions/CIK0001234567.json": _SUBMISSIONS_13F,
        # NOTE the dash-stripped accession: `_archive_dir` builds the directory that
        # way, so a route keyed on the dashed form silently matches nothing — which is
        # how the first cut of this test made BOTH quarters error and still passed.
        "000123456726000002/index.json": _IDX,
        "000123456726000001/index.json": _IDX,
        # Only the NEWER quarter's table resolves; the older one has no route.
        "000123456726000002/form13fInfoTable.xml": _infotable(("ACME", "000000000", 5_000_000, 100)),
    })
    result = await service.institution_holdings("1234567", quarters=2)

    assert len(result["periods"]) == 2
    assert any(p.get("error") for p in result["periods"]), "the bad quarter is reported"
    assert result["changes"]["status"] == "UNCHECKED", (
        "the degradation path must be REACHABLE — it is the whole point of the branch"
    )
    assert "This is not 'no changes'" in result["changes"]["reason"]
    assert result["changes"]["reason"].startswith(
        "one of the two most recent quarters could not be rebuilt (an information table or an "
        "amendment cover page could not be read, or an amendment has no original)")


async def test_the_internal_all_positions_key_never_reaches_the_wire(patched_fetch):
    """`_all_positions` exists only so the delta can compare unfiltered sets.

    Its own comment promises it "must never reach the wire, in either response format".
    An internal key on a public MCP payload is a contract nobody agreed to.
    """
    patched_fetch({
        "submissions/CIK0001234567.json": _SUBMISSIONS_13F,
        "index.json": _IDX,
        "form13fInfoTable.xml": _infotable(("ACME", "000000000", 5_000_000, 100)),
    })
    for fmt in ("concise", "detailed"):
        result = await service.institution_holdings("1234567", quarters=2, response_format=fmt)
        for period in result["periods"]:
            assert "_all_positions" not in period, f"internal key leaked in {fmt}"


async def test_positions_truncated_reports_the_CUT_not_the_callers_filter(patched_fetch):
    """REGRESSION — the flag compared against the UNFILTERED row count.

    With `min_value_usd` dropping 1 of 2 rows and the 20-cap truncating nothing, it
    reported `positions_truncated: True`. A bound that reports the wrong bound is
    worse than no bound: it sends the reader to `detailed` for rows that do not exist.
    """
    patched_fetch({
        "submissions/CIK0001234567.json": _SUBMISSIONS_13F,
        "index.json": _IDX,
        "form13fInfoTable.xml": _infotable(
            ("BIG", "000000001", 50_000_000, 100),
            ("SMALL", "000000002", 1_000, 5),
        ),
    })
    result = await service.institution_holdings(
        "1234567", quarters=1, min_value_usd=10_000_000
    )
    period = result["periods"][0]
    assert period["positions_reported"] == 2, "raw rows in the filing"
    assert period["positions_filtered"] == 1, "survived the caller's threshold"
    assert period["positions_shown"] == 1
    assert period["positions_truncated"] is False, "the 20-cap cut nothing"


# --------------------------------------- the 13F CUSIP collapse (2026-07-25 review #1)

def _pos_row(cusip: str, shares: int, value: float, issuer: str = "ACME") -> dict:
    return {"issuer": issuer, "cusip": cusip, "class": "COM",
            "shares": shares, "value_usd": value}


def test_repeated_cusip_rows_are_SUMMED_not_overwritten():
    """REGRESSION — `{p["cusip"]: p for p in ...}` kept only the LAST sub-row.

    A 13F-HR lists the same CUSIP several times, split by investment discretion and by
    "other managers" — normal for any filer with more than one manager, including this
    tool's own documented example (Berkshire's AAPL). The dict comprehension silently
    discarded all but one row, so a position filed as 200+80+20 was compared against a
    prior quarter's 250+50 as **20 against 50**: a "reduction" of a position that GREW.
    """
    current = {"positions": [], "_all_positions": [
        _pos_row("AAA", 200, 2_000.0), _pos_row("AAA", 80, 800.0), _pos_row("AAA", 20, 200.0),
    ]}
    prior = {"positions": [], "_all_positions": [
        _pos_row("AAA", 250, 2_500.0), _pos_row("AAA", 50, 500.0),
    ]}
    delta = service._holdings_delta(current, prior)

    assert delta["reduced"] == [], "300 vs 300 shares is not a reduction"
    assert delta["increased"] == [], "and it is not an increase either"
    assert delta["new_positions"] == [] and delta["exited_positions"] == []


def test_the_collapse_direction_does_not_depend_on_ROW_ORDER():
    """The pre-fix bug flipped sign on nothing but the order inside the two filings."""
    rows_a = [_pos_row("AAA", 10, 100.0), _pos_row("AAA", 290, 2_900.0)]
    rows_b = [_pos_row("AAA", 290, 2_900.0), _pos_row("AAA", 10, 100.0)]
    for now_rows, was_rows in ((rows_a, rows_b), (rows_b, rows_a)):
        delta = service._holdings_delta(
            {"positions": [], "_all_positions": list(now_rows)},
            {"positions": [], "_all_positions": list(was_rows)},
        )
        assert delta["counts"] == {"new": 0, "exited": 0, "increased": 0, "reduced": 0, "splits": 0, "split_suspected": 0}


def test_a_real_increase_still_reports_after_aggregation():
    """CONTROL — the fix must not flatten genuine activity into silence."""
    delta = service._holdings_delta(
        {"positions": [], "_all_positions": [_pos_row("AAA", 200, 2_000.0),
                                             _pos_row("AAA", 200, 2_000.0)]},
        {"positions": [], "_all_positions": [_pos_row("AAA", 100, 1_000.0),
                                             _pos_row("AAA", 50, 500.0)]},
    )
    assert [p["cusip"] for p in delta["increased"]] == ["AAA"]
    assert delta["increased"][0]["shares_before"] == 150
    assert delta["increased"][0]["shares_after"] == 400
    assert delta["increased"][0]["value_usd"] == 4_000.0, "the POSITION's value, not a sub-row's"


def test_aggregation_is_idempotent():
    """It runs at build time AND at comparison time; the second pass must be a no-op."""
    once = service._aggregate_by_cusip([_pos_row("AAA", 10, 100.0), _pos_row("AAA", 20, 200.0)])
    twice = service._aggregate_by_cusip(once)
    assert twice == once
    assert once[0]["rows_combined"] == 2


def test_an_unreadable_sub_row_is_not_summed_as_zero():
    """None means UNREADABLE, never 0 — summing it as 0 understates in the one
    direction that reads as a real trade."""
    merged = service._aggregate_by_cusip(
        [_pos_row("AAA", 100, None), _pos_row("AAA", 50, 500.0)]
    )
    assert merged[0]["value_usd"] == 500.0
    assert merged[0]["partial_sum"] == ["value_usd"], "the shortfall is REPORTED, not silent"


def test_a_row_with_no_cusip_is_passed_through_not_merged_with_others():
    """Two unidentifiable rows are not evidence they are the same security."""
    merged = service._aggregate_by_cusip(
        [_pos_row(None, 10, 100.0, "ONE"), _pos_row(None, 20, 200.0, "TWO")]
    )
    assert len(merged) == 2


async def test_min_value_usd_is_applied_to_the_POSITION_not_to_each_sub_row(patched_fetch):
    """A $12M holding split across three managers is three $4M rows.

    Filtering before the merge dropped the whole position at a $10M threshold — the
    caller's display filter deleting a holding that clears it twice over.
    """
    patched_fetch({
        "submissions/CIK0001234567.json": _SUBMISSIONS_13F,
        "index.json": _IDX,
        "form13fInfoTable.xml": _infotable(
            ("SPLIT", "000000001", 4_000_000, 40),
            ("SPLIT", "000000001", 4_000_000, 40),
            ("SPLIT", "000000001", 4_000_000, 40),
        ),
    })
    result = await service.institution_holdings(
        "1234567", quarters=1, min_value_usd=10_000_000
    )
    period = result["periods"][0]

    assert period["positions_reported"] == 3, "raw filed rows"
    assert period["positions_aggregated"] == 1, "one SECURITY"
    assert period["positions_filtered"] == 1, "the $12M position clears a $10M floor"
    assert period["positions"][0]["value_usd"] == 12_000_000
    assert period["positions"][0]["shares"] == 120
    assert period["positions"][0]["rows_combined"] == 3
    assert "merged into 1 positions on CUSIP" in period["aggregation_note"], (
        "the merge is REPORTED — an unexplained row count is how a reader concludes "
        "the tool lost data"
    )


async def test_an_unsplit_filing_carries_no_aggregation_note(patched_fetch):
    """CONTROL — the note must mark a real merge, not appear on every payload."""
    patched_fetch({
        "submissions/CIK0001234567.json": _SUBMISSIONS_13F,
        "index.json": _IDX,
        "form13fInfoTable.xml": _infotable(("ACME", "000000000", 5_000_000, 100)),
    })
    result = await service.institution_holdings("1234567", quarters=1)
    period = result["periods"][0]
    assert "aggregation_note" not in period
    assert period["positions_reported"] == period["positions_aggregated"] == 1


# ------------------------------- the dropped pagination bound (2026-07-25 review #3)

async def test_insider_transactions_reports_SECs_pagination_bound(patched_fetch, routes):
    """REGRESSION — the value was computed by `parse_submissions` and then dropped.

    `filings.recent` holds only the most recent ~1000 filings or one year, and `months`
    accepts up to 24 — so for a heavy filer the window can be searched over a partial
    slice while `truncated` is false (the `max_filings` cap never bound) and
    `filings_matched` reads authoritative. A client asking 18 months of Form 4s would get
    "no insider buying" for a period that was never fetched. `filings()` has surfaced
    this since it was written; this tool — the most-called one — did not.
    """
    patched_fetch(routes)
    result = await service.insider_transactions("NVDA", months=3)

    assert result["older_filings_available"] is True
    assert result["truncated"] is False, "the OTHER bound did not bind — that is the point"
    assert "NOT evidence of no insider activity" in result["older_filings_note"]


# ---------------- the UNBOUNDED `detailed` row list (2026-07-25, found by live testing)

async def test_detailed_transaction_rows_are_bounded(patched_fetch, routes, monkeypatch):
    """REGRESSION — `concise` was capped at 25 since it was written; `detailed` was
    capped by NOTHING, and that is a transport defect rather than a cosmetic one.

    The payload crosses an MCP boundary with a response-size limit, so an unbounded
    list does not degrade into a long answer — it FAILS THE WHOLE CALL and returns no
    data. Found by a live call against a real heavy filer: its first
    `detailed` call came back an oversized-payload error and it had to retry blind.

    Measured on heavy filers the same day: LRCX 147 rows / ~19.6k tokens, NVDA 88 /
    ~11.8k, and AVGO **219 rows / ~29.7k tokens — over the limit**. A name on
    which asking for the richer format cost the entire answer.

    The cap is monkeypatched down rather than fed 100+ synthetic rows: the module reads
    the constant at call time, so this exercises the real slicing branch, and a test
    that asserted the CONSTANT instead of the module would be the vacuous shape §25c
    already shipped once.
    """
    monkeypatch.setattr(service, "_MAX_DETAILED_TRANSACTIONS", 1)
    patched_fetch(routes)
    result = await service.insider_transactions("NVDA", months=3, response_format="detailed")

    assert result["transactions_total"] > 1, (
        "the fixture yields too few rows for the cap to bind — this test would pass vacuously"
    )
    assert result["transactions_shown"] == 1, (
        "`detailed` did not apply the cap: an unbounded row list is the defect itself"
    )
    assert len(result["transactions"]) == 1


async def test_the_detailed_cap_is_reported_not_silent(patched_fetch, routes, monkeypatch):
    """REGRESSION — this module's standing rule is that a bound must be REPORTED.

    A trimmed list that reads as complete is the failure this repo is organised
    against: `filings_matched`/`truncated` and `older_filings_available` both exist
    because a bound nobody can see is a bound nobody honours.
    """
    monkeypatch.setattr(service, "_MAX_DETAILED_TRANSACTIONS", 1)
    patched_fetch(routes)
    result = await service.insider_transactions("NVDA", months=3, response_format="detailed")

    assert "transactions_note" in result
    assert "fewer rows displayed" in result["transactions_note"], (
        "the note must say the ROWS were trimmed, not the transactions — a reader that "
        "reads it as 'this insider traded once' has been told something false"
    )


async def test_the_summary_is_invariant_to_the_row_cap(patched_fetch, routes, monkeypatch):
    """REGRESSION — this is what makes trimming SAFE, and it is the load-bearing half.

    `summary` is computed over every row read, BEFORE the slice. If the cap ever moved
    a number the reader reasons from — `open_market_buys`, `distinct_buyers`, the dollar
    totals — then bounding the payload would have bought transport safety with a wrong
    answer, which is the trade this repo must never make silently.
    """
    patched_fetch(routes)
    uncapped = await service.insider_transactions("NVDA", months=3, response_format="detailed")

    monkeypatch.setattr(service, "_MAX_DETAILED_TRANSACTIONS", 1)
    patched_fetch(routes)
    capped = await service.insider_transactions("NVDA", months=3, response_format="detailed")

    assert capped["transactions_shown"] < uncapped["transactions_shown"], "the cap did not bind"
    assert capped["summary"] == uncapped["summary"], (
        "the row cap moved a summary number — trimming the display must never change the counts"
    )
    assert capped["transactions_total"] == uncapped["transactions_total"]


async def test_an_uncapped_response_carries_no_trim_note(patched_fetch, routes):
    """CONTROL (passes pre-fix). The note must mark a real trim, not decorate every
    payload — otherwise a reader learns to ignore it, which is how a cried-wolf bound
    stops being a bound."""
    patched_fetch(routes)
    result = await service.insider_transactions("NVDA", months=3, response_format="detailed")

    assert result["transactions_shown"] == result["transactions_total"]
    assert "transactions_note" not in result


async def test_concise_still_caps_at_25(patched_fetch, routes, monkeypatch):
    """CONTROL (passes pre-fix). Guards against the plausible WRONG fix — routing both
    formats through the new constant, which would silently widen `concise` from 25 to
    100 and quadruple the payload every client actually asks for."""
    monkeypatch.setattr(service, "_MAX_DETAILED_TRANSACTIONS", 1)
    patched_fetch(routes)
    result = await service.insider_transactions("NVDA", months=3, response_format="concise")

    assert result["transactions_shown"] == min(25, result["transactions_total"]), (
        "`concise` must keep its own 25-row bound — it must not inherit the detailed cap"
    )


# ------------------ 13F amendments merged into their quarter (stress test 0.1.1, #4)
#
# REGRESSION, all of them: before this fix `institution_holdings` took the N most
# recent FILINGS (13F-HR and 13F-HR/A alike, ordered by filing date), so a 1-line
# NEW HOLDINGS amendment of Q2 filed the same day as Q3 became "the prior quarter"
# and `changes` reported every Q3 position as new / every Q2 one as exited.

_Q3, _Q2, _Q1 = "2025-09-30", "2025-06-30", "2025-03-31"


def _submissions_13f(rows: list[tuple[str, str, str, str]]) -> str:
    """rows: (form, accession, filing_date, report_date), any order."""
    import json as _json

    return _json.dumps({"cik": 1234567, "name": "ACME CAPITAL", "filings": {"recent": {
        "form": [r[0] for r in rows],
        "accessionNumber": [r[1] for r in rows],
        "filingDate": [r[2] for r in rows],
        "reportDate": [r[3] for r in rows],
        "primaryDocument": ["primary_doc.xml"] * len(rows),
    }, "files": []}})


def _cover(*, amendment: bool, amendment_type: str | None = None,
           report_type: str = "13F HOLDINGS REPORT") -> str:
    info = (f"<amendmentInfo><amendmentType>{amendment_type}</amendmentType></amendmentInfo>"
            if amendment_type else "")
    return ('<?xml version="1.0"?><edgarSubmission xmlns="http://www.sec.gov/edgar/thirteenffiler">'
            "<headerData><submissionType>13F-HR</submissionType></headerData>"
            f"<formData><coverPage><reportCalendarOrQuarter>06-30-2025</reportCalendarOrQuarter>"
            f"<isAmendment>{'true' if amendment else 'false'}</isAmendment>{info}"
            f"<reportType>{report_type}</reportType></coverPage></formData></edgarSubmission>")


# Accessions (dash-stripped in archive paths): 4 = Q3 original, 3 = Q2 amendment,
# 2 = Q2 original, 1 = Q1 original.
_ACC = {n: f"0001234567-25-00000{n}" for n in (1, 2, 3, 4)}


def _dir(n: int) -> str:
    return f"00012345672500000{n}/"


def _amended_routes(amendment_type: str | None, *, original_q2: bool = True) -> dict[str, str]:
    rows = [
        ("13F-HR", _ACC[4], "2025-11-14", _Q3),
        ("13F-HR/A", _ACC[3], "2025-11-14", _Q2),
        ("13F-HR", _ACC[1], "2025-05-15", _Q1),
    ]
    if original_q2:
        rows.insert(2, ("13F-HR", _ACC[2], "2025-08-14", _Q2))
    routes = {
        "submissions/CIK0001234567.json": _submissions_13f(rows),
        _dir(3) + "primary_doc.xml": _cover(amendment=True, amendment_type=amendment_type),
    }
    tables = {
        4: _infotable(("ALPHA", "000000001", 3_000_000, 30), ("BETA", "000000002", 2_000_000, 20),
                      ("GAMMA", "000000003", 1_000_000, 10)),
        3: _infotable(("GAMMA", "000000003", 900_000, 9)),
        2: _infotable(("ALPHA", "000000001", 2_500_000, 25), ("BETA", "000000002", 2_000_000, 20)),
        1: _infotable(("ALPHA", "000000001", 2_000_000, 20)),
    }
    for n, table in tables.items():
        routes[_dir(n) + "index.json"] = _IDX
        routes[_dir(n) + "form13fInfoTable.xml"] = table
    return routes


async def test_amendment_is_merged_into_its_quarter_not_counted_as_one(patched_fetch):
    patched_fetch(_amended_routes("NEW HOLDINGS"))
    result = await service.institution_holdings("1234567", quarters=2)

    assert [p["report_date"] for p in result["periods"]] == [_Q3, _Q2]
    q2 = result["periods"][1]
    assert "error" not in q2
    assert {p["cusip"] for p in q2["positions"]} == {"000000001", "000000002", "000000003"}
    assert q2["accession"] == _ACC[2] and q2["filing_date"] == "2025-08-14", (
        "the period keeps the ORIGINAL's accession and filing date"
    )
    assert [f["accession"] for f in q2["filings"]] == [_ACC[2], _ACC[3]], "filing order"
    assert len(q2["filings"]) == 2
    assert q2["filings"][1]["amendment_type"] == "NEW HOLDINGS"
    assert q2["filings"][1]["form"] == "13F-HR/A"
    assert q2["filings"][0]["amendment_type"] is None
    assert "2025-11-14" in q2["amendments_note"]
    assert "amendments_note" not in result["periods"][0]


async def test_changes_compare_full_quarters(patched_fetch):
    patched_fetch(_amended_routes("NEW HOLDINGS"))
    result = await service.institution_holdings("1234567", quarters=2)
    changes = result["changes"]

    assert changes["compared"] == {"current": _Q3, "prior": _Q2}
    exited = {p["cusip"] for p in changes["exited_positions"]}
    assert "000000001" not in exited and "000000002" not in exited
    assert changes["counts"] == {"new": 0, "exited": 0, "increased": 2, "reduced": 0, "splits": 0, "split_suspected": 0}


async def test_quarters_counts_distinct_report_dates(patched_fetch):
    patched_fetch(_amended_routes("NEW HOLDINGS"))
    result = await service.institution_holdings("1234567", quarters=3)
    assert [p["report_date"] for p in result["periods"]] == [_Q3, _Q2, _Q1]
    assert result["quarters_returned"] == 3


async def test_restatement_replaces_quarter(patched_fetch):
    patched_fetch(_amended_routes("RESTATEMENT"))
    result = await service.institution_holdings("1234567", quarters=2)
    q2 = result["periods"][1]
    assert [p["cusip"] for p in q2["positions"]] == ["000000003"]
    assert q2["positions"][0]["shares"] == 9
    assert q2["filings"][1]["amendment_type"] == "RESTATEMENT"


async def test_unreadable_amendment_cover_degrades(patched_fetch):
    patched_fetch(_amended_routes(None))  # isAmendment true, no amendmentType
    result = await service.institution_holdings("1234567", quarters=2)
    q2 = result["periods"][1]
    assert q2["report_date"] == _Q2
    assert q2["error"] == "PARSE_FAILED"
    assert q2["positions"] == []
    assert result["changes"]["status"] == "UNCHECKED"


async def test_amendment_cover_transport_error_keeps_its_code(patched_fetch):
    from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode

    routes = _amended_routes("NEW HOLDINGS")
    routes[_dir(3) + "primary_doc.xml"] = EdgarError(ErrorCode.TIMEOUT, "slow")
    patched_fetch(routes)
    result = await service.institution_holdings("1234567", quarters=2)
    assert result["periods"][1]["error"] == "TIMEOUT", "not relabelled PARSE_FAILED"
    assert result["changes"]["status"] == "UNCHECKED"


async def test_amendment_without_original_degrades(patched_fetch):
    patched_fetch(_amended_routes("NEW HOLDINGS", original_q2=False))
    result = await service.institution_holdings("1234567", quarters=2)
    q2 = result["periods"][1]
    assert q2["report_date"] == _Q2
    assert q2.get("error")
    assert q2["positions"] == []
    assert result["changes"]["status"] == "UNCHECKED"


async def test_originals_do_not_read_the_cover_page(patched_fetch):
    calls: list = []
    patched_fetch(_amended_routes("NEW HOLDINGS"), calls=calls)
    await service.institution_holdings("1234567", quarters=3)
    covers = [p for _, p in calls if p.endswith("primary_doc.xml")]
    assert covers == [f"Archives/edgar/data/1234567/{_dir(3)}primary_doc.xml"]


def test_parse_13f_cover():
    assert parsers.parse_13f_cover(_cover(amendment=False)) == {
        "is_amendment": False, "amendment_type": None, "report_type": "13F HOLDINGS REPORT"}
    assert parsers.parse_13f_cover(_cover(amendment=True, amendment_type="RESTATEMENT")) == {
        "is_amendment": True, "amendment_type": "RESTATEMENT",
        "report_type": "13F HOLDINGS REPORT"}
    assert parsers.parse_13f_cover(_cover(amendment=True, amendment_type="NEW HOLDINGS")) == {
        "is_amendment": True, "amendment_type": "NEW HOLDINGS",
        "report_type": "13F HOLDINGS REPORT"}


def test_parse_13f_cover_rejects_unreadable_xml():
    from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode

    for bad in ("<html>not xml", "<informationTable/>"):
        with pytest.raises(EdgarError) as exc:
            parsers.parse_13f_cover(bad)
        assert exc.value.code is ErrorCode.PARSE_FAILED


# ---------------------------------- min_value_usd filters the rendered `changes` lists (0.1.12)

def _two_quarters(prior: tuple, current: tuple) -> dict[str, str]:
    return {
        "submissions/CIK0001234567.json": _SUBMISSIONS_13F,
        "000123456726000002/index.json": _IDX,
        "000123456726000001/index.json": _IDX,
        "000123456726000002/form13fInfoTable.xml": _infotable(*current),
        "000123456726000001/form13fInfoTable.xml": _infotable(*prior),
    }


async def test_min_value_filters_changes_lists_after_the_comparison(patched_fetch):
    patched_fetch(_two_quarters(
        prior=[("MARKDOWN", "000000001", 12_000_000, 100), ("BIGUP", "000000002", 20_000_000, 100),
               ("GONE", "000000003", 5_000_000, 50), ("NOVAL", "000000004", 1, 10)],
        current=[("MARKDOWN", "000000001", 8_000_000, 60), ("BIGUP", "000000002", 30_000_000, 150),
                 ("NEWSMALL", "000000005", 2_000_000, 5)]))
    result = await service.institution_holdings("1234567", quarters=2, min_value_usd=10e6)
    ch = result["changes"]
    # franchissement de seuil : ni sortie ni nouveau, et absent de `reduced` rendu
    assert "000000001" not in {p["cusip"] for p in ch["exited_positions"] + ch["new_positions"]}
    assert [p["cusip"] for p in ch["reduced"]] == []
    assert [p["cusip"] for p in ch["increased"]] == ["000000002"]
    assert ch["new_positions"] == [] and ch["exited_positions"] == []
    # `counts` compte tous les changements (comparaison faite sur les positions non filtrees)
    assert ch["counts"] == {"new": 1, "exited": 2, "increased": 1, "reduced": 1, "splits": 0, "split_suspected": 0}
    assert ch["min_value_usd"] == 10e6


async def test_min_value_keeps_a_changes_row_whose_value_is_none(patched_fetch):
    row = ("A", "000000001", 50_000_000, 1)
    patched_fetch(_two_quarters(prior=[row], current=[row]))
    result = await service.institution_holdings("1234567", quarters=2, min_value_usd=10e6)
    assert result["changes"]["min_value_usd"] == 10e6
    # direct : une ligne a valeur None reste
    changes = {"new_positions": [{"cusip": "N", "value_usd": None}, {"cusip": "S", "value_usd": 1.0}],
               "exited_positions": [], "increased": [], "reduced": [],
               "counts": {"new": 2, "exited": 0, "increased": 0, "reduced": 0}}
    service._filter_changes(changes, 10e6)
    assert [p["cusip"] for p in changes["new_positions"]] == ["N"]


async def test_min_value_zero_leaves_changes_unchanged(patched_fetch):
    patched_fetch(_two_quarters(
        prior=[("MARKDOWN", "000000001", 12_000_000, 100)],
        current=[("MARKDOWN", "000000001", 8_000_000, 60)]))
    result = await service.institution_holdings("1234567", quarters=2, min_value_usd=0)
    ch = result["changes"]
    assert [p["cusip"] for p in ch["reduced"]] == ["000000001"]
    assert "min_value_usd" not in ch


async def test_min_value_concise_cut_applies_to_the_filtered_lists(patched_fetch):
    many = [(f"N{i}", f"{i:09d}", 20_000_000 + i, 1) for i in range(1, 31)]
    small = [(f"S{i}", f"9{i:08d}", 1_000, 1) for i in range(1, 6)]
    patched_fetch(_two_quarters(prior=[("OLD", "000000999", 30_000_000, 1)], current=many + small))
    result = await service.institution_holdings("1234567", quarters=2, min_value_usd=10e6)
    ch = result["changes"]
    assert len(ch["new_positions"]) == 20
    assert ch["truncated_lists"]["new_positions"] == {"shown": 20, "total": 30}
    assert ch["counts"]["new"] == 35


# ------------------ 13F unit detection (REGISTER S38.1, 0.1.29)
#
# Found live on 2026-12-13: Baupost's 13F for 2026-06-30 and 2026-09-30 (filed after the 2023 switch to dollars) still
# reports the value column in THOUSANDS; the date-only rule served Amazon at 932,781 USD for 3,743,854 shares.

def _thousands_routes(n_lines: int, *, put_call_line: bool = False) -> dict[str, str]:
    rows = [("13F-HR", "0001234567-26-000002", "2026-11-14", "2026-09-30")]
    lines = [(f"ISSUER{i}", f"00000000{i}", 25_000 + i, 100_000) for i in range(n_lines)]  # 0.25 USD per share as filed
    table = _infotable(*lines)
    if put_call_line:   # an option line priced at 50 USD a share, ignored by the rule
        table = table.replace("</informationTable>",
                              "<infoTable><nameOfIssuer>OPT</nameOfIssuer><titleOfClass>CALL</titleOfClass>"
                              "<cusip>000000099</cusip><value>5000000</value><shrsOrPrnAmt><sshPrnamt>100000</sshPrnamt>"
                              "<sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt><putCall>Call</putCall></infoTable>"
                              "</informationTable>")
    return {"submissions/CIK0001234567.json": _submissions_13f(rows),
            "00012345672600000" + "2/index.json": _IDX,
            "00012345672600000" + "2/form13fInfoTable.xml": table}


def _closes(monkeypatch, closes, reason=None):
    """Market closes from a table instead of OpenFIGI + Alpaca (REGISTER S39.1); records the calls."""
    calls = []

    async def fake(cusips, day):
        calls.append((list(cusips), day))
        return {c: closes[c] for c in cusips if c in closes}, reason
    monkeypatch.setattr(service, "_thirteen_f_market_closes", fake)
    return calls


async def test_thirteen_f_in_thousands_after_2023_is_detected_and_converted(patched_fetch, monkeypatch):
    """S39.1: the median only triggers; the closes at the report date (250 USD vs 0.25 as filed) confirm thousands."""
    calls = _closes(monkeypatch, {f"00000000{i}": 250.0 for i in range(5)})
    patched_fetch(_thousands_routes(5, put_call_line=True))
    result = await service.institution_holdings("1234567", quarters=1, response_format="detailed")
    period = result["periods"][0]
    assert period["value_units"] == "thousands_detected"
    f = period["filings"][0]
    assert f["value_units"] == "thousands_detected"
    assert f["unit_check"]["verdict"] == "thousands" and f["unit_check"]["priced"] == 5
    assert f["unit_check"]["median_ratio"] == pytest.approx(0.001, rel=1e-3)
    by_cusip = {p["cusip"]: p for p in period["positions"]}
    assert by_cusip["000000000"]["value_usd"] == 25_000_000
    assert by_cusip["000000099"]["value_usd"] == 5_000_000_000, "the whole document is in thousands"
    assert result["warnings"] == ["thirteen_f_thousands_detected"]
    assert calls == [([f"00000000{i}" for i in (4, 3, 2, 1, 0)], date(2026, 9, 30))], "largest share lines, report date"


async def test_thirteen_f_low_median_stays_in_dollars_when_the_market_says_dollars(patched_fetch, monkeypatch):
    """Found in measure S38.5 (DuPont Capital, 2026-09-30): a dollar filing made mostly of warrants and rights priced
    under 1 USD has a median under 1 USD; S38.1 multiplied the whole book by 1000. The closes equal the implied prices."""
    _closes(monkeypatch, {f"00000000{i}": (25_000 + i) / 100_000 for i in range(5)})
    patched_fetch(_thousands_routes(5))
    result = await service.institution_holdings("1234567", quarters=1, response_format="detailed")
    period = result["periods"][0]
    assert period["value_units"] == "dollars"
    assert period["filings"][0]["unit_check"]["verdict"] == "dollars"
    assert {p["value_usd"] for p in period["positions"]} == {25_000 + i for i in range(5)}
    assert "warnings" not in result


async def test_thirteen_f_low_median_without_confirmation_is_left_as_filed(patched_fetch, monkeypatch):
    """No close (no Alpaca key, no ticker, provider down): left as filed, never x1000 on the median alone, and said."""
    _closes(monkeypatch, {"000000000": 250.0}, reason="alpaca_not_configured")    # 1 priced line, 3 needed
    patched_fetch(_thousands_routes(5))
    result = await service.institution_holdings("1234567", quarters=1, response_format="detailed")
    period = result["periods"][0]
    assert period["value_units"] == "dollars_unconfirmed"
    check = period["filings"][0]["unit_check"]
    assert check["verdict"] == "undetermined" and check["priced"] == 1 and check["reason"] == "alpaca_not_configured"
    assert {p["value_usd"] for p in period["positions"]} == {25_000 + i for i in range(5)}
    assert result["warnings"] == ["thirteen_f_units_unconfirmed"]


@pytest.mark.parametrize(("ratios", "verdict"), [
    ([1.0] * 3, "dollars"), ([0.5] * 3, "dollars"), ([2.0] * 3, "dollars"),
    ([0.001] * 3, "thousands"), ([0.0005] * 3, "thousands"), ([0.002] * 3, "thousands"),
    ([0.49] * 3, "undetermined"), ([2.01] * 3, "undetermined"), ([0.0021] * 3, "undetermined"),
    ([0.00049] * 3, "undetermined"), ([1.0, 1.0], "undetermined"), ([], "undetermined"),
    ([0.001, 0.001, 1.0], "thousands"), ([0.001, 1.0, 1.0], "dollars"),
    ([1.0, 0.001, 0.001, 1.0], "dollars"),             # even count: mean of the two middle ratios, 0.5005
    ([3.0, 0.001, 0.001, 3.0], "dollars"),             # 1.5005, while the upper middle alone (3.0) is out of band
])
def test_thirteen_f_unit_verdict_bands(ratios, verdict):
    assert service._thirteen_f_unit_verdict(ratios)[0] == verdict


async def test_thirteen_f_with_four_share_lines_stays_in_dollars(patched_fetch):
    patched_fetch(_thousands_routes(4))
    result = await service.institution_holdings("1234567", quarters=1, response_format="detailed")
    period = result["periods"][0]
    assert period["value_units"] == "dollars"
    assert {p["value_usd"] for p in period["positions"]} == {25_000 + i for i in range(4)}
    assert "warnings" not in result


async def test_thirteen_f_units_by_date_before_2023(patched_fetch):
    routes = _thousands_routes(5)
    routes["submissions/CIK0001234567.json"] = _submissions_13f(
        [("13F-HR", "0001234567-26-000002", "2022-11-14", "2022-09-30")])
    patched_fetch(routes)
    result = await service.institution_holdings("1234567", quarters=1, response_format="detailed")
    period = result["periods"][0]
    assert period["value_units"] == "thousands_by_date"
    assert period["positions"][0]["value_usd"] == 25_004_000
    assert "warnings" not in result, "the date rule is the documented one, no warning"


def test_thirteen_f_unit_rule_boundaries():
    filed = date(2026, 11, 14)
    row = lambda v, s, t="SH", pc=None: {"value_raw": v, "shares": s, "shares_type": t, "put_call": pc}
    just_below = [row(99, 100)] * 5           # 0.99 USD
    at_one = [row(100, 100)] * 5              # 1.00 USD: not strictly below
    assert service._thirteen_f_unit(just_below, filed) == "market_check"
    assert service._thirteen_f_unit(at_one, filed) == "dollars"
    assert service._thirteen_f_unit([row(1, 100, "PRN")] * 5, filed) == "dollars", "principal lines are not shares"
    assert service._thirteen_f_unit([row(1, 100, None)] * 5, filed) == "dollars", "a line without a type is not priced"
    assert service._thirteen_f_unit([row(1, 100, pc="Put")] * 5, filed) == "dollars", "options are ignored"
    assert service._thirteen_f_unit([row(0, 100)] * 5, filed) == "dollars", "zero values are ignored"
    assert service._thirteen_f_unit(just_below, date(2022, 11, 14)) == "thousands_by_date"
    assert service._thirteen_f_unit(just_below, None) is None


async def test_thirteen_f_market_closes_skips_refused_symbols_and_stops_on_auth(monkeypatch):
    """One symbol Alpaca refuses (DuPont: an OpenFIGI warrant ticker) loses only its own close; missing credentials stop
    the check with a reason; the close is the last session on or before the report date."""
    from value_machine.providers import openfigi
    from value_machine.providers.prices import alpaca
    from value_machine.providers.prices.pit import Bar, PriceError

    async def figi(cusips):
        return {"C1": "LYNX", "C2": "GCTS.WS", "C3": "SNEX", "C4": "SNEX", "C5": "BAD UNIT"}, None

    async def bars(symbol, start, end):
        assert (start, end) == (date(2026, 9, 20), date(2026, 9, 30))
        if symbol == "GCTS.WS":
            raise PriceError("Alpaca /v2/stocks/GCTS.WS/bars: HTTP 404")
        return [Bar(date(2026, 9, 29), 11.0, 1.0, 0.0), Bar(date(2026, 9, 30), 12.34 if symbol == "LYNX" else 64.64, 1.0, 0.0),
                Bar(date(2026, 10, 1), 999.0, 1.0, 0.0)]                  # after the report date: never used
    monkeypatch.setattr(openfigi, "tickers", figi)
    monkeypatch.setattr(alpaca, "fetch_bars", bars)
    closes, reason = await service._thirteen_f_market_closes(["C1", "C2", "C3", "C4", "C5"], date(2026, 9, 30))
    assert closes == {"C1": 12.34, "C3": 64.64, "C4": 64.64} and reason is None

    async def refused(symbol, start, end):
        raise alpaca.PriceAuthError("ALPACA_API_KEY / ALPACA_SECRET_KEY are not set")
    monkeypatch.setattr(alpaca, "fetch_bars", refused)
    assert await service._thirteen_f_market_closes(["C1"], date(2026, 9, 30)) == ({}, "alpaca_not_configured_or_refused")

    async def no_figi(cusips):
        return {}, "openfigi_http_429"
    monkeypatch.setattr(openfigi, "tickers", no_figi)
    assert await service._thirteen_f_market_closes(["C1"], date(2026, 9, 30)) == ({}, "openfigi_http_429")


def test_openfigi_ticker_is_the_single_distinct_one():
    from value_machine.providers import openfigi
    assert openfigi.ticker_of({"data": [{"ticker": "BRK/B"}, {"ticker": "BRK/B"}]}) == "BRK.B"
    assert openfigi.ticker_of({"data": [{"ticker": "AAA"}, {"ticker": "BBB"}]}) is None
    assert openfigi.ticker_of({"warning": "No identifier found."}) is None
    assert openfigi.ticker_of(None) is None
