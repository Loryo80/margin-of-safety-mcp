# Margin of Safety

<!-- mcp-name: io.github.Loryo80/margin-of-safety-mcp -->

Fundamentals your AI cannot make up. An MCP server that gives Claude (or any MCP client)
financials, valuation math and filing text computed from SEC EDGAR, FRED and market data:
point in time, and every number traceable to the filing it came from.

> Research tool. Not investment advice: no recommendation, no buy or sell signals.

## Why use it

Ask a language model for a company's return on capital over ten years and it will answer,
whether or not it knows. This server removes the guessing:

- **Computed, not generated.** Python reads the XBRL facts in SEC filings and does the
  arithmetic. The model only reads the result. The server itself calls no LLM.
- **Traceable.** Each figure carries the filing it came from: form, filing date, accession
  number. You can open the 10-K and find it.
- **Point in time.** Pass `as_of` and nothing filed after that date is read. You see a
  company as an investor could have seen it then, without hindsight.
- **Quotes are checked.** The model can read 10-K sections and `vm_check_quote` confirms that
  a quote appears verbatim in the filing.
- **Gaps stay visible.** Missing data is `null` with a reason, never a silent `0`.

## What you can do with it

| Question | What the server gives |
| --- | --- |
| Is this a good business? | 10 years of revenue, margins, ROIC, free cash flow and owner earnings, red flags (dilution, debt payback, capex surge), and the `buffett_review` prompt that walks through them with sourced evidence. |
| Is this cheap, or a value trap? | Earnings power value, owner earnings yield, Graham ratios, and the signals of deterioration: 10-year trends, Piotroski F, Altman Z, Beneish M-score. |
| What growth does the price assume? | A reverse DCF: the growth rate the current market cap implies. |
| What did we know at the time? | Any analysis at a past date with `as_of`, without hindsight. |
| What are insiders and big managers doing? | Form 4 open-market buys and sells; 13F holdings of a manager and what changed last quarter. |
| What does the 10-K actually say? | The Business, Risk Factors and MD&A sections, and verbatim checks of the quotes drawn from them. |
| What is the macro backdrop? | Rates, inflation and employment from FRED, with changes and 5-year percentiles. |

## What an answer looks like

Microsoft, fiscal year ended 2026-06-30: values from one `vm_financials` call
(`response_format: "detailed"`), gathered from several blocks of the answer and trimmed:

```json
{
  "revenue": {"value": 331839000000, "form": "10-K", "filed": "2026-07-29",
              "accession": "0001193125-26-323660"},
  "roic_total": {"value": 0.2548, "reason": null},
  "flags": [
    {"name": "capex_surge", "status": "raised", "value": 3.02, "threshold": 1.5,
     "detail": "CapEx/revenue 34.9% vs median 11.6% over 10 prior years"}
  ],
  "piotroski": {"score": 6, "components_known": 9},
  "altman_z2": {"score": 4.593}
}
```

Each Piotroski criterion comes with the two values it compares, so the model can explain the score
instead of only quoting it. The same call with `as_of: "2019-01-01"` stops at fiscal 2018.

## Tools

