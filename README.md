# Margin of Safety

<!-- mcp-name: io.github.Loryo80/margin-of-safety-mcp -->

Verified fundamentals, valuation math and filing evidence for value investors: SEC, FRED and market data, point-in-time, every number traceable to its source. Research tool, no buy or sell signals.

> **Research tool. Not investment advice. No recommendation is produced. No buy or sell signals.**

`margin-of-safety-mcp` is a read-only [Model Context Protocol](https://modelcontextprotocol.io)
server (stdio). Python computes every number from SEC EDGAR filings, FRED series and prices
fetched from your own Alpaca account; the model you connect it to
reads them, quotes the filings and checks its quotes. The server calls no LLM, places no
orders and writes nothing outside its cache.

**Where things are.** The server is in `src/value_machine/mcp/`; the computations it serves
are in `src/value_machine/quant/` and `providers/`. The rest of the repository is the
research lab the methods came from: `docs/` (pre-registered hypotheses in
`docs/REGISTER.md`, method, research notes) and `reports/` (frozen outputs of the
hypothesis tests, including raw LLM outputs kept for traceability). You do not need them to
use the server. This README is in English; the internal documentation (`CLAUDE.md`,
`docs/`, code comments) is in French. The research notes that quote Berkshire Hathaway's
shareholder letters at length are not published (the letters are copyrighted); the Buffett
grid (`reference/buffett_grid.md`) keeps only short, sourced quotes.

## Tools

| Tool                | What it returns                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| ------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `vm_version`      | Server version, which credentials are configured (yes/no, never a value), cache directory.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| `vm_selftest`     | One live request per source: SEC and Alpaca when configured (otherwise reported as not configured, without a request); FRED is always probed, through its keyless public path when no key is set.                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| `vm_company`      | Identity of a US-listed issuer from SEC: CIK, name, SIC code, exchanges, fiscal year end and its most recent 10-K (null with a reason if none, e.g. a 20-F filer).                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| `vm_financials`   | SEC XBRL financials with Buffett metrics and red flags, point in time (nothing filed after `as_of` is read): 10 fiscal years by default (the audited depth; 11 are read for 10 ROIC values); up to 15, older years are not verified against printed 10-Ks.                                                                                                                                                                                                                                                                                                                                                                            |
| `vm_valuation`    | Point-in-time market cap, risk-free rate (DGS10), earnings power value, owner earnings and their yield, growth implied by the price (reverse DCF). Market cap comes from Alpaca (optional) or from one value you pass, `market_cap` or `price`, as of `as_of`; with `price`, market cap = price x diluted shares of the last 10-K, and the latest cover-page count filed on or before `as_of` (shown as `cover_shares`) is only a check; market cap is `null` with a reason if that count predates the last 10-K or is more than 120 days old, or if it moved 1.2x or more against the last 10-K (a split, even 6:5, 5:4 or 4:3; a share count change of 20% or more; or a bad cover value): then pass `market_cap`. |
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

Run from GitHub (the server speaks MCP over stdio; an MCP client starts it for you):

```
uvx --from git+https://github.com/Loryo80/margin-of-safety-mcp margin-of-safety-mcp
```

To pin a release, add its tag: `git+https://github.com/Loryo80/margin-of-safety-mcp@v0.1.4`.

First start: `uvx` downloads and installs the package, which can take longer than the time
an MCP client waits for a server to connect (30 s in Claude Code). Install it once before
adding it to a client:

```
uvx --from git+https://github.com/Loryo80/margin-of-safety-mcp margin-of-safety-mcp --version
```

If the client still reports a connection timeout on the first start, restart it: the
package is then installed and the server connects. In Claude Code you can also raise the
wait with the `MCP_TIMEOUT` environment variable (milliseconds), e.g. `MCP_TIMEOUT=60000`.

### Claude Code

```
claude mcp add margin-of-safety -e SEC_USER_AGENT="Your Name your-email@example.org" -e FRED_API_KEY=... -e ALPACA_API_KEY=... -e ALPACA_SECRET_KEY=... -- uvx --from git+https://github.com/Loryo80/margin-of-safety-mcp margin-of-safety-mcp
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
      "args": [
        "--from",
        "git+https://github.com/Loryo80/margin-of-safety-mcp",
        "margin-of-safety-mcp"
      ],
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
- No performance is claimed. The pre-registered backtests recorded in `docs/REGISTER.md` (H3:
  owner-earnings yield on current S&P 500 members; H4: Graham and owner-earnings signals on
  small and mid caps outside the S&P 500; one-year cohorts 2016-2025) did not find the
  hypothesised edge: both are recorded as not met. In H4 the owner-earnings signal had a
  positive mean rank correlation with one-year returns, but not significant after the
  multiple-comparison correction, and it did not significantly beat the earnings-yield or book-to-market
  references. Both universes are built from current listings, so survivorship bias is
  present.
- A 13F is up to about 4.5 months old when filed; Form 4 and 13F rows are shown as filed.
- Banks, insurers and real estate (SIC 6000-6799) are outside the valuation model: figures
  are returned with `warnings: ["financial_sector_out_of_model"]` in `vm_financials` and
  `vm_valuation`.
- With `price`, a stock split between the cover-page filing that gives the share count (at
  most 120 days old) and `as_of` cannot be detected without prices; check `shares_filed`, or
  pass `market_cap`.
- Multi-class issuers (e.g. GOOGL, BRK-B): SEC company facts carry no per-class share counts,
  so `price` usually returns a `null` market cap with a reason; pass `market_cap`. If an
  issuer tags only one class's count without a class label, `price` can understate the market
  cap: for multi-class issuers, always pass `market_cap`.

## Repository

The package also ships `vm`, the research command line used to build and test the methods
(see `src/value_machine/README.md`). The research register (`docs/REGISTER.md`) stays in
the repository as evidence of method; the server does not read it. `.claude/agents/` holds
the Claude Code subagents ("seats") used by those research hypotheses to extract quotes from
10-K texts; the MCP server never loads or calls them, and calls no LLM.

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
