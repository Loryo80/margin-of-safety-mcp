# SEC data traps

Four traps in SEC primary data that produce confident wrong numbers with nothing raising. Each was
measured live; the code that reads SEC data must handle all four.

## 1. XBRL flow concepts mix cumulative and single-quarter spans

`edgar_company_facts` returns, for a flow concept (revenue, net income, EPS, operating cash flow,
R&D), observations of DIFFERENT period lengths in the SAME list. "Take the latest value" or
"latest vs previous" silently compares a 9-month or full-year figure with a single quarter.

**The rule for code:**
- Read `period_start` -> `period_end` on every observation. Balance-sheet concepts are instants
  (`period_start: null`); flow concepts are spans.
- Never compare two spans of different lengths. Compare a quarter with the year-ago quarter, or FY
  with FY.
- A single quarter is often the DIFFERENCE of consecutive cumulative observations from the same
  fiscal-year start (Q3 = 9-month minus 6-month).
- `fiscal_year` / `fiscal_period` describe the FILING's context, not the observation's period.
  Anchor on `period_end`.
- `unavailable_concepts` means NOT TAGGED, never zero. Revenue may be tagged `Revenues` or
  `RevenueFromContractWithCustomerExcludingAssessedTax`; request both and use the one with current
  observations.
- The same period appears once per filing that reported it. A repeat at the same value is normal; a
  CHANGED value for a settled period is a restatement.
- Read the `unit`: not always USD (ASML reports in EUR).

**Measured examples:**
- LRCX `NetIncomeLoss` returns $1,825,460,000 for one quarter (2025-12-29 -> 2026-03-29) and
  $4,988,114,000 for the nine months (2025-06-30 -> 2026-03-29) in the same list. Taking the newest
  and dividing by equity puts ROE off by about 3x.
- NVDA `EarningsPerShareDiluted` returns 4.90 (full year 2025-01-27 -> 2026-01-25) and 2.39 (one
  quarter 2026-01-26 -> 2026-04-26) adjacently: "latest vs previous" reads -51% EPS growth during
  the largest earnings expansion in its history. Revenue gives -62% the same way.
- LRCX operating cash flow: 3mo $1,778,964k, 6mo $3,259,009k, 9mo $4,400,429k from the same
  fiscal-year start, so Q3 alone is 4,400,429 - 3,259,009.

## 2. Form 4 transaction codes

Summarized insider feeds flatten every acquisition into "insider buying". Only the Form 4
transaction code says whether anyone chose to pay the market price.

| Code | Meaning | Signal? |
|---|---|---|
| `P` | open-market purchase | **Yes: the only acquisition where someone chose to pay the market price** |
| `S` | open-market sale | a disposal by choice (count `S` sales, not exercise-and-sell) |
| `M` | option exercise | no: compensation plumbing, acquires shares with no view expressed |
| `A` | grant / award | no: compensation plumbing |
| `F` | tax withholding | no: disposes shares with no view expressed |

**The rules for code:**
- Count only non-derivative `P` rows as buying. The edgar service's `summary` block counts only `P`
  and `S` and says so in its `basis` field.
- An `M` at the strike followed by an `S` at the market in the same filing is an exercise-and-sell,
  not an acquisition.
- `distinct_buyers` counts filing GROUPS, not individuals: a joint filing (a fund and its GP, a
  trust and its trustee) is one decision and one buyer.
- Dollar totals (`buy_value_usd` and friends) exclude derivative-table (Table II) rows;
  `derivative_open_market_rows_excluded` counts them. Never add them to the equity total.
- Three different bounds: `truncated` (filings not read), `older_filings_available` (SEC paginated;
  the window may never have been covered), `transactions_shown < transactions_total` (only the
  displayed row list was trimmed; the summary is whole). An absence under the first two is not
  evidence.

## 3. 8-K item codes worth reading first

`4.02` (non-reliance on previously issued financials) is a restatement and the strongest single
item code; `4.01` is a change of certifying accountant; `1.01` + `2.03` is a material agreement
plus a direct financial obligation (new debt).

## 4. Share counts across filings: splits, IPOs, stale tags

A 10-K restates its comparative years after a stock split; an OLDER 10-K does not. Taking FY0 from
the newest report and FY-3 from an earlier one read KLAC's split as +841% and NOW's as +414%
"dilution". Compare share counts only inside one report, and chain reports through a year they
share. Two more traps on the same concept:

- **IPOs and spin-offs:** the first 10-K's comparatives carry pre-listing counts (ALAB, RDDT, RBRK,
  ARM, SNDK). A company that filed nothing before FY-3's end + 200 days was not listed then.
  Known cost: a foreign filer that switched to US GAAP (CLS, first 10-K 2025) reads as newly listed.
- **Stale tags:** a filer can stop tagging a concept (BIDU's last diluted count is FY2010). Check the
  newest fiscal year is recent before reading it as current.
- A long-listed company may start tagging a concept late (GOOGL from its FY2024 10-K): that is
  not an IPO; its other concepts were filed for years.