| Tool | What it returns |
| --- | --- |
| `vm_version` | Server version, which credentials are configured (yes/no, never a value), cache directory. |
| `vm_selftest` | One live request per configured source (SEC, FRED, Alpaca). |
| `vm_guide` | The field-by-field specification of the tools: how each figure is built, what each method, null reason and warning means, what is not served. No network call. |
| `vm_company` | Issuer identity from SEC: CIK, name, SIC code, exchanges, fiscal year end, latest 10-K. |
| `vm_financials` | 10 fiscal years of SEC XBRL financials (up to 15), point in time, with Buffett metrics and red flags. Details below. |
| `vm_valuation` | Market cap, earnings power value, owner earnings yield, reverse DCF and Graham ratios, as of a date. Details below. |
| `vm_screen` | For 1 to 10 tickers, the eight F1 elimination conditions (true, false or unknown, with value and threshold) and the price figures; no overall verdict. |
| `vm_company_sheet` | For 1 to 25 tickers, the annual figures of `vm_financials` (yearly rows, Buffett metrics, flags, scores), kept per latest annual filing: read again only when a new annual filing (or server version) appears. Complete sheets in a JSON file. |
| `vm_prefilter` | For 1 to 500 tickers, a volume pre-filter on annual revenue read in the SEC Financial Statement Data Sets: pass, fail or unknown against your two thresholds. Not a quality verdict; unknown is never a reject. |
| `vm_filings` | Recent SEC filings of one issuer (40 per page), with 8-K item codes and document URLs. |
| `vm_insiders` | Form 4 insider transactions, as filed, with a summary of open-market buys and sells; `summary.coverage` says whether the whole window was read. |
| `vm_holdings_13f` | 13F-HR holdings of one institutional manager, and changes versus the prior quarter; a stock split between the two quarters is not counted as a trade (needs Alpaca). |
| `vm_macro` | FRED macro dashboard (rates, inflation, employment): level, changes over 1w/1m/3m/1y, 5-year percentile. |
| `vm_passages` | Text of one 10-K section (Business, Risk Factors, MD&A) or of the next DEF 14A proxy, in pages. |
| `vm_check_quote` | Checks that a quote appears verbatim in a filing section (at least 40 characters and 6 words). |

All tools are read-only and say so to the client. Their parameters:

| Tool | Required | Optional (default) |
| --- | --- | --- |
| `vm_version`, `vm_selftest` | none | none |
| `vm_guide` | none | `topic` (none: the list of topics) |
| `vm_company` | `ticker` | none |
| `vm_financials` | `ticker` | `years` 3 to 15 (10), `as_of` (today), `response_format` (`concise`), `sections` (all blocks) |
| `vm_valuation` | `ticker` | `as_of` (today), `market_cap` or `price` in USD (Alpaca price) |
| `vm_screen` | `tickers` (1 to 10) | `as_of` (today) |
| `vm_company_sheet` | `tickers` (1 to 25) | `as_of` (today), `years` 3 to 10 (5) |
| `vm_prefilter` | `tickers` (1 to 500) | `as_of` (today); `min_revenue_usd` and `min_growth_pct` have no default and must be given (INVALID_PARAMS otherwise) |
| `vm_filings` | `ticker` | `forms` (all), `months` 1 to 60 (12), `response_format` (`concise`), `page` (1) |
| `vm_insiders` | `ticker` | `months` 1 to 24 (12), `open_market_only` (false), `response_format` (`concise`), `page` (1), `max_filings` 1 to 120 (40) |
| `vm_holdings_13f` | `cik` of the manager | `quarters` 1 to 8 (2), `min_value_usd` (0), `response_format` (`concise`) |
| `vm_macro` | none | `groups` among `rates`, `inflation`, `employment` (all three) |
| `vm_passages` | `ticker`, `section`: `1`, `1A`, `7` or `proxy` | `page` (1), `as_of` (today) |
| `vm_check_quote` | `ticker`, `section`, `quote` | `as_of` (today) |

Where to start: `vm_guide` (topic `start`) for the reading rules, `vm_financials` for the business, `vm_valuation` for the price, then `vm_passages` and
`vm_check_quote` to back a conclusion with the filing's own words.

### `vm_financials`

Nothing filed after `as_of` is read. Besides the yearly rows (income statement, balance sheet,
cash flow, ROIC, dividends paid, buybacks), the result carries these blocks:

