# Margin of Safety

<!-- mcp-name: io.github.Loryo80/margin-of-safety-mcp -->

Verified fundamentals, valuation math and filing evidence for value investors: SEC, FRED and market data, point-in-time, every number traceable to its source. Research tool, no buy or sell signals.

> **Research tool. Not investment advice. No recommendation is produced. No buy or sell signals.**

`margin-of-safety-mcp` is a read-only [Model Context Protocol](https://modelcontextprotocol.io)
server (stdio). Python computes every number from SEC EDGAR filings, FRED series and prices
fetched from your own Alpaca account; the model you connect it to
reads them, quotes the filings and checks its quotes. The server calls no LLM, places no
orders and writes nothing outside its cache.

**Where things are.** This repository holds only the MCP server: `src/value_machine/mcp/`
(the tools), `src/value_machine/quant/` and `providers/` (the computations and data sources
it serves), `mcpb/` (the Claude Desktop extension manifest) and `tests/`. The methods were
developed and tested in a separate, private research project, which is not published. This
README is in English; code comments are in French. The Buffett grid served by the prompt
(`reference/buffett_grid.md`) keeps only short, sourced quotes.

## Tools

| Tool                | What it returns                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| ------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `vm_version`      | Server version, which credentials are configured (yes/no, never a value), cache directory.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| `vm_selftest`     | One live request per source: SEC and Alpaca when configured (otherwise reported as not configured, without a request); FRED is always probed, through its keyless public path when no key is set.                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| `vm_company`      | Identity of a US-listed issuer from SEC: CIK, name, SIC code, exchanges, fiscal year end and its most recent 10-K (null with a reason if none, e.g. a 20-F filer).                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| `vm_financials`   | SEC XBRL financials with Buffett metrics and red flags, point in time (nothing filed after `as_of` is read): 10 fiscal years by default (the audited depth; 11 are read for 10 ROIC values); up to 15, older years are not verified against printed 10-Ks. `latest_10q` (with `latest_10q_reason` when null) names the most recent 10-Q filed after the annual filing of the latest fiscal year returned, for a period after that fiscal year; it only signals that fresher unaudited figures exist, and every figure outside the separate `quarterly` block still comes from annual filings. That block gives the last 4 fiscal quarters known at `as_of` and their trailing-twelve-month sum for revenue, operating income, net income, operating cash flow, capex and diluted shares; each value states its method (`reported_3m`, `ytd_difference`, `fy_minus_9m`) and its filings, 10-Q figures are unaudited, and nothing in it feeds the metrics, the flags or `vm_valuation`. Null values carry a reason (`foreign_annual_filer`, `no_quarterly_data`, `not_computed` for the block; `not_reported`, `mixed_tags`, `tag_conflict`, `not_derivable_from_cumulative`, `incomplete_quarters`, `split_factor_unknown` per value); `share_count_jump` and `split_basis_unknown` mark share counts that a split may have moved. Each fiscal-year row also carries `dividends_paid` and `buybacks`, the cash-flow statement amounts as tagged (`null` with `dividends_paid_reason` / `buybacks_reason`: `not_reported` or `tag_conflict`; never 0 for an issuer that tags none; the XBRL tag can change between years). `capital_allocation` gives `payout_ratio` (dividends paid / net income) and `shareholder_return_to_fcf` ((dividends paid + buybacks) / (operating cash flow - capex)) per fiscal year, `null` with `missing_input` or `non_positive_denominator`. `trends` gives, over the fiscal years returned, for revenue, operating margin, ROIC and ROIC excluding cash, the median of the first half of the known years against the median of the last half, their difference, and the number of year-over-year declines out of the pairs compared (all `null` with `insufficient_years` under 4 known years), plus the revenue CAGR. These are descriptive figures: no threshold, no verdict. Each fiscal-year row also carries `total_assets`, `retained_earnings`, `gross_profit` (revenue minus cost of revenue from the same filing when no gross profit is tagged; `gross_profit_method` in detailed output) with `total_assets_reason`, `retained_earnings_reason` and `gross_profit_reason` in both forms and, in detailed output, `cost_of_revenue`. `scores` gives, per fiscal year, the Piotroski F components (nine criteria, each with `point`, `reason`, `value` and `prior_value`; `score` is `null` with `incomplete_components` unless all nine are known) and Altman Z'' (`x1` to `x4`), with the published reference cut-offs shown for reading only; not computed for financial issuers (`financial_issuer`). `prior_value` is the prior year's figure, except that `roa_positive` and `cfo_positive` have none (`null`) and `accrual` compares two figures of the same year: `value` is cash flow from operations / opening total assets and `prior_value` is the ROA of that year. Departures from the papers: net income as reported, total debt instead of long-term debt, share count instead of equity issuance, and the `ebit` field instead of Altman's EBIT.                                                                                                                                                                                                                                                                                                                                                                            |
| `vm_valuation`    | Point-in-time market cap, risk-free rate (DGS10), earnings power value, owner earnings and their yield, growth implied by the price (reverse DCF). Market cap comes from Alpaca (optional) or from one value you pass, `market_cap` or `price`, as of `as_of`; with `price`, market cap = price x diluted shares of the last 10-K, and the latest cover-page count filed on or before `as_of` (shown as `cover_shares`) is only a check; market cap is `null` with a reason if that count predates the last 10-K or is more than 120 days old, or if it moved 1.2x or more against the last 10-K (a split, even 6:5, 5:4 or 4:3; a share count change of 20% or more; or a bad cover value): then pass `market_cap`. The `graham` block gives Graham's ratios for the latest fiscal year (net cash, current ratio, net current asset value, P/E on the mean diluted EPS of the last 3 years, P/B, P/E x P/B), each `null` with a reason when it cannot be computed, next to Graham's published marks (1.5 and 22.5), shown for reading only and compared with nothing. `latest_10q` and `latest_10q_reason` are the same as in `vm_financials`. `capital_return` gives `dividend_yield`, `buyback_yield` and `shareholder_yield` (their sum): last fiscal year amounts / market cap (basis `last_fiscal_year`, not trailing twelve months), `null` with a reason when an input or the market cap is missing. `altman_z` gives the 1968 Altman Z at the given price (`x1` to `x5`) with `reference_lower` (1.81) and `reference_upper` (2.99), shown for reading only; the 1968 Z was fitted on manufacturers. |
| `vm_filings`      | Recent SEC filings of one issuer (newest first, at most 40), with 8-K item codes and document URLs.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| `vm_insiders`     | Form 4 insider transactions of one issuer, as filed, with a summary of open-market buys and sells.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| `vm_holdings_13f` | Holdings reported on Form 13F-HR by one institutional manager, and what changed versus the prior quarter.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `vm_macro`        | FRED macro dashboard (rates, inflation, employment): latest level, changes over 1w/1m/3m/1y, 5-year percentile.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| `vm_passages`     | Text of one section (Business, Risk Factors, MD&A) of the latest 10-K on or before `as_of`, or of the next DEF 14A proxy, in pages.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| `vm_check_quote`  | Checks that a quote appears verbatim in one section of the filing, after Unicode normalization; quotes under 40 characters or 6 words are refused.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |

Also served: the prompt `buffett_review` (an ordered review of one company: numbers, then
sources, then verified quotes, against the grid; no recommendation) and the resource
`vm://grid` (the frozen Buffett grid: the questions a review answers and the rules for citing
evidence).

Missing data is `null` with a reason, never `0`. The structured JSON result of each data
tool is bounded at 150,000 characters: above that, a concise form marked `truncated: true` is
returned, or the call fails and says how to ask for less.

## Credentials

Each user brings their own. Nothing is shared, and no credential value appears in a
response, a log, an error or a file.

| Variable                                  | Source | Without it                                                                                                                                                       |
| ----------------------------------------- | ------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `SEC_USER_AGENT` (your name and e-mail) | SEC    | SEC tools refuse with a message saying what to set                                                                                                               |
| `FRED_API_KEY`                          | FRED   | the public fredgraph CSV is read instead, chosen by configuration (never as a fallback after an error); `units` is `null`                                    |
| `ALPACA_API_KEY`, `ALPACA_SECRET_KEY` | Alpaca | pass `market_cap` or `price` to `vm_valuation`; otherwise prices and price-based valuation figures are `null` with a reason; fundamentals stay available |

Alpaca: use **paper-trading** API keys. They work for Alpaca's market-data API and cannot
place real orders. The server only calls the market-data endpoint
(`data.alpaca.markets`: daily bars and corporate actions) and never places orders.

Optional: `VALUE_MACHINE_CACHE` sets the cache directory (default: the system user cache,
e.g. `%LOCALAPPDATA%\margin-of-safety-mcp\Cache`, `~/.cache/margin-of-safety-mcp`,
`~/Library/Caches/margin-of-safety-mcp`). `VM_ALLOW_LICENSED_SERIES=1` serves the licensed FRED
series (ICE BofA credit spreads, SOFR); set it only after checking their terms (see `NOTICE`).
`VM_LOG_LEVEL` sets the server log level (default `WARNING`; the log goes to stderr, with
known credential values masked).

The cache only holds downloaded public data (SEC, FRED, prices). It can be deleted at any
time while the server is stopped; it is refilled on the next calls.

## Installation

Requires [uv](https://docs.astral.sh/uv/) and Python 3.11 or later.

Run from PyPI (the server speaks MCP over stdio; an MCP client starts it for you):

```
uvx margin-of-safety-mcp
```

To pin a release: `uvx margin-of-safety-mcp@0.1.8`. From the latest commit on GitHub instead:
`uvx --from git+https://github.com/Loryo80/margin-of-safety-mcp margin-of-safety-mcp`.

First start: `uvx` downloads and installs the package, which can take longer than the time
an MCP client waits for a server to connect (30 s in Claude Code). Install it once before
adding it to a client:

```
uvx margin-of-safety-mcp --version
```

If the client still reports a connection timeout on the first start, restart it: the
package is then installed and the server connects. In Claude Code you can also raise the
wait with the `MCP_TIMEOUT` environment variable (milliseconds), e.g. `MCP_TIMEOUT=60000`.

### Claude Code

```
claude mcp add margin-of-safety -e SEC_USER_AGENT="Your Name your-email@example.org" -e FRED_API_KEY=... -e ALPACA_API_KEY=... -e ALPACA_SECRET_KEY=... -- uvx margin-of-safety-mcp
```

Replace each `...` with your own value, or drop the `-e` pairs you do not have (only
`SEC_USER_AGENT` is required). Replace `Your Name your-email@example.org` with your real name
and e-mail address (SEC fair-access policy): the example address is refused as a placeholder. For a project-level setup, copy `.mcp.json.example` to
`.mcp.json`: it reads the four values from your environment and stores none.

### Claude Desktop (extension, recommended)

No configuration file to edit and no key in plain text.

1. **Download** `margin-of-safety-mcp-<version>.mcpb` from the latest
   [Release](https://github.com/Loryo80/margin-of-safety-mcp/releases/latest).
2. **Install**: double-click the file, or in Claude Desktop open Settings > Extensions >
   Advanced settings > Install Extension, and choose it. Claude Desktop warns that the
   extension is not signed and not verified by Anthropic: accept to continue.
3. **Fill in the form** Claude Desktop shows:
   - *SEC User-Agent* (required): your real name, a space, then your real e-mail address
     (SEC fair-access policy; placeholder addresses such as `example.org` are refused).
   - *FRED API key* (optional): without it, the public fredgraph CSV is read.
   - *Alpaca API key ID* and *Alpaca API secret key* (optional, paper-trading keys suffice):
     without them, pass `market_cap` or `price` to `vm_valuation`.

   Claude Desktop stores the keys in the system keychain (Credential Manager on Windows,
   Keychain on macOS). Leave a field empty to go without that source. To change a value
   later: Settings > Extensions > Margin of Safety > Configure.
4. **Check** in a new conversation: ask "Run `vm_version`" (it shows the version and which
   credentials are set, never their values), then "Run `vm_selftest`" (one live request per
   source).

The first start installs Python and the dependencies (the extension is a `uv` bundle), which
can take a minute. If Claude Desktop reports that `uv` cannot be found, install
[uv](https://docs.astral.sh/uv/) and restart Claude Desktop.

**Update**: download the newer `.mcpb` and open it; it replaces the installed version and keeps
your settings (re-enter them if asked). `vm_version` then shows the new version.

**Remove**: Settings > Extensions > Margin of Safety > Uninstall. The cache folder
(`%LOCALAPPDATA%\margin-of-safety-mcp\Cache` on Windows) can then be deleted.

### Claude Desktop (manual configuration)

Add this block to `claude_desktop_config.json` (Settings > Developer > Edit Config;
`%APPDATA%\Claude\` on Windows, `~/Library/Application Support/Claude/` on macOS), then
restart Claude Desktop:

```json
{
  "mcpServers": {
    "margin-of-safety": {
      "command": "uvx",
      "args": ["margin-of-safety-mcp"],
      "env": {
        "SEC_USER_AGENT": "Your Name your-email@example.org",
        "FRED_API_KEY": "...",
        "ALPACA_API_KEY": "...",
        "ALPACA_SECRET_KEY": "..."
      }
    }
  }
}
```

Replace `Your Name your-email@example.org` with your real name and e-mail (the example is
refused), and remove the `env` lines you do not use. Windows: if Claude Desktop cannot find `uvx`, give
its full path as `command`, e.g. `"C:\\Users\\<you>\\.local\\bin\\uvx.exe"` (run
`where uvx` to find it).

The first data call for a company fills the cache, so it can be slow; later calls are
faster.

## Example calls

Plain-language requests you can type in Claude once the server is connected:

- "Run the `buffett_review` prompt for KO." (in Claude Code: `/mcp__margin-of-safety__buffett_review KO`)
- "Show Apple's last 10 fiscal years of financials with ROIC and red flags."
- "Value MSFT with `vm_valuation`, passing `market_cap` = the market cap in USD you looked up for today."
- "List insider open-market buys and sells at Costco over the last 12 months."
- "Does this sentence appear verbatim in the Risk Factors of NVIDIA's latest 10-K? ..."

## Limits

- US GAAP issuers only, from SEC XBRL data. Foreign issuers filing a 20-F in US GAAP are
  read (e.g. STMicroelectronics); IFRS filers (e.g. TSMC) are refused with a reason.
- Annual filings only (10-K, and 20-F in US GAAP) for financials; no quarterly (10-Q)
  figures. Text passages come from 10-Ks only (no 20-F passages).
- No performance is claimed. Pre-registered backtests run in the private research project
  (owner-earnings yield on current S&P 500 members; Graham and owner-earnings signals on small
  and mid caps outside the S&P 500; one-year cohorts 2016-2025) did not find the hypothesised
  edge. Both universes were built from current listings, so survivorship bias was present.
- A 13F is up to about 4.5 months old when filed; Form 4 and 13F rows are shown as filed.
- Banks, insurers and real estate (SIC 6000-6799) are outside the valuation model: figures
  are returned with `warnings: ["financial_sector_out_of_model"]` in `vm_financials` and
  `vm_valuation`.
- With `price`, a stock split between the cover-page filing that gives the share count (at
  most 120 days old) and `as_of` cannot be detected without prices; check `shares_filed`, or
  pass `market_cap`.
- Multi-class issuers (e.g. GOOGL/GOOG): the diluted share count covers all classes, and the
  requested ticker's price is applied to all of them, so GOOGL and GOOG give slightly
  different market caps. In `price` mode, SEC gives no per-class cover-page count, so the
  split check cannot run: the result carries `share_count_unchecked`. For an exact figure,
  pass `market_cap`.

## Repository

Run from a clone (development):

```
uv sync
uv run margin-of-safety-mcp --version
uv run --no-sync pytest
```

Other files: `CHANGELOG.md` (versions), `NOTICE` (data sources and their terms),
`server.json` (MCP registry entry), `.mcp.json.example` (project-level Claude Code setup).

## License

MIT (see `LICENSE`). Data sources keep their own terms: see `NOTICE`.
