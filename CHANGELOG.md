# Changelog

All notable changes to this project are listed here. Versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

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