| Block | Content |
| --- | --- |
| `latest_10q` | The most recent 10-Q filed after the last annual filing: a signal that fresher, unaudited figures exist. |
| `quarterly` | Last 4 fiscal quarters and their trailing-twelve-month sum (revenue, operating income, net income, operating cash flow, capex, stock-based compensation `sbc`, free cash flow `fcf`, diluted shares). `fcf` = operating cash flow - capex of the same quarter, stock-based compensation not deducted (`fcf_method` `ocf_minus_capex`); `null` with `missing_input` when one of the two is unknown, or `capex_not_confirmed` when the latest fiscal year's capex is not `tagged` without a note (the quarterly capex is not checked against its printed label). `sbc` of every quarter and of the trailing twelve months is `null` with `sbc_not_confirmed` when the latest fiscal year's `sbc_method` is not `tagged` or its SBC is negative. Unaudited; feeds no metric. |
| `capital_allocation` | Per fiscal year: payout ratio, (dividends + buybacks) / free cash flow, and buybacks / free cash flow. |
| `trends` | First half against last half of the period for revenue, operating margin and ROIC, year-over-year declines, revenue CAGR. |
| `financial` | Only for banks, insurers, REITs and BDCs: the figures of the issuer's family, each `{value, reason}` (see below). Absent for every other issuer. |
| `scores` | Per fiscal year: the nine Piotroski F criteria and their score, Altman Z'' with its ratios, and the Beneish M-score with its eight indices. Summarized by default (see below). Not computed for financial issuers. |

By default every block is returned, with a summary of `scores`: each score, its reason when it is
`null`, and how many components are known. `sections` chooses the blocks:

| Call | Result |
| --- | --- |
| default | All blocks, scores summarized (`scores.detail` is `"summary"`). |
| `sections=["scores"]` | Only the scores, with every criterion, ratio and index (`"full"`). |
| `sections=["rows", "flags"]` | Only these two blocks. |
| `response_format="detailed"` | All blocks in full, every field with its source filing (above 150,000 characters: the concise form, marked `truncated`). |

The blocks are `rows`, `buffett`, `flags`, `quarterly`, `capital_allocation`, `trends`, `scores` and `financial`.
Those left out are named in `sections_omitted`: left out, not missing. Identity, warnings and
history gaps are always returned.

Each year also says how its figures were read:

