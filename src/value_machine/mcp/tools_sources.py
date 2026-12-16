"""Outils sources : depots SEC, transactions d'inities (Form 4), portefeuilles 13F, macro FRED.

Outils minces : bornes validees ici (-> ``INVALID_PARAMS``), puis appel du service existant
(``providers/sec_edgar/service``, ``providers/fred/service``) dont la reponse est rendue telle
quelle, bornee par ``fit``.

``vm_macro`` porte la garde des droits d'un serveur public : seules les series de
``PUBLIC_GROUPS`` sont servies par defaut. Les series ICE BofA (groupe ``credit``) et SOFR sont
sous licence de leur editeur ; elles ne sont servies que si l'operateur pose
``VM_ALLOW_LICENSED_SERIES=1``.
"""
from __future__ import annotations

import os
from typing import Annotated, Any

from mcp.server import MCPServer
from pydantic import Field

from value_machine.mcp.errors import envelope, to_tool_error, tool_errors
from value_machine.mcp.params import (
    Page,
    ResponseFormat,
    Ticker,
    page_number,
    read_only,
)
from value_machine.mcp.params import invalid as _invalid
from value_machine.mcp.params import response_format as _response_format
from value_machine.mcp.serialize import compact_json, fit, to_jsonable
from value_machine.providers.fred import service as fred
from value_machine.providers.sec_edgar import service

FILINGS_LIMIT = 40
FILINGS_MONTHS = (1, 60)
INSIDER_MONTHS = (1, 24)
THIRTEEN_F_QUARTERS = (1, 8)

# Ordre = ordre des groupes dans la reponse.
PUBLIC_GROUPS: tuple[str, ...] = ("rates", "inflation", "employment")
LICENSED_GROUPS: frozenset[str] = frozenset({"credit"})
LICENSED_SERIES: frozenset[str] = frozenset(
    {"SOFR", *(e["id"] for g in LICENSED_GROUPS for e in fred.SERIES_GROUPS[g])})
LICENSED_ENV = "VM_ALLOW_LICENSED_SERIES"
LICENSE_MESSAGE = (
    "The credit group (ICE BofA option-adjusted spreads) and SOFR are licensed by their "
    "publishers and are not redistributed by default. The server operator may enable them "
    f"by setting {LICENSED_ENV}=1 after checking the license terms."
)
# Levier propre a chaque outil quand la reponse depasse MAX_RESPONSE_CHARS (voir ``fit``).
HINT_FILINGS = "ask for fewer months, specific forms, or the concise format."
HINT_INSIDERS = "ask for fewer months, open_market_only, or the concise format."
HINT_HOLDINGS = "ask for fewer quarters, a higher min_value_usd, or the concise format."
HINT_MACRO = "ask for fewer groups."


# ------------------------------------------------------------------ parametres

def _bounded(name: str, value: float, bounds: tuple[int, int]) -> float:
    low, high = bounds
    if not low <= value <= high:  # NaN echoue aussi
        raise _invalid(f"{name} must be between {low} and {high}, got {value}.")
    return value


def licensed_allowed() -> bool:
    return os.environ.get(LICENSED_ENV) == "1"


def _macro_groups(groups: list[str] | None) -> list[str]:
    requested = [g.strip().lower() for g in (groups or PUBLIC_GROUPS) if g and g.strip()]
    if not requested:
        requested = list(PUBLIC_GROUPS)
    unknown = sorted(set(requested) - set(fred.SERIES_GROUPS))
    if unknown:
        raise _invalid(f"unknown group(s) {unknown}; expected any of {sorted(fred.SERIES_GROUPS)}.")
    licensed = sorted(set(requested) & LICENSED_GROUPS)
    if licensed and not licensed_allowed():
        raise to_tool_error(envelope("LICENSED_SERIES_DISABLED",
                                     f"group(s) {licensed} refused: {LICENSE_MESSAGE}"))
    return list(dict.fromkeys(requested))


def _drop_licensed_series(snapshot: dict[str, Any]) -> dict[str, Any]:
    """``snapshot`` sans aucune ligne de serie sous licence (ni dans les listes recapitulatives)."""
    out = dict(snapshot)
    out["groups"] = {g: [row for row in rows if row.get("series_id") not in LICENSED_SERIES]
                     for g, rows in (snapshot.get("groups") or {}).items()}
    failed = [s for s in snapshot.get("series_failed") or [] if s not in LICENSED_SERIES]
    out["series_failed"], out["series_failed_count"] = failed, len(failed)
    if "metadata_degraded" in snapshot:
        degraded = [s for s in snapshot["metadata_degraded"] if s not in LICENSED_SERIES]
        if degraded:
            out["metadata_degraded"] = degraded
        else:
            out.pop("metadata_degraded", None)
            out.pop("metadata_degraded_note", None)
    return out


