# Changelog

All notable changes to this project are listed here. Versions follow
[Semantic Versioning](https://semver.org/).

## [0.1.38] - 2026-12-21

### Changed

- Revenue: when a year kept a revenue-from-contracts figure that the usual proof does not confirm, the server now reads the
  total printed on the filing's income statement (its calculation structure and instance). `revenue_method` is
  `statement_total`, `revenue_doubtful` is false, and a gross profit computed from revenue and cost follows. If the printed
  total is within 0.5 % of the figure kept, only the method changes. `sources.revenue.tag` is the local name of a us-gaap
  element and `prefix:Name` for an extension element. Without a clear printed total (or without a readable file), the
  year is unchanged. The quarterly and ttm figures are not corrected this way.
- Revenue, printed total: a total that mixes operating and nonoperating revenue is never served (OXY now reports its net
  sales), and a line nested at any depth under another revenue line is never the total (MGRC 2019 now serves 570.2 M).
- Debt and securities: an instance now proves "no borrowings" or "no securities" only if it prints the balance sheet of that
  date (`Assets` or `LiabilitiesAndStockholdersEquity`). Otherwise they stay unknown with `debt_reason` /
  `excess_cash_reason` `balance_sheet_not_in_filing`: no zero.
- Securities: an instance no longer proves "no securities" when it holds a non-zero balance fact under a name that the
  balance-structure route reads as a securities line (`Investments`, `DebtSecuritiesCurrent`, `EquitySecuritiesFvNi`,
  `EquitySecuritiesFvNiCurrent`). The balance structure then decides: WYNN 2025 now counts its current "Investments" line
  (601.8 M). Same rule for the 10-Q cash. `securities_method` can become `balance_structure` or `balance_structure_zero`.
- Amounts checked against the printed statements of the annual filing. Revenue: a contract-revenue figure that is a proven part
  of the printed `Revenues` total is replaced by that total (CASS 2022-2025, RUSHA 2022); a printed total that only adds a legal
  settlement to the figure kept is not used (VICR 2025: 407.7 M). Cash: a figure tagged `Cash` that the balance sheet does not
  print is refused, then read from the total that includes restricted cash less its restricted parts, else null (DAIO 2023-2025;
  its 10-Q cash is then null, `cash_method_not_rereadable`).
  Securities already inside the served cash are not added again: `excess_cash` is null, `unclassified_securities`
  (CASS 2020-2025).
- Family: an issuer outside SIC 6000-6799 whose last 10-K holds both `Deposits` and `InterestIncomeExpenseNet` is a `bank`.
- Cash and securities definition unchanged (current securities only).

## [0.1.37] - 2026-12-19 (never released on its own; included in 0.1.38)

### Added

- `vm_company_sheet`: for up to 25 tickers, the annual answer of `vm_financials` (yearly rows, Buffett metrics, flags,
  capital allocation, trends, scores) kept in a local database per company and per latest annual filing on or before
  `as_of`. Two dates that see the same annual filing get the same sheet without any new SEC request; a new annual
  filing or a new server version reads again. Each row says `reused`, `read`, `error` or `time_budget`; the complete
  sheets are written to a JSON file whose path is returned. Guide topic `company_sheet`.
- `vm_prefilter`: for up to 500 tickers, a volume pre-filter on annual revenue read in the SEC Financial Statement
  Data Sets: `pass`, `fail` or `unknown` against two required thresholds (`min_revenue_usd`, `min_growth_pct`; the
  server holds none). A volume screen, not a quality verdict: `unknown` (no annual filing, no revenue tag, no fiscal
  year ending 12 months earlier, previous revenue zero or negative, unknown ticker, or a fail whose next annual
  report may sit in a data set not yet published) is never a reject. Data sets are downloaded once per quarter and
  kept as revenue rows only. Guide topic `prefilter`.

### Fixed

- Index settlement compares the copy time with the end of `as_of` in US Eastern time plus 6 hours (was: UTC date
  against a local date).

### Known limits

- The first `vm_company_sheet` call on an empty cache loads the SEC quarterly form index back to 2009 (once per closed
  quarter), which can take minutes. A sheet whose newest annual filing is not yet in that index (the day of filing) is
  served but not kept.
- The first `vm_prefilter` call downloads up to 13 quarterly data sets (about 100 MB each) and may answer
  `TIME_BUDGET` after 150 s: call again. Filings of the current quarter (not yet published by the SEC) are not seen.

## [0.1.36] - 2026-12-17

### Added

- `vm_screen`: for up to 10 tickers, the eight F1 elimination conditions one by one (true, false or unknown, with
  value and threshold) and the price figures. No overall verdict. Guide topic `screen`.
- `vm_company` says when an issuer is a successor SEC registrant without an annual report of its own yet
  (`successor_filing`, reason `successor_registrant_no_annual_report_yet`), e.g. Brookfield (BN) since 2026-12-01.
  The former registrant's filings are not read.

### Changed

- Faster first read of a company: the XBRL files of a filing are read from the single archive SEC publishes for it, instead of one
  request per file (measured on 8 companies, cold cache: 347 requests instead of 748). If the archive is missing, incomplete or
  damaged, the files are read one by one as before.

### Known limits

- `vm_screen` on companies never read before takes about 70 to 90 seconds for 10 tickers. After 150 seconds, the tickers not fully read
  come back as `TIME_BUDGET`: call again with them.

## [0.1.35] - 2026-12-16

### Fixed
- `vm_holdings_13f`: CUSIPs starting with a letter (foreign-domiciled issuers: Accenture, Chubb, Arch Capital...) were asked to
  OpenFIGI under the wrong identifier type, so their ticker was not found for the split and value-unit checks.

## [0.1.34] - 2026-12-16

### Added
- `vm_holdings_13f`: a stock split between the two report dates is no longer counted as a purchase or a sale. The factor
  is read from Alpaca closes; `shares_before` is multiplied by it (the filed count is `shares_before_reported`), the row
  carries `flags` `["split"]` and `split_factor`, and `changes.splits` lists every split line. Without prices, a share
  ratio near 1.5 or 2/3 at stable value goes to `changes.split_suspected`.
- `vm_financials` and `vm_valuation`: warning `stale_annual_figures` when the latest fiscal year served ended more than
  550 days before `as_of` (or today).

### Known limits
- A split that comes with a CUSIP change is still shown as an exit and a new position.
- Without Alpaca keys, a 2-for-1 split is still counted as a purchase.

## [0.1.33] - 2026-12-16

### Added
- `vm_financials` and `vm_valuation`: warning `annual_figures_only` for an issuer that files no 10-Q (20-F filers): every
  figure dates from the latest fiscal year served.
- `vm_company`: `last_annual_filing` (10-K, 10-KT, 20-F or 40-F) and `last_annual_filing_reason`.

### Changed
- `vm_valuation`: for a 20-F filer, `inputs.debt_older_than_latest_10q` is `null` (it was `false`), with
  `debt_older_than_latest_10q_reason` `foreign_annual_filer`.
- An issuer with no annual revenue tagged in USD, because its accounts are in another currency (ASML: EUR; CNI: CAD) or
  because it files its annual report on Form 40-F, is now
  refused with `UNSUPPORTED_FILER` and the reason, instead of "no annual revenue". IFRS filers stay `OUT_OF_SCOPE`.

### Known limits
- 6-K interim statements, IFRS statements and accounts in another currency are not read.
- An issuer that reports in another currency can still be served, unmarked, from the USD translation in its filings
  (e.g. Alibaba), and an issuer that moved to IFRS or stopped tagging USD from its older years (e.g. Toyota: 2011 to
  2013). `annual_figures_only` does not say how old the latest year served is.
- The currency named in a refusal comes from SEC companyfacts, which can lag the latest annual report.
- A change of perimeter in an issuer's history (Yandex to Nebius) is not flagged, and old years converted from roubles
  are not marked.

## [0.1.32] - 2026-12-16

### Changed
- `vm_valuation`: **an ADS linked to its ticker no longer gets a market cap computed from its price.** The security behind the ticker is read
  on the cover page of the last annual filing (10-K or 20-F). When the title linked to the ticker is an ADS, `market_cap`
  is `null` with `ads_listing` in Alpaca and `price` modes (up to 0.1.31 Alibaba's was about 8 times too high), like every
  figure derived from it: pass `market_cap`. This also applies to an ADS of one share, whose market cap was right.
- `vm_valuation`, financial issuers only (SIC 6000-6799, BDCs included): every value of `ttm_check` is `null` with
  `financial_sector_out_of_model`, like `oe0`, and the warning `ttm_differs_from_fiscal_year` is no longer raised.
- Consumer lenders (SIC 6141: Credit Acceptance, Regional Management) that also earn insurance premiums are
  `financial_other`, no longer `insurer`: their `financial` block no longer shows insurance ratios. A lender with deposits stays `bank`.
- Parallel tool calls: no figure changes. Each call keeps its own short memory of a filing's raw files (a call on the
  same company may reuse a file another open call holds), and a cached SEC address is read once even when several calls
  ask for it together: parallel calls no longer download the same data files again (the text of a 10-K or DEF 14A is
  not shared while it downloads). SEC requests go through one queue: the
  first 10 requests of each call first, then the oldest call. The SEC pace (0.15 s between requests, 4 open at most) is
  unchanged, so 8 cold calls together still take more than 60 s; the first answers come earlier.
- Parallel tool calls: the 20 s limit on reading a filing (share classes, proof of absence, cover page) no longer counts the time its SEC requests wait for their turn behind other calls.

### Added
- `vm_valuation`: `listing_basis` (`ads`, `ordinary`, `unknown`), and the warnings `possible_ads_listing` (the cover page
  shows an ADS not linked to the ticker: value unchanged) and `listing_basis_unchecked` (cover page not read, or no title
  for a 20-F filer: value unchanged).
- Progress notifications (completed SEC requests) during a tool call, for clients that send a progress token.

### Known limit
- Only ADS whose link with the ticker is read on the cover page get `market_cap: null`. The others are only warned, and an
  ADS the cover page does not show at all (an over-the-counter ADR, for example) is not seen: their market cap is computed
  as for one ordinary share. No ADS ratio is read (the rule that read it was removed before release, REGISTER S45.8).

## [0.1.31] - 2026-12-15

**Corrections only: no new figure. Values already served by 0.1.30 change where the filing shows they were wrong, or
become `null` with a reason where the filing does not settle them.**

What is corrected, for annual figures, and for the quarterly SBC and the 10-Q debt that follow from them: debt, capex,
stock-based compensation, excess cash, interest expense and EBIT when a sign is wrong, diluted shares and splits, and
every metric, score and valuation figure computed from them. `oe0` and what derives from it become `null` for financial
issuers.

What this does not say: the remaining values are not all proven right. These rules fix the error types found by reading
filings by hand; other errors remain, in particular in older fiscal years and small issuers. The cases known to be still
off are listed in `docs/METHODOLOGY.md`. Check a figure against its filing before relying on it.

Stated limit: build-to-suit and other deemed-owner financing obligations that a filing presents apart from its capital
leases are **not** counted in debt. Amazon 2016, 2017 and 2018: 2,583, 5,027 and 7,053 million are left out.

### Changed
- `vm_valuation`, financial issuers only (SIC 6000-6799, BDCs included): **`oe0`, `oe0_detail`, `oe_yield`,
  `implied_growth` and `oe0_vs_fcf_after_sbc` are `null` with `financial_sector_out_of_model`**, like `epv`. Up to
  0.1.30 an `oe0` and the figures derived from it could be served for such an issuer (REITs and insurance brokers, for
  instance): those values are gone, on purpose. Where they were already `null`, the reasons change to
  `financial_sector_out_of_model`. The warning `oe0_above_fcf_after_sbc` is no longer raised for these issuers. A BDC
  is recognized by its NAV tag, whatever its SIC code.

### Fixed: splits and debt lines (S42)
- Splits: a split between two consecutive annual filings is now proven by the restated diluted share counts first
  (a single integer ratio over the common periods), then by the EPS. A link proven by neither gives
  `split_factor_unknown`: `diluted_shares_latest_basis` and `eps_split_factor` are `null` (detailed rows carry
  `eps_split_factor_reason`) instead of a silent factor 1. Alibaba's 8-for-1 is now applied, and MAPS gets its shares.
- Debt: current credit lines, loans, notes and other short-term borrowings are added when the balance sheet's own
  calculation places them under current liabilities (for example NEE, 2020-2025: other short-term borrowings; NRXP
  2024; TBCH). Noncurrent debt nested under the line that includes finance leases is read from that line. A debt rebuilt
  from parts is `null` with `debt_line_not_mapped` when the balance sheet shows more debt lines than were counted (by
  more than 0.5 %). These proofs apply only when the filing has exactly one balance-sheet role. The debt re-read on the
  latest 10-Q applies them too (S44.5, below).
- `vm_guide`: describes `eps_split_factor_reason`, the debt notes and the single balance-sheet condition.

### Fixed: stock-based compensation and excess cash (S43)
- Stock-based compensation: when the usual tag is not in the filing's own cash-flow statement, `sbc` is the
  stock-based compensation line(s) that statement places under operating activities, read from the filing's XBRL
  instance (a company-specific tag included). Hackett Group 2025: 30.7 million instead of 10.9 million (the usual
  tag was one line of a segment reconciliation); 2024: 19.5 million. Lines whose name says tax, withholding, dividend,
  shares issued, payments or excess, or that the statement deducts, are not stock-based compensation (Standex 2017:
  the excess tax benefit line is not added). Detailed rows add `sbc_method` and `sbc_lines`. After the first SEC
  outage in one response (network error, timeout, HTTP 5xx, SEC rate refusal 429 or 403), the remaining reads of
  these three rules are skipped (previous rule kept); a missing (404) or unreadable file affects that read only.
- Excess cash: a tagged current-securities item is added to cash only when the filing's only balance sheet shows it.
  A note figure already inside cash is no longer counted twice (LyondellBasell 2025: 3,443 million, not 5,473); a
  listed item shown on the balance sheet replaces it (LyondellBasell 2019, 2020: `ShortTermInvestments`), else
  nothing is added (`securities_method` `not_on_balance_sheet`). The item is kept as before when the balance sheet's
  current assets show another investment line under a tag outside the list (Visa), or when the filing does not print
  that year's balance sheet.
- CapEx: the S43 rule (adding `PaymentsToAcquireOtherProductiveAssets`) is replaced by the S44 rule below; it counted
  some lines twice.

### Fixed: debt (S44)
- Debt is now checked against the balance sheet of its own filing, whatever the method. A current part counted twice is
  counted once, a missing one is added, a finance lease already inside a debt line is no longer added again. When the
  balance sheet proves a different debt, its printed debt lines plus the finance leases outside them are served
  (`debt_method` `balance_sheet_lines`; GE 2018: 109,958 million); when it shows uncounted debt without proving the total, the debt
  is `null` (`debt_line_not_mapped`). New `null` reason `current_debt_duplicate_unclear`; `current_debt_line_unproven` and
  `finance_lease_location_unclear` can now be `null` reasons as well as notes.
- A current part of long-term debt held in a non-debt line (accrued expenses) stays in the debt when the balance sheet's
  own lines are served; other short-term borrowings held there do not (Amazon 2024: 68,242 million; McDonald's 2025
  unchanged at 42,325, its current part being already inside the printed long-term debt).
- Capital leases of annual filings before ASC 842 (until about 2019) are counted as finance leases, once, when the filing
  shows where they are (ESCO 2017: 294.3 million, not 275). Unknown place: `null` above 5 % of the debt, else the note
  `capital_lease_location_unknown`.
- Note `finance_leases_inside_amount_unknown`: the debt includes finance leases whose amount is not published;
  `net_cash_excl_finance_leases` is then `null`.
- When the SEC does not answer (network error, HTTP 5xx or 429) while a filing's files are read for these checks, the
  debt is `null` with the new reason `sec_unavailable_debt_rules_not_applied`, never cached; a missing or unreadable file
  keeps its own rule. The files of a filing are no longer downloaded two or three times by successive readers.
- Known limits, with the filings, in `docs/METHODOLOGY.md` 3.1 (Orion 2018 is further from its filing than in 0.1.30).

### Fixed: capex (S44.2)
- A tagged capex is re-read on the investing lines of its own filing's cash-flow statement: the other capex lines are
  added (Entergy 2019: 4,631.5 million, not 305.5; Northern Oil and Gas 2016: 93.2 million, not 0.2), a tagged line
  printed as an acquisition is left out (AEP 2016: 4,909.6 million, not 107.9), and when the tag is not in that
  section the capex lines are summed if they add up to the total (AEP 2019: 6,143.7 million, not 918.4). Deposits,
  advances, leases, payables, accruals, interest and non-cash lines are never capex (Flanigan's 2020: 2.6 million).
  `capex_method` `tagged_plus_cash_flow_lines` or `cash_flow_lines` (replacing `tagged_plus_other_productive_assets`),
  lines in `capex_lines`. New `null` reason `capex_line_unclear`: a doubtful line larger than the tagged capex
  (Ameresco, 10 years: its energy assets), or a change on an investing section that does not add up (Con Edison
  2016-2022). Double counts of the S43 rule are gone (Diana Shipping 2024: 24.2 million, as printed, not 7.4).

### Fixed: signs (S44.3)
- A negative annual stock-based compensation, capex or interest expense is now `null` with `sbc_negative`,
  `capex_negative` or `interest_expense_negative` (MPLX 2016-2019: -10 to -22 million of SBC, printed positive; Harrow
  2016; LKQ 2023), and everything computed from it follows. A negative interest expense is replaced by the exact opposite
  carried by the next interest tag of the same filing (Fortive 2024: 152.8 million; RBC Bearings 2026: 49.8 million).
  An EBIT rebuilt as pre-tax result + interest is `null` (`ebit_reason` `interest_expense_negative`) when that interest
  is negative (Cinemark 2023: 71.0 million before, from 221.4 - 150.4).

### Fixed: diluted shares (S44.4)
- Where no diluted share count was served, a filing without diluted tags is read through its `...BasicAndDiluted`
  share count or EPS (Flanigan's 2020: 1,858,647; OPKO 2014; Lexaria; Perspective Therapeutics; Energy Fuels 2018),
  only within 1/20 to 20 times the share count on that filing's cover page. `eps_diluted` is filled the same way. Basic
  shares may prove a split link that diluted shares and EPS cannot (OPKO 2016-2022 now have shares on the latest basis).
  A value already served never changes through these rules. A count that is zero or negative, or under half the basic
  count of its filing, is `null` with `diluted_shares_implausible` (Energy Fuels 2019-2021: 0, 0 and 2,816,593, the
  dilutive effect, instead of 95.7, 121.2 and 149.7 million). Partnership units (MPLX) are still not read.

### Fixed: connections between blocks (S44.5)
- Quarterly stock-based compensation: when the latest fiscal year's SBC was re-read on the cash-flow statement or is
  negative, the SBC of every quarter and of the trailing twelve months is `null` with `sbc_not_confirmed`, and so are
  `ttm_check.sbc_ttm` and `fcf_after_sbc_ttm` (Hackett Group: Q4 2025 was 2.6 million, derived from the tag the annual
  reading refused).
- `debt_latest_10q` goes through the same debt checks as the 10-K debt (the S42 proofs and the S44 rules; capital leases
  before ASC 842 stay a 10-K rule). It is `null` with the 10-K reason when the 10-K debt is `null` (Harrow: 34.4 million
  before), with `debt_line_not_mapped` when the 10-Q balance sheet shows uncounted debt (OPKO: 6.4 million before, its
  convertible notes left out), and with the new reason `debt_10q_not_confirmed` when a 10-Q file the checks need cannot be
  read.
- The corrections now apply to every fiscal year that enters a calculation, including the earlier years read for the
  CapEx median and the scores: a fiscal year has the same values whatever `years` is asked (NextEra 2025 owner earnings
  were -12.3 billion with `years=5` and -10.6 with 10 or 15). A first
  request downloads two to three times as many documents as in 0.1.30.
- `sbc_method` is now a concise row field; detailed `sbc_lines` are `{tag, value}` objects like `capex_lines`. Dossiers
  name the SBC method and its lines, and the excess-cash method `securities_not_on_balance_sheet`.
- `vm_guide`: documents these reasons and the reason of a `null` `ttm_check.fcf_ttm` (`capex_not_confirmed` when the
  last year's capex was re-read on its investing lines).

### Performance
- A first request on an issuer is faster, with the same figures and the same SEC pace: fiscal years are corrected four at a
  time instead of one after the other, within one request each filing document is downloaded and parsed once, parsing no
  longer holds back the next request, and the lease data read in a filing are kept in the disk cache. Not everything is kept
  between requests: readable label files of a filing whose cash-flow statement has no investing total are read again by the
  next request (Amazon and GE 2009 and 2010, for instance). It stays slower than 0.1.30 because the corrections read more
  documents.
- SEC outage within one request: a document whose download failed is never asked again, only one request retries at a time
  (the others wait for its result), and once one download has failed for good no further retry is made and no further
  stock-based compensation, securities, capex or debt-rule document is asked for: those readings take the outage result
  (previous rule kept, or debt `null` with `sec_unavailable_debt_rules_not_applied`), as a failed read did before. Nothing of
  an outage is kept beyond the request or on disk.

### Documentation
- `vm_guide` (`financials.rows`) says what `net_income` is: the income available to common stockholders (diluted) when
  the filing tags it, else `NetIncomeLoss`, so for an issuer with preferred stock it can be below the consolidated net
  income. The value served does not change.

## [0.1.30] - 2026-12-14

Versions 0.1.28 and 0.1.29 were never published.

Rule frozen in REGISTER S39.1 before the code; measured per S39.4 (S39.5: passed).

### Fixed
- `vm_holdings_13f`: a 13F filed after 2023-01-03 that still reports its values in thousands (Baupost, 2026) was served
  1000x too low. A median value per share under 1 USD on at least 5 share lines now triggers a market check (the median
  alone is no proof: a dollar filing made mostly of warrants and rights has one too, DuPont Capital 2026). The 10 largest
  share lines are priced (CUSIP to ticker by OpenFIGI, no key; raw Alpaca close of the last session on or before the
  report date): median value per share / close between 0.0005 and 0.002 -> values x 1000, `value_units`
  `thousands_detected`, warning `thirteen_f_thousands_detected`; between 0.5 and 2 -> `dollars`; otherwise, or fewer than
  3 lines priced (no Alpaca key, no ticker, provider down) -> left as filed, `dollars_unconfirmed`, warning
  `thirteen_f_units_unconfirmed`. Each checked filing carries `unit_check`. `value_units` now takes the values `dollars`,
  `thousands_by_date`, `thousands_detected` and `dollars_unconfirmed` (it was a sentence), per period and per filing.
- New outside service: for a filing under check, the CUSIPs of its 10 largest share lines are sent to OpenFIGI
  (`api.openfigi.com`, no key, nothing about the user), cached 30 days.

## [0.1.27] - 2026-12-12

**Makes room in the tool descriptions. No computed figure changes** (replay of the 0.1.26 reference on 30 issuers: 0 gaps).
Rules frozen in REGISTER S36 before the code.

### Added
- `vm_guide`: the field-by-field specification of `vm_financials` and `vm_valuation`, by topic (`start`, `financials.*`,
  `valuation.*`), with no network call. Without a topic it lists them. Topic `start` gives the reading rules and what the server
  does not serve (holders of a company, 10-Q and 8-K text, segments).

### Changed
- The descriptions of `vm_financials` and `vm_valuation` go from 16,198 and 15,269 characters (client limit: 16,384) to under 3,000.
  They keep the reading rules (null with a reason, annual figures that can be months old, how to read `margin_of_safety`, the CapEx
  owner earnings leave out) and point to `vm_guide`. Their former text is served word for word by `vm_guide`; a test proves that
  the topics, put end to end, give the 0.1.26 descriptions back.
- Server instructions and the `buffett_review` prompt name `vm_guide`.

## [0.1.26] - 2026-12-12

**Says when the 10-K balance sheet is behind.** No computed figure changes except the trailing SBC below (replay of the 0.1.25
reference on 30 issuers: 33 values, all `quarterly.ttm.sbc*`). Rules frozen in REGISTER S35 before the code.

### Added
- `vm_valuation`: `epv_latest_10q_balance.equity_change_vs_10k` and `_pct`; warning `epv_10q_gap` when that gap is 10% or more
  (on 2026-12-12, Amazon -34%). The 10% mark is a reading convention, not a tested cut-off; it was chosen after seeing the gaps
  of the 30 reference issuers. It stays silent when the 10-Q equity is `null`, which is common (22 of 30).
- `vm_valuation`: `epv_detail.operating_margin_ttm` (published operating income / revenue of the last twelve months), with its
  period end and reason. Checked on 5 new issuers against the printed statements: 4 rendered, all 4 equal within 0.1 point.

### Changed
- `vm_financials`: `quarterly.ttm.sbc` is the labelled sum (`sum_of_4_quarters_mixed_tags`) when the four quarters are known but
  tagged differently, as `vm_valuation` already did; it was `null` with `mixed_tags`.

## [0.1.25] - 2026-12-12

**Makes the valuation readable and dated. No existing value changes** (replay of the 0.1.24 reference on 30 issuers: 0 gaps,
fields added only). Rules frozen in REGISTER S33 before the code.

### Added
- `vm_valuation`: `epv_detail` (median EBIT margin, median tax rate, revenue, NOPAT, discount rate) and `oe0_detail` (CapEx counted
  as maintenance, CapEx left out, free cash flow after SBC of the SAME fiscal year).
- `vm_valuation`: `epv_latest_10q_balance`: EPV equity with the cash and debt of the latest 10-Q. Example on 2026-12-12: Amazon
  356.6 billion on the 10-K balance sheet, 234.1 billion on the 10-Q of 2026-09-30.
- The description now says how to read `margin_of_safety` (-6.66: market cap is 7.66 times EPV equity).

### Known limits
- The first rule missed its coverage target (REGISTER S33.7: 4 of 10 issuers). The 10-K proofs are now also run on the 10-Q (S34),
  measured on 10 new issuers: 6 cash values rendered (needed 6), the 6 exact to the dollar against the printed balance sheet.
  On the 30-issuer reference, 16 give a cash value and 8 an equity value; the others are `null` with a reason.
- The NOPAT stays annual; debt issued after the 10-Q is not seen.

## [0.1.24] - 2026-12-12

**Fixes eleven frictions found by a stress test of the five largest US tech issuers on 0.1.23.** No valuation figure changes
(EPV, owner earnings, margin of safety, scores already computed): the changes are signals, new fields and fields that were null.
Rules are frozen in REGISTER S32 before the code; two thresholds (ttm_check, non_operating_gap) were chosen after seeing META and MSFT
and are not validated on a fresh sample.

### Added
- `vm_valuation`: `debt_latest_10q` (the debt reread in the latest 10-Q with the same definition: `value`, `method`, `reason`, `assumed_zero`,
  `change_vs_10k`, `change_vs_10k_pct`, `change_reason`); the change is null when a finance lease is counted 0 only in the 10-Q. It feeds no figure.
  `inputs.debt_as_of` and `inputs.debt_older_than_latest_10q`.
- `vm_valuation`: `ttm_check.sbc_ttm`, `sbc_ttm_method` (`ttm` or `sum_of_4_quarters_mixed_tags`), `fcf_after_sbc_ttm`; `oe0_vs_fcf_after_sbc`; warning
  `oe0_above_fcf_after_sbc` (owner earnings above 1.5 times the free cash flow after SBC, or that flow not positive).
- `vm_valuation`: `price_lag_days` and warning `price_not_latest_session` (Alpaca serves closed sessions only; market holidays are not modelled).
- `vm_financials`: `quarterly.*.non_operating_ratio`; `interest_expense` and `interest_expense_reason` on every concise row; `ppe_method` on detailed rows.
- `vm_insiders`: parameter `max_filings` (1 to 120, default 40); the description now carries the full list of exclusions.

### Changed
- `ttm_check.differs`: signs opposite, or the gap is 25% or more of the larger of the two free cash flows (it was 25% of the year's operating cash flow); META is now flagged.
- `non_operating_gap`: net income above 1.25 times operating income (it fired as soon as net income was above, e.g. MSFT at 0.5%).
- Beneish: net property and equipment also read from the tag that includes finance-lease right-of-use assets, labelled by `ppe_method`; two years with different
  definitions are never compared (`mixed_methods`). META's M-score is computable for five years. AMZN stays unknown (no SG&A line published).
- `capital_return` reasons name the missing field: `dividends_not_reported`, `buybacks_not_reported` (never a zero).
- `vm_insiders` `summary.basis` is a short sentence on each call.

### Known limits
- Debt issued after the latest 10-Q (8-K only) is invisible. `price_not_latest_session` can fire after a market holiday. Form 4 coverage over 24 months is partial for very active
  filers (META: about 9.5 months with 120 filings; `covered_since` and `complete` say so).

## [0.1.23] - 2026-12-12

**Banks, insurers, REITs and BDCs get their own accounting figures instead of one blanket "out of model" warning.** Nothing is
valued new (no target price, no class, no recommendation): the figures are read from the filings, and a family is shown only when
its figures held in a single pre-registered trial on 19 new companies (REGISTER S31.9, S31.10). No figure of a non-financial issuer changes.

### Added
- `vm_financials` and `vm_valuation`: the financial family of the issuer (`bank`, `insurer`, `reit`, `bdc`, `financial_other`), read from the
  latest 10-K. The warning `financial_sector_out_of_model` is replaced by `financial_bank`, `financial_insurer`, `financial_reit`,
  `financial_bdc` or `financial_other` (the `epv`, `oe0` and scores reasons keep the old code). A BDC is recognized whatever its SIC code.
- `vm_financials` block `financial` (a `sections` choice): the family's figures, each `{value, reason}`: tangible common equity, tangible book
  value per share, return on tangible equity, efficiency ratio (bank); equity with and without AOCI, return on equity, losses to premiums
  (insurer); Nareit FFO, FFO per share, dividends per share (REIT); NAV per share, net investment income (BDC). An unproven absence
  (preferred stock, goodwill, intangibles, gain on sale, real-estate impairment) never counts as zero: the XBRL instance document is read for
  it, and without that proof the figure is null with a reason (`preferred_unknown`, `tag_conflict`, `missing_prior_year`, ...).
  `vm_valuation` block `financial`: observed price ratios (`price_to_tbv`, `price_to_ffo`, `price_to_nav`), never a target.
- `vm_financials` of a BDC without annual revenue returns the `financial` block with `rows` empty and `reason` `no_annual_revenue`
  instead of the error `NO_ANNUAL_FINANCIALS`.

### Changed
- A BDC (recognized by its NAV tag, any SIC code) is now treated as a financial: its `epv`, `oe0`, margin of safety and scores are null with the reason
  `financial_sector_out_of_model`, as for banks, where 0.1.22 computed them under `sector_unknown`. No BDC is in the 30-issuer reference.

### Trial result (REGISTER S31.10)
- Insurer: 15 of 15 comparisons held, so its figures are shown. Bank (18 of 32), REIT (3 of 6) and BDC (3 of 6) fell short of 80 %:
  their values are null with the reason `family_not_validated` (REGISTER S31.10 lists every failing case). The causes are known (intangibles and
  preferred stock read from a tag that does not carry the printed amount, missing net-income-to-common tags, FFO without the
  noncontrolling-interest adjustments) and are left for a later version with a new trial.

## [0.1.22] - 2026-12-11

**One share-count check, now able to read issuers with several share classes, and two signals that say "look".** Before 0.1.22, an
issuer whose cover page prints one count per class (Alphabet, Nike, Ford, Meta) got `share_count_unchecked` or a refusal, and the
check lived in two places. Nothing else changes: no figure is recomputed.

### Changed
- `vm_valuation` (modes `price` and Alpaca): when the simple cover-page count is missing, in conflict or stale, the XBRL document of the
  latest 10-K or 10-Q is read; the facts `dei:EntityCommonStockSharesOutstanding` carried by the class axis, summed over two or more
  classes, confirm the share count if the sum is within 1.2x of the last 10-K's diluted count. `cover_shares` then shows the sum and the new
  field `cover_shares_basis` says `sum_of_classes` (or `cover_page`); the 1.10 `cover_shares_gap` warning applies to it. A stale simple cover count
  no longer refuses when the latest filing carries class facts. A sum that does not match (a class worth several shares, as at Berkshire)
  or an unreadable document changes nothing: market cap as before, `share_count_unchecked`.

### Added
- `non_operating_gap` on each quarter and on the `ttm` of `vm_financials` (operating income above zero and net income above it), and the
  warning of the same name; not for banks, insurers and real estate (SIC 6000-6799). A tax gain or a sold business triggers it too.
- `vm_valuation`: `ttm_check` compares the free cash flow of the last four quarters with `ocf - capex` of the last fiscal year, and the
  warning `ttm_differs_from_fiscal_year` (opposite signs, or a gap of 25% or more of that year's operating cash flow). No figure changes.

### Known limits
- The class sum adds every share class on the class axis: USA Rare Earth's 1.22 million preferred shares are counted with its common
  shares; New England Realty's units are not shares. Validated on 10 newly drawn multi-class issuers (REGISTER S30.11): the sum equals the printed
  cover page for 10 of 10.
- A non-confirming sum (classes not equivalent) lifts the 0.1.20 `stale_shares` refusal when a stale simple cover count existed: the market cap is computed with
  `share_count_unchecked`. A small non-economic class (Up-C) can raise `cover_shares_gap`. The validation of the sum was not blind (REGISTER S30.13).
- On the 30 reference issuers the two signals fire for 7 (`ttm_differs_from_fiscal_year`) and 10 (`non_operating_gap`).

## [0.1.21] - 2026-12-11

**The debt was too low for issuers whose balance sheet shows one current-debt line, and finance leases were sometimes counted
twice.** Up to 0.1.20 the current part of the debt was read only from `LongTermDebtCurrent` and the short-term borrowing tags; a
filing that tags its whole current-debt line as `DebtCurrent` (commercial paper, bank loans and current maturities together) had
that line partly or wholly missing. Among the 30 reference issuers: GE (debt 20.5 billion dollars for 2025 instead of 18.8;
`debt_payback` now `raised`), Ryan Specialty, Intel, NextEra, Alibaba, McDonald's (2023) and Alphabet's opening year (2015). Duke
Energy, Deere and Occidental place their finance leases inside their debt lines; 0.1.20 added them again (Duke: 576 million dollars
for 2025). Net cash, `net_cash_to_cap`, the EPV of equity, the margin of safety and `debt_payback` follow the debt.

### Fixed
- `DebtCurrent` replaces the current parts read when it is larger, only if the same filing proves it: a published debt total equals
  `DebtCurrent` plus the non-current part, or the filing's calculation places it under current liabilities or a debt total.
  Otherwise nothing changes and `debt_note` is `current_debt_unproven` (Chevron: a note subtotal taken before 9.9 billion dollars
  were reclassified to long-term debt).
- A finance lease the filing places inside the debt lines (its balance-sheet location lists) is no longer added twice; the amount is
  in `debt_leases_inside` and `net_cash_excl_finance_leases` removes it too.
- Twelve-week quarters (Costco, PepsiCo) are no longer rejected: `quarterly` and `ttm` are filled.

### Added
- `debt_note` and `debt_leases_inside` in each row of `vm_financials` (both forms).
- `vm_valuation`: `assumptions` (hurdle rate, terminal growth, horizon, EPV premium and discount rate, risk-free floor) and `inputs`
  (fiscal year end, accession, filing date, excess cash and debt used).
- Warning `sector_unknown` when the SIC code cannot be read (it used to be silent).

### Known limits
- Measured on 12 newly drawn filings (REGISTER S29.12): 10 exact or within 0.1 % of the printed balance sheet, but the measure
  failed its pre-registered bar. Hyatt moves 1 million dollars away (an untagged current-maturities line counts 0, so the current
  finance lease inside it is not seen); Dole stays 1.1 % below (bank overdrafts are read by no route). Published anyway by decision.
- The notes route (`notes_payable_checked`) does not use the lease locations.


## [0.1.20] - 2026-12-11

**Two defects found by trying 0.1.19 in Claude Desktop.** Nothing else changes.

### Added
- Warning `cover_shares_gap` in `vm_valuation`, in both price modes (with `price` and with Alpaca prices; Alpaca mode used to read no
  cover page at all): the cover-page share count is 10% or more above the last 10-K's diluted count (below the 1.2 refusal with `price`; no upper limit with Alpaca prices, where the 10-K count is split-adjusted first). The
  market cap is kept; it may be too low (Intel: 4.53 billion shares in the 10-K, 5.315 billion on the cover, market cap
  241 billion dollars instead of about 283). `cover_shares` and `cover_shares_filed` are now shown in Alpaca mode too.

### Fixed
- `ebit_discontinuity` is `unknown` (not `raised`) when no fiscal year has a known EBIT (Nike: 10 unknown years). One known year
  keeps the old rule: a missing or non-positive EBIT raises the flag.

### Known limits
- A cover count smaller than the 10-K's (buybacks) is not flagged. Banks and insurers still show the out-of-model warning only.

## [0.1.19] - 2026-12-11

**No gap is silent any more, and four fixes to `capex`.** Everything below only adds fields or corrects a `capex` the
0.1.18 withheld or inflated; a frozen reference of 30 issuers (2 calls each) shows no other change.

### Added
- `ebit_reason`, `nopat_reason`, `net_income_reason`, `ocf_reason`, `sbc_reason`, `equity_reason` on every annual row, and
  `diluted_shares_latest_basis_reason` on detailed rows: a `null` always says why (for example `no_interest_expense`
  for Nike, whose pre-tax result is known but whose interest expense is not).
- Quarterly `sbc` and `fcf` (operating cash flow minus capex of the same quarter, stock-based compensation not
  deducted), with their trailing-twelve-month sums (Amazon -46.9 billion, Alphabet 19.7, Meta 28.6 at 2026-12-10).
  `fcf` is `null` with `capex_not_confirmed` when the latest year's capex is not a plain tagged value.
- `graham.net_cash_excl_finance_leases`: net cash with the finance-lease liabilities left out of the debt (Microsoft
  2026: +36.5 billion, against -30.0 billion for `net_cash`). `null` with `finance_leases_not_separated` when the debt tag
  already includes them.

### Fixed
- Helen of Troy 2017-2026 `capex` (label "Capital and intangible asset expenditures") was withheld; NRx Pharmaceuticals 2024
  (zero spending) too; BXP 2023-2025 counted "investments in non-real estate investments" as capex (3.5 million too much in 2025).
- A fallback-tag `capex` whose label names software or intangibles is kept, with `capex_note: intangibles_only`, when it is
  the only investing line of the filing and equals the statement's total (WM Technology 2023-2025). The quarterly `fcf`
  of such a year stays unknown. The label rule is strict: securities, loans, digital assets or insurance premiums are never
  kept as `intangibles_only`.
- Quarterly `fcf` is `null` (`capex_not_confirmed`) when a quarter's capex comes from another tag than the last year's
  confirmed one. The trailing-twelve-month `sbc` (and `fcf`) is `null` with `mixed_tags` when the four quarters do not all
  use the same tag: 11 of 30 reference issuers lose their `ttm.sbc` (the quarters keep their values).

### Known limits
- Price mode refuses some issuers wrongly (Nike, Ford) because of an old cover page; Alpaca mode is not at fault.
- `ebit` is still unknown for some issuers (Nike, Occidental, GE).
- A negative `capex` read from a fallback tag is not filtered (Sativus Tech 2015, unchanged since 0.1.18).
- The S26 rule was confirmed on 4 issuers seen before and 1 new one (VNUE 2017); the measure found few new cases.

## [0.1.18] - 2026-12-11

**Fixes wrong `capex` figures and explains missing ones.** Until now the cash-flow tags
`PaymentsToAcquireProductiveAssets` and `PaymentsToAcquireOtherPropertyPlantAndEquipment` were taken as `capex`
without looking at what the line holds: some filings put an acquisition, an intangible or only a part of their
spending there. Every earlier version is affected.

### Fixed
- A `capex` taken from one of those two tags is checked against the label printed on its cash-flow line, and replaced
  by the sum of the statement's capital-spending lines, or set to `null` (`capex_reason` `partial_line` or
  `not_capex_line`), or kept with `capex_note: unconfirmed_line` when the label is doubtful. Examples: Vertex 2024 showed
  71.8 million (its acquisitions), now 65.8; Ryan Specialty 2025 showed 3.0 million, now 68.0; Permian Resources 2025
  showed 13.7 million, now 1,979.6.
- A file the SEC does not serve (server error, timeout, missing) no longer fails the whole call: only the field that needs it
  (`capex`, `excess_cash`) is `null`, with the reason `source_unavailable`.

### Added
- `capex` read in the filing's own cash-flow statement when no tag gives it: the lines must add up to the statement's
  investing total, each line is classified by its tag and its printed label, and a business acquisition on its own line is
  never counted (NextEra 2019 leaves out Gulf Power). NextEra now has all 10 years; Verizon, Phillips 66 and NVIDIA gain
  several. New row fields `capex_method`, `capex_note`, and in detailed rows `capex_lines`.
- `capex_reason` and `debt_reason`: no gap is silent any more. Visa 2017-2018 and Intuit 2017 show debt `null` with
  `unclassified_borrowings` (borrowings exist under tags the server cannot total).

### Checked
- On 600 companies never read before (4,479 fiscal years): 172 years gained, 13 replaced, 34 set to `null`, 332 confirmed,
  36 kept with a note; no `capex` from the main tag changed. Compared with the printed cash-flow statements: the 15 gained
  and the 7 replaced values were right; 5 of the 7 old values were wrong. Of 12 values set to `null`, 8 were right to go
  and 3 had been the company's whole capex (NRX 2024, WM Technology 2025, Helen of Troy 2026): the check allowed 2.
- A first version that read the lines by tag name only was measured on 600 other companies and failed the printed check
  (3 wrong values out of 15: intangible assets counted as capex); it was not published.

### Known limits
- About one year in five without a `capex` is recovered; real estate, rental fleets and lines net of proceeds stay `null`.
- Software or intangibles on their own line are not counted, so a company that reports only capitalized software can show `null`.
- A line labelled like an investment can be counted (BXP 2025: 3.5 of 1,243 million). The two checks described above do not
  apply to `capex` from `PaymentsToAcquirePropertyPlantAndEquipment`, whose partial lines are not seen.
- NextEra's `capex` includes its subsidiaries' investments and nuclear fuel (`includes_investments`).

## [0.1.17] - 2026-12-11

**Fixes wrong figures.** Some filings tag their share counts in thousands or millions as if they were
units. McDonald's reports 716.4 diluted shares, so `vm_valuation` gave it a market cap of 202,239 USD
instead of 202 billion, with no warning. Every earlier version is affected.

### Fixed
- Share counts, yearly and quarterly, are checked against two proofs from the same filing: net income /
  diluted EPS, and the cover-page share count. When both give the same factor (1,000 or 1,000,000, either
  way), the count is corrected. When the count is contradicted but the two proofs do not agree, it is
  `null` with `shares_scale_suspect`, unless a later 10-K gives a proven one.
- A fiscal year that ends after the filing date of its own annual report is no longer returned (Tarena /
  VisionSys 2023); it shows as a gap in `history_gaps`.
- A computed market cap under 1,000,000 USD for a company with more revenue than that is `null` with
  `implausible_market_cap`. A `market_cap` you pass is always used as is.

### Added
- `vm_financials` rows: `shares_method` (`tagged_rescaled_1e3`, `tagged_rescaled_1e6`...) and
  `diluted_shares_latest_basis_reason`. Quarters use the method `reported_3m_rescaled_1e6`.
- `vm_valuation`: `market_cap_reason` can be `shares_scale_suspect` or `implausible_market_cap`.

### Checked
- On 400 companies never read before (2,462 fiscal years): 28 years corrected, 9 set to `null`, no other
  figure changed. The 10 corrections compared with the printed reports were all right.

### Known limits
- Some counts that were off are now `null` rather than corrected, when the filing has no single cover-page
  count (Tempus AI, Nova 2025, PDD 2024): pass `market_cap` to `vm_valuation`.
- A wrong count in a filing that gives neither proof is not seen, nor is an error by another factor. A
  count taken from a later 10-K can be rounded to the million.

## [0.1.16] - 2026-12-10

Version 0.1.15 was never published: a check against printed balance sheets found a false zero.

### Added
- `excess_cash` is now known for many companies where it was `null` with `unclassified_securities`,
  NextEra among them. When the filing's notes mention securities, the server reads the calculation
  structure of the balance sheet published in the same filing: the lines that add up to current
  assets. Their sum must match the total (0.01 %) and include the cash already read, and every
  nonzero line must be recognized: a securities line is added to cash; if all nonzero lines are
  recognized as something else (receivables, inventory, taxes...), securities are zero. A failed check, or a
  line that is doubtful (deposits, bonds, funds...) or not recognized, leaves the value `null`.
- `vm_financials` rows: `securities_method`; detailed rows add `securities_lines` (tag and value).
- `securities_note` on a zero read from the balance sheet structure: `possibly_in_other_lines` when a line such as
  "prepaid and other current assets" is not empty and the filing holds placements of at least 3 % of current
  assets. The zero stays, the note says it is doubtful. Caterpillar: time deposits sit inside that line, so its
  zero is wrong and noted. NextEra is noted on all its years too (its fund is a decommissioning fund outside
  current assets, which the filing's data cannot tell apart), so treat its `0` securities as probable, not proven.
- Every tool announces a title and that it is read-only, and every parameter carries a description, so
  clients can show them and ask for fewer confirmations.

### Changed
- Yearly figures that were already known do not change. Figures built on several years do, when years
  that were unknown now count: the median ROIC excluding cash of Visa covers 7 years instead of 1.
  Figures that depend on excess cash (equity EPV, margin of safety) may become available.

### Known limits
- Lines are recognized by their tag name. Securities reported inside "other current assets" are not
  seen, even when that line is large; `securities_note` flags many of these zeros but a missing note proves nothing.
  A securities amount read (`balance_structure`) may be partial for the same reason. On that path, term deposits and investments labelled
  "restricted" leave the value `null`. The older check that comes first (`none_reported_instance`) does
  not know every tag: a deposit under an unusual tag can still be missed. Balance sheets without a current assets total (banks, Berkshire Hathaway) stay `null`.

## [0.1.14] - 2026-12-10

**The default answer of `vm_financials` changes in this version.** Its `scores` block is now a
summary: each score, its reason and `components_known`. A program that reads `criteria`, `x1` to
`x4` or `indices` must ask for `sections=["scores"]` (or `response_format="detailed"`, unchanged).
No figure changes.

### Added
- `vm_financials`: `sections` chooses the blocks to return; the others are named in
  `sections_omitted`. `scores.detail` says `"summary"` or `"full"`.
- `vm_filings` and `vm_insiders`: `page`, with `page`, `pages` and `reason` in the answer. Filings
  beyond the 40 most recent could not be listed before without narrowing the request.
- The server announces its version when a client connects.

### Changed
- Every tool returns compact JSON text, without indentation: 20 to 40 % fewer characters for the same
  data (almost no change for the filing text of `vm_passages`). With the summary, the default `vm_financials` answer goes from about 69,000 characters to
  about 24,000 (MSFT, GOOGL, NEE, KO). Claude Code saves to a file, instead of showing, a text
  result longer than 50,000 characters.
- The 150,000-character limit is measured on the text actually sent.

## [0.1.13] - 2026-12-10

**Displayed figures change in this version.**
- Revenue is replaced for some issuers, when the filing's own income statement proves another
  total. Among the 35 issuers measured: NEE, GM, CNC, KMI, DUK, D and EXR (GM 2025: 167,971 ->
  185,019 $M). Every ratio that uses revenue changes with it.
- Debt shown as 0 until now is null for issuers that tag their borrowings only by segment or
  entity (GM and BRK-B among the 39 issuers measured). What needs debt is then null or unknown:
  ROIC, net cash, the `debt_payback` flag, and in `vm_valuation` the EPV equity and the margin of
  safety (for BRK-B, an insurer, these two were already null).

### Fixed
- Revenue: the usual tags could give revenue from contracts with customers only, not the
  total. It is replaced by the total tagged in the same filing (`Revenues` or
  `RegulatedAndUnregulatedOperatingRevenue`) when operating income and costs add up for that total
  (within 0.5 %, or the difference is explained by the reported gain or loss on asset disposals)
  and not for the usual figure. Without that proof, revenue is unchanged.
- Quarterly revenue and its trailing-twelve-month sum: when the latest fiscal year was corrected
  (or filled) this way, they are read in that same tag only, null with `not_reported` (sum:
  `incomplete_quarters`) when the 10-Qs lack it.
- Debt tagged only with a dimension is null with `debt_method` `borrowings_only_by_dimension`,
  no longer 0.
- `excess_cash`: restricted cash is no longer taken for an unclassified security (e.g. DIS).
- `trends`: `declines` and `pairs_compared` now compare consecutive fiscal years only, never
  across a missing year.
- A filing whose XBRL instance cannot be read leaves the fields that need it null instead of
  failing the tool. Network errors still fail the call.

### Added
- Fiscal years the usual revenue tags lack, when the filing proves them: regulated revenue (e.g.
  NEE 2016 and 2017, DUK 2017) and net sales of goods (e.g. KO before 2016, seen with `years`
  above 10). An added year enters the window, so an older one can leave it, and it enters the
  CapEx/revenue median behind owner earnings.
- Debt made of notes payable (e.g. ORCL), checked against the combined total of the same filing:
  `debt_method` `notes_payable_checked`.
- Cash from the total that includes restricted cash, less the restricted parts, when cash itself is
  not tagged (e.g. CVX, SBUX).
- `vm_financials`, per fiscal year: `revenue_method` (`chain`, `proven_total`,
  `goods_net_proven`), `revenue_doubtful` (the revenue kept is not proven and the same filing
  publishes another total) and `excess_cash_reason` (`unclassified_securities`, `not_reported`).
  Detailed rows add `cash_method` (`tagged`, `total_minus_restricted`) and the XBRL tag read, in
  `sources.revenue.tag` and `sources.cash.tag`.
- `vm_financials`: `history_gaps` lists the pairs of consecutive fiscal year ends more than 400
  days apart, as `{after, before}`, with the warning `fiscal_year_gap`.
- Reason and warning `mixed_revenue_definitions` (`vm_financials`, `vm_valuation`): a figure whose
  own years include both a corrected and a doubtful revenue is not computed. This covers the EPV, owner
  earnings (so their yield and the implied growth), the revenue and operating margin trends,
  `revenue_cagr`, and the flags `capex_surge` and `rd_intensive` (`unknown`). The Piotroski
  criteria `gross_margin_up` and `asset_turnover_up` and the Beneish indices `dsri`, `gmi`, `sgi`
  and `sgai` are null with `mixed_methods` when they compare two such years. In `vm_financials`,
  `owner_earnings_maint_est` is then null without a reason field.

### Changed
- Research command line (`vm`, not part of this package): `vm flags`, `vm value` and `vm analyze`
  use the new rules, so `vm analyze --out` can overwrite a card of the same ticker and date with
  different figures. The frozen backtests keep the old rules.

### Known limits
- Revenue that the filing does not prove is unchanged (e.g. SRE, CVX), and marked
  `revenue_doubtful` when the filing publishes another total. Doubtful years with no corrected year
  among them are still compared and combined.
- Issuers whose current securities cannot be classified keep a null `excess_cash` (e.g. NEE).
- A company that repaid its segment-tagged debt, or that tags the debt of an entity it does not
  consolidate, can lose a true 0.

## [0.1.12] - 2026-12-09

### Fixed
- `vm_valuation` with `price`: a stock split between the filing date of the last 10-K's share
  count (`shares_filed`) and `as_of` is no longer silently priced on mixed bases. When Alpaca keys
  are set and the cover-page checks leave a market cap computed, Alpaca daily bars are read for
  splits alone. A split factor other than 1 makes the market cap null with reason
  `split_since_last_10k` (pass `market_cap` instead). `split_factor` is a new key in every
  mode: the factor read in price mode, the factor applied in Alpaca mode, null when not read
  or with `market_cap`. When the check cannot run (no or refused Alpaca keys, an Alpaca or
  price-data error, no answer within 20 seconds, a price series that does not cover the
  period) the market cap is computed as before and the warning `split_unchecked` is added; an
  Alpaca error never fails the tool in this mode. With `market_cap`, Alpaca is still never
  called.
- `vm_financials`: `years_note` no longer claims that fewer fiscal years "were filed in XBRL"
  (wrong for issuers whose older years carry a revenue tag outside the chain, e.g. KO before
  2016); it now says only N fiscal year(s) "could be read from SEC XBRL data".

### Added
- `vm_insiders`: `summary.coverage` = `{covered_since, filings_matched, filings_examined,
  complete}`, a copy of the bounds already returned; `complete` is true when the whole window
  was read and false when a filing was unreadable (`unreadable_filings` not empty).
- `vm_valuation`: `epv.missing_inputs` lists which of `excess_cash` and `debt` could not be read
  when the reason is `missing_balance_sheet` (empty otherwise).
- Error codes `OUT_OF_SCOPE` (IFRS issuer), `NO_ANNUAL_FINANCIALS` (no annual revenue in XBRL,
  or no SEC company-facts file, e.g. a fund or ETF) and `LICENSED_SERIES_DISABLED` (a licensed
  FRED group requested without `VM_ALLOW_LICENSED_SERIES=1`). They replace `INVALID_PARAMS`
  (licensed group), `NO_RESULTS` (missing company-facts file) and `XBRL_ERROR` (IFRS issuer, no
  annual revenue). When the first XBRL filing is less than 730 days before `as_of` (or today),
  the `NO_ANNUAL_FINANCIALS` message notes that the history may sit under a former SEC
  registrant.

### Changed
- `vm_passages` and `vm_check_quote`: `section` is read without regard to case or edge spaces;
  the response gives the canonical form.
- `vm_holdings_13f`: `min_value_usd` now also filters the four lists of `changes`
  (`new_positions`, `exited_positions`, `increased`, `reduced`) after the comparison, which is
  still made on all positions; a row with no value is kept and `changes.counts` still counts
  every change.
- `vm_valuation`: a null `oe0` for an issuer in SIC 6000-6799 now carries the reason
  `financial_sector_out_of_model`, like the EPV.
- `vm_financials`: the `debt_method` text now says that finance-lease liabilities are added to
  the debt value in the `excl_finance_leases` case.
- README: error codes, the three market cap sources of `vm_valuation`, how to update with `uvx`.

## [0.1.11] - 2026-12-09

### Changed
- `vm_financials`, `quarterly` block: a derived quarter (`ytd_difference`, `fy_minus_9m`) is no
  longer null with `mixed_tags` when one XBRL tag of the chain carries both year-to-date figures
  filed by `as_of`; the difference is then taken within that single tag (the one whose later
  filing is the earliest, then chain order), never across two definitions. One term may then
  come from a later filing than the quarter's original report (possibly restated): compare the
  filings in the sources.

## [0.1.10] - 2026-12-09

### Added
- `vm_financials`: the `capital_allocation` block gains `buybacks_to_fcf` (buybacks / (operating
  cash flow - capex)), known for issuers that tag no dividend, null with a reason
  (`missing_input`, `non_positive_denominator`).

## [0.1.9] - 2026-12-09

### Added
- `vm_financials`: the `scores` block gains `beneish`, the Beneish (1999) M-score per fiscal year.
  Eight indices (`dsri`, `gmi`, `aqi`, `sgi`, `depi`, `sgai`, `lvgi`, `tata`), each with `value`,
  `current` and `prior` (`tata` has `value` only), null with a reason (`missing_input`,
  `missing_prior_year`, `non_positive_denominator`, `mixed_methods`). `score` is null with
  `incomplete_components` unless all eight are known. `beneish_reference` (-1.78), the paper's
  cut-off, is shown for reading only and is compared with nothing. Not computed for financial
  issuers (`financial_issuer`).
- `vm_financials`, detailed rows: `receivables`, `ppe_net`, `depreciation`, `sga`, null with a
  reason (`receivables_reason`, `ppe_net_reason`, `depreciation_reason`, `sga_reason`), plus
  `depreciation_method`, `sga_method` and `receivables_method` (trade receivables or all
  receivables; `dsri` is null with `mixed_methods` when it changes between the two years). A tag
  conflict on these fields never fails the report nor shortens the history.

### Known limits
- Departures from the paper: total debt instead of long-term debt in `lvgi`; depreciation and
  amortization when depreciation alone is not tagged; selling plus general and administrative
  expenses when SG&A is not tagged as one line; net income as reported; `tata` computed from the
  cash-flow statement (the authors' 2013 version), not the 1999 balance-sheet accruals method.
- The score is null whenever one index is unknown.
- Not computed for financial issuers.
- The model was estimated on 1982-1992 data.

## [0.1.8] - 2026-12-09

### Added
- `vm_financials`: annual fields `total_assets`, `retained_earnings`, `gross_profit` and, in
  detailed output, `cost_of_revenue`. When no gross profit is tagged, `gross_profit` is revenue
  minus cost of revenue from the same filing (`gross_profit_method` in detailed output). Null with
  a reason, never 0 (`total_assets_reason`, `retained_earnings_reason`, `gross_profit_reason`,
  in concise and detailed output).
- `vm_financials`: a `scores` block, per fiscal year. Piotroski F: nine criteria, each with
  `point`, `reason`, `value` and `prior_value`; `score` is null with `incomplete_components`
  unless all nine are known. `prior_value` is the prior year's figure, except that `roa_positive`
  and `cfo_positive` have none and `accrual` compares two figures of the same year (`value` = cash
  flow from operations / opening total assets, `prior_value` = ROA of that year). Altman Z'' (emerging-market form) with `x1` to `x4`. The published
  reference cut-offs are shown for reading only and are compared with nothing. Not computed for
  financial issuers (`financial_issuer`).
- `vm_valuation`: `altman_z`, the 1968 Altman Z at the given price, with `x1` to `x5`,
  `reference_lower` (1.81) and `reference_upper` (2.99), for reading only.

### Known limits
- Departures from the papers: net income as reported, total debt instead of long-term debt (with
  a zero-debt rule), the diluted share count instead of equity issuance, and an EBIT field.
- A Piotroski score is null whenever one criterion is unknown; this is frequent when the debt of
  one fiscal year is unknown.
- Scores are not computed for financial issuers.
- The 1968 Z was fitted on manufacturers.

## [0.1.7] - 2026-12-09

### Added
- `vm_financials`: `dividends_paid` and `buybacks` per fiscal year, the cash-flow statement amounts
  as tagged; null with `dividends_paid_reason` / `buybacks_reason` (`not_reported`,
  `tag_conflict`), never 0 for an issuer that tags none. A tag conflict on these fields never
  fails the report nor shortens the history.
- `vm_financials`: a `capital_allocation` block, per fiscal year: `payout_ratio` (dividends paid /
  net income) and `shareholder_return_to_fcf` ((dividends paid + buybacks) / (ocf - capex)); null
  with `missing_input` or `non_positive_denominator`.
- `vm_financials`: a `trends` block over the fiscal years returned, for `revenue`,
  `operating_margin`, `roic_total` and `roic_ex_cash`: median of the first half of the known
  years, median of the last half, their `change`, and `declines` out of `pairs_compared`; all null
  with `insufficient_years` under 4 known years. `revenue_cagr` runs between the first and last
  known years. Descriptive figures only: no threshold, no verdict.
- `vm_valuation`: `capital_return` with `dividend_yield`, `buyback_yield` and `shareholder_yield`
  (their sum) on the last fiscal year; null with a reason when an input or the market cap is
  missing, or `non_positive_market_cap` when the market cap is 0 or negative.

### Known limits
- Amounts are as tagged: the XBRL tag can change from one fiscal year to the next, and
  `PaymentsOfDividends` may include preferred dividends.
- Detailed sources give the filing, not the XBRL tag.
- A 0 tagged only as a comparative in a later 10-K is null before that filing (point in time).
- The yields use the last fiscal year, not the trailing twelve months.

## [0.1.6] - 2026-12-09

### Added
- `vm_financials`: a `quarterly` block, separate from the audited fiscal years: the last 4 fiscal
  quarters known at `as_of` and their trailing-twelve-month sum (`ttm`) for `revenue`,
  `operating_income`, `net_income`, `ocf`, `capex` and `diluted_shares`. 10-Q figures are
  unaudited and periods are identified by their dates. Each value states its method
  (`reported_3m`, `ytd_difference`, `fy_minus_9m`) and the filings it comes from. `ttm` is null
  with `incomplete_quarters` if a quarter is missing. Nothing in the block feeds the metrics,
  the flags or `vm_valuation`.
- `quarterly` reasons: `foreign_annual_filer` (20-F issuers file no 10-Q), `no_quarterly_data`,
  `not_computed`. Warning `share_count_jump` when two consecutive quarters differ 1.2x or more;
  `diluted_shares_latest_basis` is null with `split_basis_unknown` for a 10-Q filed between a
  split and the annual filing that first shows it.

### Known limits
- Banks whose 10-Qs tag no revenue concept of the chain (for example JPM) get
  `no_quarterly_data`.
- When the 10-K tags annual revenue under a different concept than the 10-Qs, Q4 (`fy_minus_9m`)
  is null (`mixed_tags`) and the TTM revenue stays null while that Q4 is in the window (for
  example GOOGL 2021-02 to 2023-01, NVDA 2021-03 to 2023-02).

## [0.1.5] - 2026-12-09

### Added
- `vm_valuation`: a `graham` block with Graham's ratios for the latest fiscal year: `net_cash`,
  `net_cash_to_cap`, `current_ratio`, `ncav`, `ncav_to_cap`, `pe`, `pb`, `pe_x_pb`, each with a
  `*_reason` when null. Graham's published marks (`ncav_to_cap_reference` 1.5 and
  `pe_x_pb_reference` 22.5) are shown for reading only; nothing is compared. `pe_price` is the
  implied price (`pe_price_basis` "implied_price"); `rd_intensive` gives the status of that red
  flag. The block is also returned for SIC 6000-6799, where `epv` is null.
- `vm_financials` and `vm_valuation`: `latest_10q` and `latest_10q_reason`. `latest_10q` is the
  most recent 10-Q filed on or before `as_of`, after the annual filing of the latest fiscal year returned, for a period
  ending after that fiscal year. It only signals that fresher unaudited figures exist; every figure
  still comes from annual filings. It is null with reason `foreign_annual_filer` or
  `none_filed_after_last_annual`.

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
