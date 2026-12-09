# Changelog

All notable changes to this project are listed here. Versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.4] - 2026-12-09

Published on PyPI: `uvx margin-of-safety-mcp`.

### Changed
- `vm_valuation` price mode: when SEC gives no usable cover-page share count (none filed, or
  one value per share class, as for GOOGL/GOOG), the market cap is now computed as price x
  diluted shares of the last 10-K, with warning `share_count_unchecked` (freshness and split
  checks not run). It used to be null with `missing_shares`, which now means only that the
  10-K has no diluted share count.
- `vm_valuation` for banks, insurers and real estate (SIC 6000-6799): `epv` is null with reason
  `financial_sector_out_of_model`, so `margin_of_safety` is null too.
- `vm_valuation` warnings now include `capex_surge` when that red flag is raised for the latest
  fiscal year (same threshold as in `vm_financials`).

### Documentation
- `vm_financials` explains each `debt_method` value; `vm_valuation` explains why GOOGL and GOOG
  give slightly different market caps (one class's price applied to all classes).

## [0.1.3] - 2026-12-09

Not released on its own (no `v0.1.3` tag): these changes ship in 0.1.4.

### Fixed
- Alpaca prices: between midnight and about 6 a.m. Paris time, `vm_selftest` and `vm_valuation`
  in Alpaca mode (without `as_of`) failed with "subscription does not permit querying recent SIP
  data". "Today" for Alpaca is now the New York date (UTC-5 all year, minus a 20-minute margin)
  instead of the computer's local date. Only closed sessions are still read; at night the latest
  close used can be the one before yesterday until New York's day has ended.

## [0.1.2] - 2026-12-09

Fixes from a stress test of 0.1.1. Two changes break existing readers of the output (see
Changed).

### Fixed

- Owner earnings and maintenance CapEx now always use up to 10 fiscal years of history,
  whatever `years` is, as documented (median over up to 10 years). Before, a small `years`
  shortened the history and changed the result. `capex_surge` also sees 10 prior years, so its
  value can differ from 0.1.1 even with default arguments.
- `vm_valuation` in price mode multiplies the price by the diluted shares of the last 10-K, as
  documented. The cover page share count is only a freshness and stock split check.
- `vm_holdings_13f`: 13F amendments are merged into their quarter (restatement or new
  holdings), and `changes` compares complete quarters only.
- A future `as_of` is refused (INVALID_PARAMS) before any network call.
- `vm_check_quote` strips wrapping quotation marks before the check; the minimum length and
  word count still apply to the stripped text.
- `vm_passages` reads older SEC index pages when the 10-K is not on the recent page, and its
  "no 10-K" message is in English.
- `vm_insiders`: the truncation note no longer names a parameter that does not exist, and
  `covered_since` tells how far back the filings read go.
- `vm_financials`: the "no annual revenue" error gives the date of the first XBRL filing of
  the company.
- `vm_passages` cuts pages at a word boundary instead of in the middle of a word.
- Claude Desktop extension: the `mcpb` CLI used to pack is pinned (2.1.2); a credential is
  treated as a placeholder only in the full `${...}` form; a raw placeholder in the
  environment no longer blocks reading the FRED key from `.env`.
- A raw `${...}` placeholder in `SEC_USER_AGENT`, `ALPACA_API_KEY` or `ALPACA_SECRET_KEY` no
  longer blocks the value in `.env` either (all credentials, not only the FRED key).
- `vm_financials` and `vm_valuation`: conflicting XBRL values in an early fiscal year read
  only for the CapEx median no longer fail the call; only the opening year is then used, and
  the new `history_note` says so (null otherwise).
- `vm_valuation` price mode: the split check now refuses a cover-page share count 1.2x or
  more away from the last 10-K's diluted count (was 1.5x), so a 6:5, 5:4 or 4:3 split since
  that 10-K no longer gives an understated market cap; a real share count change of 20% or
  more also returns `possible_split_use_market_cap`: pass `market_cap`.
- `vm_insiders`: `covered_since` is also set when SEC's recent-filings page ends inside the
  requested window (older pages exist); the boundary day may be only partly covered.
- `vm_passages`: the "no 10-K" message names a date window only when older SEC index pages
  were read; otherwise it says "on or before" the date.
- Debt components: the zero non-current debt proven by the filing's instance is labelled
  `none_reported_instance` instead of `LongTermDebtNoncurrent` (no such fact was tagged).

### Changed

- Breaking: `vm_holdings_13f` `changes.comparing` is renamed `changes.compared`.
- Breaking: `vm_valuation` `shares` and `shares_filed` are now always the diluted count of the
  last 10-K. In price mode they used to be the cover page count, which is now in
  `cover_shares` and `cover_shares_filed`.
- New `vm_valuation` fields: `shares_basis`, `cover_shares`, `cover_shares_filed`,
  `implied_price` (market cap over the diluted shares of the last 10-K, so it differs from the
  quoted price after a split) with the warning `implied_price_below_listing_minimum` when it is
  under 1 USD on NYSE or Nasdaq; the warning applies only to a market cap or price you give,
  never to Alpaca prices. `rf_rule`
  and `rf_floor_applied` (the risk-free rate is max(DGS10, 4%)).
- `vm_financials`: debt exposes its `components` (detailed) and `debt_components` /
  `debt_method` (concise); new `years_requested`, `years_returned` and `years_note` (when fewer
  years exist than requested).
- `vm_holdings_13f`: each period lists its `filings` (original and amendments) and an
  `amendments_note`.
- `vm_insiders`: new `covered_since`.
- `vm_financials` and `vm_valuation`: new `history_note`.
- `vm_macro`: new `span_mismatch` when the real span of a change differs by more than 7 days
  from the requested one.
- Lease commitments: a longer detail text; when a zero comes from a fiscal year that may
  predate ASC 842, the detail text ends with `pre_asc842_possible: ...` (a text suffix, not a
  separate field).
- Docstrings of `vm_holdings_13f`, `vm_macro` and `vm_passages` corrected (default groups,
  FRED data not point in time, proxy filed on or before `as_of`).

## [0.1.1] - 2026-12-08

### Changed

- SEC requests are retried longer on server errors (HTTP 5xx, timeouts): 5 attempts with
  waits of 2, 4, 8 and 16 seconds (30 s in all) instead of 3 attempts over 3 seconds, so a
  passing HTTP 504 from SEC (seen on the company facts endpoint) no longer fails the call.
  `SEC_EDGAR_MAX_RETRIES` still overrides the number of attempts.

## [0.1.0] - 2026-12-08

First public release (matches `pyproject.toml` and `server.json`).

### Added

- `margin-of-safety-mcp`: read-only MCP server (stdio) with 11 tools: `vm_version`,
  `vm_selftest`, `vm_company`, `vm_financials`, `vm_valuation`, `vm_filings`, `vm_insiders`,
  `vm_holdings_13f`, `vm_macro`, `vm_passages`, `vm_check_quote`.
- Claude Desktop extension (`.mcpb`, uv bundle), attached to the GitHub Release: one-click
  install with a form for `SEC_USER_AGENT` and the optional FRED and Alpaca keys (stored by
  Claude Desktop in the system keychain). Built by `scripts/build_mcpb.py` from
  `mcpb/manifest.json`; a credential left as an unsubstituted `${...}` placeholder is treated
  as not set.
- `vm_valuation` accepts `market_cap` or `price` instead of Alpaca prices (split guard on the
  share count); `vm_financials` and `vm_valuation` warn on financial-sector issuers (SIC 6000-6799).
- Prompt `buffett_review` and resource `vm://grid` (frozen Buffett grid).
- Per-call credentials (`SEC_USER_AGENT`, `FRED_API_KEY`, `ALPACA_API_KEY`,
  `ALPACA_SECRET_KEY`); no credential value in any response, log or error (the server log
  masks known values and keeps `httpx`/`httpcore` at WARNING, even with `VM_LOG_LEVEL=DEBUG`).
- `vm_valuation` tells missing Alpaca keys (`missing_price_credentials`) from configured keys
  that Alpaca refused (`price_credentials_refused`).
- Default cache in the system user cache directory when `VALUE_MACHINE_CACHE` is not set.
- `LICENSE` (MIT), `NOTICE` (data sources and their terms), this changelog, and a guard
  (`scripts/public_guard.py`) against personal paths, real e-mail addresses and old project
  names in published files.