# ------------------------------------------------------------------ outils

def register_sources(server: MCPServer) -> None:
    """Outils sources : vm_filings, vm_insiders, vm_holdings_13f, vm_macro."""

    @server.tool(**read_only("Recent SEC filings"))
    @tool_errors
    @compact_json
    async def vm_filings(
            ticker: Ticker,
            forms: Annotated[list[str] | None, Field(
                description='Exact SEC form names, e.g. ["10-K", "8-K"]. Default: all.')] = None,
            months: Annotated[float, Field(description="Months back from today, 1 to 60.")] = 12,
            response_format: ResponseFormat = "concise",
            page: Page = 1,
    ) -> dict[str, Any]:
        """Recent SEC filings of one issuer (newest first, 40 per page), with 8-K item codes
        and document URLs. forms: exact SEC form strings, e.g. ["10-K", "8-K"] (all if omitted).
        months: 1..60. concise drops descriptions; detailed keeps them. page: >= 1,
        pages gives the count; a page past the last is empty with reason page_out_of_range.
        truncated is true when matched filings are on other pages. older_filings_available: SEC's
        recent-filings list may stop before the window does, whatever the page. A filing
        accepted between two calls shifts the pages."""
        m, p = _bounded("months", months, FILINGS_MONTHS), page_number(page)
        fmt = _response_format(response_format)
        return fit(to_jsonable(await service.filings(
            ticker, forms, m, limit=FILINGS_LIMIT, response_format=fmt, page=p)), hint=HINT_FILINGS)

    @server.tool(**read_only("Insider transactions (Form 4)"))
    @tool_errors
    @compact_json
    async def vm_insiders(
            ticker: Ticker,
            months: Annotated[float, Field(description="Months back from today, 1 to 24.")] = 12,
            open_market_only: Annotated[bool, Field(
                description="Show only open-market buys and sells; the summary still covers every row read.")] = False,
            response_format: ResponseFormat = "concise",
            page: Page = 1,
            max_filings: Annotated[int, Field(
                description="Form 4 filings to read, 1 to 120 (default 40): more covers a longer window, slower.")] = 40,
    ) -> dict[str, Any]:
        """Form 4 insider transactions of one issuer, as filed, with a summary computed over
        every row read (open-market buys and sells, distinct buyers, dollar totals).
        months: 1..24. open_market_only filters the rows shown, not the summary.
        concise: 25 rows per page; detailed: 100, plus holdings lines. page: >= 1, pages gives the
        count; a page past the last is empty with reason page_out_of_range. Pages cover the rows
        READ (the max_filings most recent Form 4, 40 by default, 120 at most), and the summary is the same on every page;
        holdings lines are not paged: each page repeats them all. A Form 4 filed between two
        calls, or unreadable in only one of them, shifts the pages: if filings_matched or
        unreadable_filings differ, start again at page 1.
        covered_since: null when the whole window was read; else the filing date from which it
        was (the read cap, or the end of SEC's recent-filings page when older pages exist);
        that day itself may be only partly covered.
        summary.coverage repeats the bounds next to the totals: {covered_since, filings_matched,
        filings_examined, complete}; complete is true only when covered_since is null, the
        read was not truncated and every filing was readable (unreadable_filings is empty), so
        the summary totals then describe the whole window.
        summary.basis: only open-market P and S rows of the NON-DERIVATIVE table count (grants,
        exercises, tax withholding and derivative-table rows are excluded). Three further
        exclusions are reported with their DOLLARS: exercise-and-sell rows (an S matched to a
        same-accession exercise: compensation converted, not a decision to reduce); rows whose
        reporting person has no director/officer/10%-owner role (UNATTRIBUTED, never assumed to
        be insiders); rows on a security other than the dominant one (a Form 4 filed by an issuer
        as holder of ANOTHER company)."""
        m, p = _bounded("months", months, INSIDER_MONTHS), page_number(page)
        fmt = _response_format(response_format)
        return fit(to_jsonable(await service.insider_transactions(
            ticker, months=m, open_market_only=open_market_only, response_format=fmt, page=p,
            max_filings=int(_bounded("max_filings", max_filings, (1, 120))))),
            hint=HINT_INSIDERS)

    @server.tool(**read_only("Manager holdings (13F)"))
    @tool_errors
    @compact_json
    async def vm_holdings_13f(
            cik: Annotated[str, Field(
                description="SEC CIK of the manager, not a ticker, e.g. 1067983 (Berkshire Hathaway).")],
            quarters: Annotated[int, Field(description="Number of quarters, 1 to 8.")] = 2,
            min_value_usd: Annotated[float, Field(description="Hide positions below this value in USD.")] = 0,
            response_format: ResponseFormat = "concise",
    ) -> dict[str, Any]:
        """Holdings reported on Form 13F-HR by one institutional manager (by its CIK, e.g.
        1067983), one row per security, and what changed versus the prior quarter.
        quarters: 1..8. min_value_usd >= 0 filters the rows shown, including the lists of changes
        (new_positions, exited_positions, increased, reduced; changes.min_value_usd echoes it
        when set): the comparison is made on all positions first, a row with no value is kept,
        and changes.counts still counts every change. truncated_lists.*.total counts the rows
        left after min_value_usd, while counts counts all changes. concise: 20 rows per list.
        Stock splits between the two report dates (factor read from Alpaca raw and split-adjusted closes): shares_before is
        multiplied by split_factor before comparing (the filed count is shares_before_reported), the row carries flags
        ["split"] and changes.splits lists every split line, traded or not; a difference under one share per filed row is
        unchanged. When the factor cannot be read (no Alpaca key, no close), a share ratio near 1.5 or 2/3 at roughly stable
        value is flagged split_suspected and listed in changes.split_suspected instead of increased or reduced; other ratios,
        2-for-1 included, then count as trades. split_unchecked: a listed split whose closes could not be read.
        thirteen_f_split_check_unavailable: the split listing could not be read. Not seen: a split with a CUSIP change
        (shown as an exit and a new position), a split absent from Alpaca.
        A 13F is up to ~4.5 months old when filed. Amendments (13F-HR/A) are merged into
        their quarter: a restatement replaces it, new holdings are added; filings lists
        every document used. changes compares the two most recent quarters. value_units (per
        period and per filing): dollars; thousands_by_date (filed before 2023-01-03);
        thousands_detected (median value per share under 1 USD on 5+ share lines, confirmed by
        the closes at the report date: values x 1000, warning thirteen_f_thousands_detected); or
        dollars_unconfirmed (that median, but the closes could not confirm the unit: values left
        as filed, maybe 1000x too small, warning thirteen_f_units_unconfirmed). A checked filing
        carries unit_check (verdict, median_ratio of value per share to close, priced, reason)."""
        q = int(_bounded("quarters", quarters, THIRTEEN_F_QUARTERS))
        if not min_value_usd >= 0:
            raise _invalid(f"min_value_usd must be >= 0, got {min_value_usd}.")
        fmt = _response_format(response_format)
        return fit(to_jsonable(await service.institution_holdings(
            cik, quarters=q, min_value_usd=min_value_usd, response_format=fmt)),
            hint=HINT_HOLDINGS)

    @server.tool(**read_only("Macro dashboard (FRED)"))
    @tool_errors
    @compact_json
    async def vm_macro(
            groups: Annotated[list[str] | None, Field(
                description="Any of rates, inflation, employment. Default: all three.")] = None,
    ) -> dict[str, Any]:
        """FRED macro dashboard: for each series, latest level, changes over 1w/1m/3m/1y with
        the dates actually compared, and its percentile over 5 years. groups: any of
        rates, inflation, employment; groups empty or omitted = the three public groups
        (rates, inflation, employment). The credit group and SOFR are
        licensed series, served only if the operator set VM_ALLOW_LICENSED_SERIES=1.
        Each change gives actual_span_days (days between the dates actually compared) and
        span_mismatch: true when the dates actually compared are more than 7 days off the
        requested window (e.g. a "1y" change spanning 395 days).
        No as_of: FRED serves revised data, so these figures are not point in time.
        Reports the series; it does not call the regime."""
        requested = _macro_groups(groups)
        snapshot = to_jsonable(await fred.snapshot(requested))
        if not licensed_allowed():
            snapshot = _drop_licensed_series(snapshot)
        return fit(snapshot, hint=HINT_MACRO)