| Key | Content |
| --- | --- |
| `revenue_method` | `chain` (the usual XBRL tags), `proven_total` (a total confirmed by the filing's own operating income and costs), `goods_net_proven` (net sales of goods, confirmed by gross profit plus cost) or `statement_total` (the total printed on the filing's income statement, read from its calculation, replacing an unproven revenue-from-contracts figure; `sources.revenue.tag` is the local name of a us-gaap element and `prefix:Name` for an extension element; quarterly figures are not corrected this way). |
| `revenue_doubtful` | `true` when the revenue shown is not confirmed and the same filing publishes another total. |
| `debt_method` | How debt was built; `borrowings_only_by_dimension` means debt is tagged only by segment or entity, so it is `null`; `balance_sheet_lines` is the sum of the balance sheet's own debt lines plus the finance leases outside them. |
| `ebit_reason` | Why `ebit` is `null`: `no_interest_expense` (the pre-tax result is known, but no interest expense lets it be rebuilt: Nike publishes a net figure), `interest_expense_negative` (the interest expense that would rebuild it is negative) or `not_reported`. A negative annual `sbc`, `capex` or `interest_expense` is `null` with `sbc_negative`, `capex_negative` or `interest_expense_negative`; a negative interest expense is replaced only by the exact opposite on the next interest tag of the same filing. `nopat_reason`: `missing_ebit`. |
| `net_income` | Income available to common stockholders (diluted) when the filing tags it, else `NetIncomeLoss`: with preferred stock it can be below the consolidated net income. |
| `net_income_reason`, `ocf_reason`, `sbc_reason`, `equity_reason` | Why that field is `null`: `tag_conflict` or `not_reported`. |
| `sbc_method` | `tagged` (usual tags) or `cash_flow_structure` (the stock-based compensation line(s) the filing's own cash-flow statement places under operating activities; detailed rows list them in `sbc_lines`, `{tag, value}` like `capex_lines`). |
| `excess_cash_reason` | Why `excess_cash` is `null`: `unclassified_securities`, `balance_sheet_not_in_filing` (the filing read has no balance sheet at that date) or `not_reported`. |
| `securities_method` | Where current securities come from: `tagged`, `cash_and_short_term`, `none_reported_instance`, `balance_structure` (a line of the filing's own current assets sum), `balance_structure_zero` (every nonzero line of that sum is recognized as something else), or `null` (unknown). `detailed` adds `securities_lines`, the lines read. |
| `securities_note` | `possibly_in_other_lines` on a `balance_structure_zero` when a line such as "prepaid and other current assets" is not empty and the filing holds placements of at least 3 % of current assets (the zero is kept and doubtful), otherwise `null`. |
| `shares_method` | How the diluted share count was read: `tagged` (as filed), `tagged_rescaled_1e3` / `tagged_rescaled_1e6` (the filing tags thousands or millions as units, e.g. McDonald's; corrected because its net income / EPS and its cover page both prove the factor), `implied_ni_over_eps`, `shares_scale_suspect` (contradicted, not proven: `null`), or `diluted_shares_implausible` (`null`: the count is zero or negative, or under half the basic share count of the same filing). `_basic_and_diluted` is added when the count, or the EPS of the quotient, comes from the `...BasicAndDiluted` tags of a filing that has no diluted tag, only where nothing was served before and only within 1/20 to 20 times the share count on that filing's cover page; basic shares may prove a split link that diluted shares and EPS cannot; partnership units are not read. `_later_filing` is added when a later 10-K was used. |
| `diluted_shares_latest_basis_reason` | Why that count is `null`, for example `shares_scale_suspect`, `split_factor_unknown` (a split link between two consecutive annual filings is proven neither by the restated share counts nor by the EPS: every older filing then has no factor, never 1) or `not_reported`. A split is proven first by the restated diluted shares, then by the EPS; a ratio that is a power of 1 000 is a unit label, not a split. Detailed rows add `eps_split_factor` and `eps_split_factor_reason`. |
| `capex_method` | `tagged` (usual tags), `cash_flow_structure` or `cash_flow_structure_total` (summed from the lines of the filing's own cash-flow statement; a business acquisition on its own line is left out), `tagged_plus_cash_flow_lines` (the tagged line plus the other capex lines of the investing section of the same filing's cash-flow statement) or `cash_flow_lines` (those lines alone: the tagged line is not in that section, or is printed as an acquisition), or `null`. A capex line is never a deposit, advance, prepayment, lease, rental, insurance, payable, accrual, interest, unpaid or non-cash line, nor an intangible, business, securities or investment line. A value from a fallback tag (`PaymentsToAcquireProductiveAssets`, `...OtherPropertyPlantAndEquipment`) is checked against the printed label of its line. `detailed` adds `capex_lines`. |
| `capex_note` | `includes_investments` (a counted line also holds investments), `unconfirmed_line` (the printed label of a fallback-tag value could not be read or is ambiguous: the value is kept, treat it as doubtful), `intangibles_only` (the printed label names software, patents or other intangibles, but the filing's investing section has no other nonzero line: the amount is kept, it may be intangible spending only; the quarterly `fcf` stays unknown for such a year), otherwise `null`. |
| `capex_zero_proven` | Detailed rows: `true` when a zero `capex` is kept although its printed label was refused, because the filing's investing section is entirely zero. It does not count as confirmed for the quarterly `fcf`. |
| `capex_reason` | Why `capex` is `null`: `unclassified_lines`, `partial_line` or `not_capex_line` (the fallback tag's line is only part of capex, or an acquisition or an intangible), `source_unavailable` (the SEC did not serve a file), `capex_negative` (the tagged annual capex is negative), `capex_line_unclear` (a doubtful investing line larger than the tagged capex, or a change that the investing section does not confirm because its lines do not add up to its total), `tag_conflict` or `not_reported`. |
| `debt_reason` | Why `debt` is `null`: `tag_conflict`, `borrowings_only_by_dimension`, `components_disagree_with_total`, `ambiguous_components`, `unclassified_borrowings` (borrowings exist under tags this server cannot total), `debt_line_not_mapped` (the balance sheet shows more debt than was counted, by more than 0.5 %, and its own lines do not prove a total), `current_debt_duplicate_unclear` (a current part may be counted twice), `current_debt_line_unproven`, `finance_lease_location_unclear` (a finance lease may already be inside the debt), `sec_unavailable_debt_rules_not_applied` (the SEC did not answer while the filing was read; never cached, ask again later), `balance_sheet_not_in_filing` (the filing read has no balance sheet at that date, so an absence proves nothing) or `not_reported`. Current credit lines, loans, notes and other short-term borrowings that the balance sheet's own calculation places under current liabilities are added to the debt; the note `current_debt_line_unproven` says a line shown on the balance sheet was not added for lack of that proof. These proofs, and `debt_line_not_mapped`, are used only when the filing has exactly one balance-sheet role. The debt re-read on the latest 10-Q goes through the same checks. |

`history_gaps` lists the places where fiscal years are missing or the year end moved (warning
`fiscal_year_gap`).

### `vm_valuation`

Market cap comes from one of three sources:

| You pass | Market cap | Alpaca |
| --- | --- | --- |
| nothing | Alpaca price x diluted shares of the last 10-K, adjusted for splits since that filing | required |
| `price` | `price` x diluted shares of the last 10-K, after two checks: the latest cover-page share count, and a split since that filing | read for splits alone, if its keys are set |
| `market_cap` | your value, used as is | never called |

When the ticker is an ADS on the cover page of the last annual filing (`listing_basis` `ads`), a computed market cap is
`null` with `ads_listing` (no ADS ratio is read): pass `market_cap`.

When a check finds a problem, the market cap is `null` with a reason, and you pass `market_cap`
instead. See [Limits](#limits) for what `price` mode cannot see.

| Block | Content |
| --- | --- |
| core | Market cap, risk-free rate (DGS10), earnings power value, owner earnings and their yield, growth implied by the price (reverse DCF). |
| `graham` | Net cash, net cash without finance leases (`net_cash_excl_finance_leases`: the debt minus its finance-lease liabilities; `null` `finance_leases_not_separated` when the debt tag already includes them), current ratio, net current asset value, P/E on 3-year mean EPS, P/B, P/E x P/B, latest fiscal year. |
| `capital_return` | Dividend, buyback and shareholder yields: last fiscal year amounts / market cap. |
| `altman_z` | The 1968 Altman Z at the given price, with its five ratios. |
| `latest_10q` | Same signal as in `vm_financials`. |
| `epv_detail`, `oe0_detail` | What the earnings power value (median margin, median tax rate, NOPAT, rate) and the owner earnings (CapEx counted as maintenance and CapEx left out, same fiscal year) are built from. `epv_detail` also shows the operating margin of the last twelve months next to the median margin (`margin_years`). |
| `epv_latest_10q_balance` | The same EPV with the cash and debt of the latest 10-Q; When the 10-K proved there are no securities, or read them from the balance-sheet structure, the same proof is run on the 10-Q. The 10-Q debt (`debt_latest_10q`) goes through the same debt checks as the 10-K (capital leases before ASC 842 excepted): `null` with the 10-K reason when the 10-K debt is `null`, `debt_10q_not_confirmed` when a 10-Q file the checks need cannot be read. Without a 10-Q the block is `null`; a figure that cannot be read the same way is `null` with its reason. The `epv` and `margin_of_safety` above stay on the 10-K. `equity_change_vs_10k_pct` gives the gap with the 10-K figure; the warning `epv_10q_gap` marks a gap of 10% or more. |

Published marks (Graham's 1.5 and 22.5, the Piotroski and Altman cut-offs, Beneish's -1.78) are shown for
reading only: the server compares them with nothing and gives no verdict. The scores depart
from the original papers on a few inputs (total debt, share count, EBIT, D&A and SG&A definitions);
`vm_guide` lists every field, null reason and departure (the tool descriptions keep only the reading rules).

Also served: the prompt `buffett_review` (an ordered review of one company: numbers, then
sources, then verified quotes, against the grid; no recommendation) and the resource
`vm://grid` (the frozen Buffett grid: the questions a review answers and the rules for citing
evidence).

`vm_filings` (40 filings per page) and `vm_insiders` (25 rows per page, 100 with `detailed`) take a
`page`; `pages` gives the count. `vm_insiders` still reads the 40 most recent Form 4 at most.

Missing data is `null` with a reason, never `0`. The structured JSON result of each data
tool is bounded at 150,000 characters: above that, a concise form marked `truncated: true` is
returned, or the call fails and says how to ask for less.

## Credentials

Each user brings their own. Nothing is shared, and no credential value appears in a
response, a log, an error or a file.

| Variable | Source | Without it |
| --- | --- | --- |
| `SEC_USER_AGENT` (your name and e-mail) | SEC | SEC tools refuse with a message saying what to set. |
| `FRED_API_KEY` | FRED | The public fredgraph CSV is read instead, chosen by configuration (never as a fallback after an error); `units` is `null`. |
| `ALPACA_API_KEY`, `ALPACA_SECRET_KEY` | Alpaca | Pass `market_cap` or `price` to `vm_valuation`; otherwise price-based figures are `null` with a reason. With `price`, the split check is skipped (`split_unchecked`). Fundamentals stay available. Without them, a 13F whose values look like thousands cannot be confirmed (`dollars_unconfirmed`), and a stock split between two 13F quarters is not corrected: a 3-for-2 is flagged `split_suspected`, a 2-for-1 is counted as a purchase. |

Alpaca: use **paper-trading** API keys. They work for Alpaca's market-data API and cannot
place real orders. The server only calls the market-data endpoint
(`data.alpaca.markets`: daily bars and corporate actions) and never places orders.

OpenFIGI (no key): only when `vm_holdings_13f` meets a filing whose values look like thousands, the CUSIPs of its 10
largest share lines are sent to `api.openfigi.com` to find their tickers. Nothing about you is sent.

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

To pin a release: `uvx margin-of-safety-mcp@0.1.27`. From the latest commit on GitHub instead:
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

Update: `uvx` keeps using the version it has cached. Run `uvx margin-of-safety-mcp@latest --version`
once to fetch the newest one, then restart the client.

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

## Example requests

Once the server is connected, ask in plain language:

- "Run the `buffett_review` prompt for KO." (in Claude Code: `/mcp__margin-of-safety__buffett_review KO`)
- "Show Apple's last 10 fiscal years with ROIC and red flags, and where each number comes from."
- "Has Intel's business deteriorated? Use the 10-year trends and the Piotroski and Altman scores."
- "Value MSFT with `vm_valuation`, passing `market_cap` = the market cap in USD you looked up for today. What growth does that price imply?"
- "How did Netflix look on 2019-01-01, using only what was filed by then?"
- "List insider open-market buys and sells at Costco over the last 12 months."
- "Quote what NVIDIA's latest 10-K says about customer concentration, and check each quote."

## When a call fails

A failed call returns an error with a `code`, a `message` that says what to do, and `retryable`.
The codes you are most likely to meet:

| Code | Meaning |
| --- | --- |
| `INVALID_PARAMS` | An argument is missing or malformed. |
| `OUT_OF_SCOPE` | The issuer reports in IFRS. |
| `UNSUPPORTED_FILER` | No annual revenue in USD: accounts in another currency, or annual report on Form 40-F. |
| `NO_ANNUAL_FINANCIALS` | No annual revenue in SEC XBRL data, e.g. a fund, an ETF or a newly registered company. After a reorganisation, the history may sit under the former registrant. |
| `LICENSED_SERIES_DISABLED` | A licensed FRED group was requested without `VM_ALLOW_LICENSED_SERIES=1`. |

## Limits

- US GAAP figures in USD only, from SEC XBRL data. Foreign issuers filing a 20-F in US GAAP are
  read (e.g. STMicroelectronics); an issuer with no such figures is refused (`OUT_OF_SCOPE` for
  IFRS, e.g. TSMC; `UNSUPPORTED_FILER` for another currency or a 40-F). One that reports in another
  currency or has moved to IFRS may still be served, unmarked, from its USD translation or older
  years. Funds and ETFs have no annual financials (`NO_ANNUAL_FINANCIALS`).
- Metrics, flags and valuation use annual filings only (10-K, and 20-F in US GAAP); 10-Q
  figures appear only in the `quarterly` block, unaudited. Text passages come from 10-Ks
  only (no 20-F passages).
- No performance is claimed. Pre-registered backtests run in the private research project
  (owner-earnings yield on current S&P 500 members; Graham and owner-earnings signals on small
  and mid caps outside the S&P 500; one-year cohorts 2016-2025) did not find the hypothesised
  edge. Both universes were built from current listings, so survivorship bias was present.
- Revenue can be partial: some filings tag only revenue from contracts with customers under the
  usual tags. It is corrected only when the filing proves the total; otherwise it stays, with
  `revenue_doubtful` when another total is published (e.g. Sempra, Chevron). A partial revenue that is
  the only amount published is not marked.
- When corrected and doubtful years meet in one calculation (EPV, owner earnings, revenue trends), the
  result is `null` with `mixed_revenue_definitions`.
- Build-to-suit and other deemed-owner financing obligations that a filing presents apart from its capital leases are not
  counted in debt (Amazon 2016-2018: 2,583, 5,027 and 7,053 million).
- Debt tagged only by segment or entity (e.g. GM, Berkshire Hathaway) is `null`, so the EPV equity
  and the margin of safety are `null` too.
- Excess cash is `null` when a line of current assets is doubtful (term deposits, "restricted"
  investments, an unrecognized name) or when the balance sheet has no current assets total (banks).
  Lines are recognized by the tag the company chose: securities inside "other current assets" are not seen
  (a zero then carries `securities_note: possibly_in_other_lines` when the filing holds large placements, Caterpillar and
  NextEra among them; a missing note proves nothing),
  and `none_reported_instance` can miss a deposit under an unusual tag.
- Share counts tagged on the wrong scale are corrected only when two proofs of the same filing agree, else they are
  `null` (`shares_scale_suspect`: pass `market_cap`). A wrong count in a filing that gives neither proof is not seen.
  Companies that publish one count per share class only (e.g. Visa) have no total: `null`.
- `capex` is read in the cash-flow statement when no tag gives it (NextEra, Verizon, Phillips 66...). About one year in five
  without a `capex` is recovered; the rest stays `null` with a reason (real estate, rental fleets, lines net of proceeds, a
  line the server cannot classify). Software or intangibles on their own line are not counted. A value from a fallback tag is
  replaced or set to `null` when its printed label says acquisition, intangible or part of capex; a doubtful label keeps it with
  `capex_note: unconfirmed_line`. A line labelled like an investment can still be counted (BXP 2025: 3.5 of 1,243 million), and a
  `capex` that includes capitalized software (WM Technology, Helen of Troy) can become `null`. `capex` from
  `PaymentsToAcquirePropertyPlantAndEquipment` is not checked against its label.
- A 13F is up to about 4.5 months old when filed; Form 4 and 13F rows are shown as filed.
- Stock splits between two 13F quarters are read from Alpaca: `shares_before` is restated (the filed count is
  `shares_before_reported`) and the row carries `split_factor`. Without Alpaca keys, a 2-for-1 split is counted as a
  purchase. A split that comes with a CUSIP change is shown as an exit and a new position.
- `stale_annual_figures` (`vm_financials`, `vm_valuation`): the latest fiscal year served ended more than 550 days ago.
  Only the date is checked; no value changes.
- Banks, insurers, real estate and BDCs are outside the valuation model: `epv`, `oe0`, what derives from it and `ttm_check`
  are `null` (`financial_sector_out_of_model`), and so are the margin of safety (`missing_epv`), the
  scores and `altman_z` (`financial_issuer`). Each gets a family warning instead of one blanket one: `financial_bank`,
  `financial_insurer`, `financial_reit`, `financial_bdc`, `financial_other` (RYAN, BRK-B, consumer lenders such as CACC), read from the latest 10-K (a BDC is
  recognized by its NAV tag, whatever its SIC code). The `financial` block of `vm_financials` gives the family's accounting
  figures (bank: tangible common equity, tangible book value per share, return on tangible equity, efficiency ratio; insurer:
  equity with and without AOCI, return on equity, losses to premiums; REIT: Nareit FFO and per share, dividends per share; BDC:
  NAV per share, net investment income); `vm_valuation` adds observed price ratios (`price_to_tbv`, `price_to_ffo`,
  `price_to_nav`), never a target. A missing item is `null` with a reason, never zero unless the XBRL document proves it absent.
  Only the insurer family passed the pre-registered trial (REGISTER S31.10): the others show `null`, reason
  `family_not_validated`, until a later version. The ratios the filings do not carry (`combined_ratio`, `cet1_ratio`, `affo`,
  `nav`, `embedded_value`) are `null` with the reason `not_in_xbrl_facts`, `not_standardized` or `not_computable_from_xbrl`.
- `price` mode of `vm_valuation`:
  - `price` must be the price actually traded at `as_of`, not adjusted for later splits (many
    sites show adjusted history). A split after `as_of` cannot be detected.
  - A split between the filing date of the share count (`shares_filed`) and `as_of` makes the
    market cap `null` (`split_since_last_10k`, factor in `split_factor`).
  - That check is skipped without Alpaca keys, when Alpaca does not answer within 20 seconds, or
    when its prices do not cover the period. The market cap is then still computed, with the
    warning `split_unchecked`: check for a split yourself.
  - `split_factor` 1.0 means no split found by Alpaca, not that the share basis was verified.
  - With `price` and with Alpaca prices, the cover-page share count is also compared with the last 10-K's: 10% or more above it adds the warning `cover_shares_gap`; the market cap is kept but may be too low (with `price`, a ratio of 1.2 or more is still refused; with Alpaca prices there is no upper limit, and the 10-K count is first split-adjusted). A cover count smaller than the 10-K's (buybacks) is not flagged.
- Not seen, with `price` or with Alpaca prices; pass `market_cap` in these cases:
  - a split effective today when `as_of` is today (closed sessions only);
  - an ADS that the cover page of the last annual filing does not link to the ticker: it is only warned
    (`possible_ads_listing`, `listing_basis_unchecked`), or not seen at all when that page shows no ADS;
  - share distributions that Alpaca does not class as a split.
- Multi-class issuers (e.g. GOOGL/GOOG): the diluted share count covers all classes, and the
  requested ticker's price is applied to all of them, so GOOGL and GOOG give slightly
  different market caps. In `price` mode, SEC gives no per-class cover-page count, so the
  cover-page check cannot run: the result carries `share_count_unchecked`. For an exact
  figure, pass `market_cap`.

## Repository

This repository holds only the MCP server: `src/value_machine/mcp/` (the tools),
`src/value_machine/quant/` and `providers/` (the computations and data sources it serves),
`mcpb/` (the Claude Desktop extension manifest) and `tests/`. The methods were developed and
tested in a separate, private research project, which is not published. This README is in
English; code comments are in French. The Buffett grid served by the prompt
(`reference/buffett_grid.md`) keeps only short, sourced quotes.

Run from a clone (development):

```
uv sync
uv run margin-of-safety-mcp --version
uv run --no-sync pytest
```

Other files: `CHANGELOG.md` (versions), `docs/mcp-manual-checks.md` (checks and stress test to run in a
real client), `NOTICE` (data sources and their terms),
`server.json` (MCP registry entry), `.mcp.json.example` (project-level Claude Code setup).

## License

MIT (see `LICENSE`). Data sources keep their own terms: see `NOTICE`.
