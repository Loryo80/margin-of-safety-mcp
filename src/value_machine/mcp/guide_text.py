"""Textes du guide (``vm_guide``, 0.1.27, REGISTER S36) : rien que des constantes.

Les sujets ``FINANCIALS_*`` et ``VALUATION_*`` sont des morceaux CONTIGUS des descriptions 0.1.26 de
``vm_financials`` et ``vm_valuation``, deplaces mot pour mot (S36.2) : mis bout a bout dans l'ordre, ils
redonnent la description d'origine (``tests/test_mcp_guide.py``). Ne pas les retoucher sans regle nouvelle.
Les retouches posterieures (0.1.31) sont enregistrees dans
``tests/fixtures/mcp_guide_edits_*.json``, defaites avant la comparaison.
"""
from __future__ import annotations

START = """\
Margin of Safety is a read-only research server: Python computes from SEC filings, FRED and prices; you read and explain; the user judges. It gives no recommendation, rating or class.
Order for a company: vm_company (identity), vm_financials (10 fiscal years, metrics, flags, scores), vm_valuation (price-based figures), vm_filings / vm_insiders (sources), vm_passages then vm_check_quote (the 10-K's own words, each quote verified).
Reading rules that hold everywhere:
- Missing data is null with a reason, never 0. A reason describes the filing; it is not an error to retry.
- Every number comes from a tool, never from memory. Each one traces to a filing (form, filing date, accession number) in the detailed format.
- Yearly figures, metrics, flags, scores, EPV and owner earnings come from annual filings (10-K, or 20-F in US GAAP). Quarterly figures are unaudited and feed no metric; when a newer 10-Q exists, the answer says so and shows what it changes.
- A flag or score that cannot be computed is unknown, never clear.
- Published cut-offs (Graham, Piotroski, Altman, Beneish) are shown for reading only: the server compares nothing and gives no verdict.
- as_of (YYYY-MM-DD) makes vm_financials, vm_valuation, vm_screen, vm_company_sheet, vm_prefilter, vm_passages and vm_check_quote point in time: nothing filed after that date is read. The other tools have no as_of and answer as of today.
Not served, so do not infer it: who holds a given company (vm_holdings_13f takes the CIK of ONE manager and lists its positions; there is no lookup by issuer); the text of 10-Q and 8-K filings (vm_filings lists them with their URLs and 8-K item codes); segment data; a debt maturity schedule; debt issued after the latest 10-Q.
Field-by-field specification: topics financials.* for vm_financials and valuation.* for vm_valuation. Call vm_guide without a topic for the list.
"""

FINANCIALS_OVERVIEW = """\
SEC XBRL financials with Buffett metrics and red flags: 10 fiscal years by default.
        One more year is read for the opening balance of the first ROIC,
        and up to 10 earlier fiscal years (SEC company facts only) for the CapEx median and
        capex_surge. years: 3..15; years beyond 10
        are not verified against printed 10-Ks. as_of: YYYY-MM-DD, nothing filed after it is read (point in time). An issuer with no annual revenue tagged in USD, whose accounts are in another currency or which files its annual report on Form 40-F, is refused with UNSUPPORTED_FILER (IFRS filers: OUT_OF_SCOPE). Others that report in another currency, or have moved to IFRS, can be served from the USD translation or from older us-gaap years in their filings, unmarked.
        concise: key fields per year; detailed: every field with its source filing.
        sections: which blocks to return, any of rows, buffett, flags, quarterly,
        capital_allocation, trends, scores; the blocks left out are named in sections_omitted
        Omitted: all blocks, with a summary of the scores (scores.detail is
        "summary": each score, its reason and components_known; reason incomplete_components means the
        cause of each gap, mixed_methods included, is in the full scores). For the criteria, ratios and
        indices described below, ask sections=["scores"] or detailed (scores.detail is "full",
        unless the answer is truncated).
        Missing data is null with a reason, never 0. Revenue and debt, 0.1.38: revenue_method "statement_total" is the total printed on the filing's income statement, read from its calculation and instance; it replaces a revenue-from-contracts figure the proof in financials.rows did not prove (within 0.5 % of the figure kept, only the method changes), revenue_doubtful is then false and a gross profit computed from revenue and cost is rebuilt. sources.revenue.tag is the local name of a us-gaap element, and the qualified name prefix:Name of an extension element. It counts as proven_total for mixed_revenue_definitions and for the quarterly tag; the quarterly figures are not corrected this way. debt_reason and excess_cash_reason "balance_sheet_not_in_filing": the filing read has no balance sheet at that date, so an absence proves nothing: debt or securities stay unknown, never 0. Amounts are also checked against the printed statements of the annual filing: a revenue-from-contracts figure that is a proven part of the printed total revenue is replaced by that total (statement_total); a total that only adds a legal settlement to the figure kept is not used; a cash figure tagged Cash that the balance sheet does not print is replaced by the restricted-cash total less its restricted parts, else null; current securities already inside the cash line are not added again (excess_cash null, "unclassified_securities"). An issuer outside SIC 6000-6799 whose last 10-K reports both deposits and net interest income has the family bank.
"""

FINANCIALS_ROWS = """\
debt_method, the debt definition
        used: "incl_finance_leases" (the tag already includes them),
        "excl_finance_leases" (leases added from their own tag),
        "noncurrent_components" (rebuilt from tagged parts), "notes_payable_checked" (notes
        payable plus current debt, matched to the filing's combined total, plus
        finance leases), "none_reported_instance" (no borrowings: 0) or "unavailable"; suffix
        "_later_filing" when a later 10-K supplied the value. debt_components lists the parts
        that sum to the debt; operating leases are never debt. A current debt line
        (DebtCurrent) above the current parts replaces them if the filing proves it
        (matching total or calculation). debt_note: null, current_debt_unproven (parts kept),
        current_debt_disagrees (line smaller), current_debt_conflict, current_debt_may_include_leases
        (maybe double), finance_lease_location_unclear or current_debt_line_unproven (a short-term debt line shown on the balance sheet but not proven by its calculation: not added, value kept). Current credit lines, loans, notes and other short-term borrowings that the balance sheet's calculation places under current liabilities are added to the debt (see debt_components); LineOfCredit, a note figure, never is. When the balance sheet places the noncurrent debt under the line that includes finance leases, that line is used (incl_finance_leases). The two balance-sheet proofs above (added current lines, switch to the line that includes finance leases) and the printed debt below apply only when the filing has exactly one balance-sheet role; the other debt checks (a current part counted twice or missing, a finance lease already inside, capital leases before ASC 842) still apply with several. Whatever the method, when the balance sheet shows more debt than was counted (by more than 0.5 %), or proves a different debt, the debt is the sum of its printed debt lines plus the finance leases outside them (debt_method balance_sheet_lines), only if every line is proven; otherwise it is null with debt_reason debt_line_not_mapped. Other null reasons: current_debt_duplicate_unclear (a current part maybe counted twice), current_debt_line_unproven, finance_lease_location_unclear (a finance lease maybe already inside), sec_unavailable_debt_rules_not_applied (the SEC did not answer while the filing was read: the debt checks were not applied; not kept in any cache, ask again later). A current part of long-term debt held outside the debt lines stays in the debt; other short-term borrowings held there do not. Capital leases of annual filings before ASC 842 are added once when the filing shows they are outside the debt. Two more notes: finance_leases_inside_amount_unknown (the debt includes finance leases of an unpublished amount) and capital_lease_location_unknown (a capital lease of 0.5 to 5 % of the debt, place unknown: not added, value kept). debt_leases_inside: finance leases already
        in the debt lines. "borrowings_only_by_dimension": borrowings tagged
        only by a dimension (segment, entity), so debt is null, never 0.
        Each year also carries revenue_method: "chain" (the usual revenue tags), "proven_total" (an income-statement total replaces the usual figure: the filing's operating income, costs and revenue add up for it within 0.5 %, or the gap is the gain or loss on asset disposals; also given to a year the usual tags lack, filled from the regulated-revenue total on the same proof), "goods_net_proven" (a year the usual tags lack, taken from the goods-net-sales tag after gross profit plus cost of sales matched it) or "statement_total" (see financials.overview). Detailed rows give sources.revenue.tag and sources.cash.tag. Revenue's definition can change between years: read revenue_method. revenue_doubtful is true when the revenue kept comes from a revenue-from-contracts tag the check above does not prove, while the same filing publishes another total (more than 0.5 % apart, or conflicting). A figure whose own years include both a proven_total and a doubtful year is not computed (mixed_revenue_definitions): the revenue and operating_margin trends and revenue_cagr are null, capex_surge and rd_intensive unknown; gross_margin_up, asset_turnover_up, dsri, gmi, sgi and sgai are null with mixed_methods; owner_earnings_maint_est is null without a reason field (an input is missing, or the years of its CapEx/revenue median are mixed). Limit: a sole published contract revenue is not flagged, even if partial; doubtful years beside older totals with no proven_total year are still compared. excess_cash_reason explains an unknown
        excess_cash: "unclassified_securities" (cash is known, but a securities item of the
        filing is not classified and the balance sheet structure does not settle it) or
        "not_reported" (the filing does not report it, or its XBRL instance could not be read).
        securities_method (where current securities come from): "tagged", "cash_and_short_term"
        (published subtotal), "none_reported_instance" (zero: no tag known as a security; an unusual
        deposit tag can be missed), "balance_structure" (a line of the filing's own current assets
        sum), "balance_structure_zero" (that sum matches its total and every nonzero line is
        recognized as something else), "not_on_balance_sheet" (zero: the tagged securities item is a note figure, not on the filing's only balance sheet, whose current assets show no other investment line, for a balance-sheet date that filing prints; a listed item shown there replaces it, as "tagged") or null (unknown). securities_note "possibly_in_other_lines"
        marks such a zero when a line like "prepaid and other current assets" is not empty and
        placements reach 3 % of current assets: doubtful. Limit:
        securities inside "other current assets" are not seen. Detailed rows add securities_lines
        and cash_method: "tagged" or "total_minus_restricted" (total cash less restricted parts,
        when cash itself is not tagged).
        shares_method: "tagged" (as filed); "tagged_rescaled_1e3" / "_1e6" ("_1e-3", "_1e-6" the
        other way) when the filing tags thousands or millions as units (McDonald's: 716.4) and both
        its own net income / diluted EPS and its cover page give that factor; "implied_ni_over_eps";
        "_later_filing" when read in a later 10-K; "shares_scale_suspect" (null: contradicted, no
        factor proven); "diluted_shares_implausible" (null: <= 0, or under half its filing's basic count); "_basic_and_diluted": from BasicAndDiluted tags, in a filing without diluted tags. diluted_shares_latest_basis_reason says why it is null. eps_split_factor (detailed rows)
        carries the diluted EPS of that filing to the latest split basis; eps_split_factor_reason:
        split_factor_unknown when a split link between two consecutive annual filings is not proven by restated
        shares or EPS (then every older filing has a null factor, never 1), else the reason of eps_diluted. Limit: a wrong count
        with neither proof is not seen. Quarters use "reported_3m_rescaled_1e6", same
        proofs.
        capex_method: how capex was read (tagged; tagged_plus_cash_flow_lines or cash_flow_lines: re-read on the filing's investing lines, in capex_lines; or summed from the cash-flow statement with acquisitions on their own line left out); capex_line_unclear: a doubtful or unbalanced investing section; capex_note: includes_investments, unconfirmed_line (doubtful printed label, value kept) or intangibles_only (software or intangibles on the only investing line, value kept); capex_reason and
        debt_reason
        say why capex or debt is null (values: README);
        net_income is the income available to common stockholders (diluted) when the filing tags it, else
        NetIncomeLoss: for an issuer with preferred stock the available-to-common figure is below the consolidated net
        income; when the original 10-K has neither, the basic figure available to common stockholders, else ProfitLoss
        less the noncontrolling share;
        ebit_reason, nopat_reason, net_income_reason, ocf_reason, sbc_reason and
        equity_reason do the same for those fields (no_interest_expense: pre-tax result known, no interest expense to rebuild EBIT; interest_expense_negative: that interest is negative); a negative annual sbc, capex or interest_expense is null (<field>_negative; interest: unless the filing's next interest tag carries the exact opposite); interest_expense is a concise field with its own reason; sbc_method: tagged, or cash_flow_structure when the usual tag is not in the filing's cash-flow statement and the stock-based compensation line(s) under operating activities are read from its XBRL instance; detailed rows add capex_lines and sbc_lines ({tag, value}).
"""

FINANCIALS_WARNINGS_AND_HISTORY = """\
warnings: "sector_unknown" (first) when the SIC code cannot be read, no figure changes;
        a family warning (financial_bank, financial_insurer, financial_reit, financial_bdc, financial_other) replaces "financial_sector_out_of_model" for SIC
        6000-6799 or a BDC; the block financial gives that family's figures ({value, reason}; null "family_not_validated" until validated; README); "fiscal_year_gap" (listed after it) when two consecutive fiscal years
        returned end more than 400 days apart; "mixed_revenue_definitions" (last) when the years
        read, returned or earlier, include both a proven_total and a doubtful year; else []. Warning "stale_annual_figures" (vm_financials and vm_valuation): the latest fiscal year served ended more than 550 days before as_of (today without as_of): the figures are old, whatever the cause (no later annual report read: a filer that stopped filing US GAAP, a late filer); only the date is checked and no value changes. history_gaps lists such pairs as
        {after, before} year-end dates, [] if none: either at least one fiscal year is missing
        between them or the fiscal year end changed (a transition period). Scores and declines
        skip such a pair when the year ends are over about 18 months apart, else compare it;
        the half medians and revenue_cagr use the years available.
        history_note: null, or a sentence when conflicting XBRL values in an early filing
        limited the CapEx median and capex_surge to the opening year.
        latest_10q: the most recent 10-Q filed on or before as_of and after the annual
        filing of the latest fiscal year returned, for a period ending after that fiscal year: {form, filed, period_end,
        accession}. It only signals fresher unaudited figures; every figure here
        comes from annual filings. null with latest_10q_reason "foreign_annual_filer" (20-F
        issuers file no 10-Q) or "none_filed_after_last_annual". 10-Q/A are ignored. Warning "annual_figures_only", last in the list of vm_financials and vm_valuation: the issuer files no 10-Q: every figure dates from the latest fiscal year served, which can be older than the latest annual report (compare fiscal_year_end with vm_company last_annual_filing.report_date); interim statements, if any, are in its 6-K filings (vm_filings, forms ["6-K"]), which this server does not read.
"""

FINANCIALS_QUARTERLY = """\
quarterly: a block SEPARATE from the audited years (nothing here feeds the metrics or flags; vm_valuation reads its ttm in ttm_check and epv_detail):
        the last 4 fiscal quarters known at as_of and their trailing-twelve-month sum
        (ttm) for revenue, operating_income, net_income, ocf, capex, sbc, fcf and diluted_shares. fcf = ocf - capex of the same quarter (SBC not deducted; method ocf_minus_capex; missing_input if one is null; capex_not_confirmed when the latest year's capex is not method tagged without a note, because quarterly capex is not checked against its printed label). sbc of every quarter and of the ttm is null with sbc_not_confirmed when the latest year's sbc_method is not tagged or its sbc is negative (the quarters would come from the tag the annual reading refused). 10-Q figures
        are unaudited. Each value states its method and source filings: reported_3m (published
        three-month figure), ytd_difference (two year-to-date figures with the same XBRL tag) or
        fy_minus_9m (Q4). When the first-filed terms carry different tags, both come from one tag
        and one may be a later, possibly restated, filing: compare the sources. If the latest year's revenue is proven_total or statement_total (an extension total has no companyfacts tag: the usual chain stays), quarterly revenue and its ttm come from that tag only (null
        not_reported if its 10-Qs lack it). ttm: sum_of_4_quarters (null incomplete_quarters if one
        is missing; mixed-tag sbc: sum_of_4_quarters_mixed_tags); for diluted_shares, latest_quarter, or fiscal_year_weighted_average when the
        latest quarter is a Q4; ttm values carry no sources. Null reasons: not_reported; mixed_tags
        (the two terms of a difference carry different tags and no single tag carries both, so Q4
        and the TTM are null); tag_conflict; not_derivable_from_cumulative; incomplete_quarters;
        diluted_shares_latest_basis is null with split_basis_unknown (a 10-Q filed between a split and the annual filing that first shows
        it); split_factor_unknown. Shares are as reported, on the latest split basis; warning
        share_count_jump when two consecutive quarters differ 1.2x or more (a split after the last
        10-K is not adjusted; Q4 is not compared: a split in the 10-K is already adjusted).
        Quarters and ttm carry non_operating_gap (operating_income > 0 and net_income above it; null if unknown or
        SIC 6000-6799), also a warning (a tax gain or sale triggers it too). If
        quarterly ends before latest_10q, the newer quarters could not be dated. quarterly is empty
        with reason not_computed if the block failed, foreign_annual_filer (20-F issuers file no
        10-Q) or no_quarterly_data. net_income of the quarters and the ttm is read from the first two tags of financials.rows only (no fallback).
"""

FINANCIALS_CAPITAL_AND_TRENDS = """\
dividends_paid and buybacks are the cash-flow statement amounts as tagged (null with
        dividends_paid_reason / buybacks_reason: not_reported or tag_conflict; never 0 for an
        issuer that tags none; the XBRL tag of the chain can change between years). capital_allocation: payout_ratio = dividends_paid / net_income;
        shareholder_return_to_fcf = (dividends_paid + buybacks) / (ocf - capex), null when the
        dividend is untagged; buybacks_to_fcf = buybacks / (ocf - capex) does not need it. FCF here
        is ocf - capex, sbc not deducted; the ratios are not bounded to 0..1. Each of the three is
        null with missing_input when an input is unknown, or non_positive_denominator. trends,
        over the fiscal years returned: for revenue, operating_margin (ebit / revenue), roic_total and roic_ex_cash, the median of
        the first half of the known years against the median of the last half (the middle year
        is left out when the count is odd), their difference (change), and declines = number of
        consecutive known years where the value fell, out of pairs_compared (an unknown value
        or a missing fiscal year breaks the pairs around it: see history_gaps); all null with
        insufficient_years under 4 known years, or mixed_revenue_definitions (above). change of a ratio is a fraction (0.01 = one
        point). revenue_cagr is between the first and last known years; null with
        insufficient_years, mixed_revenue_definitions or non_positive_base. These are descriptive figures: no threshold, no verdict.
"""

FINANCIALS_SCORES = """\
Rows also carry total_assets, retained_earnings and gross_profit (null with
        *_reason not_reported or tag_conflict, in both forms); detailed rows add cost_of_revenue
        and gross_profit_method ("tagged", or "revenue_minus_cost" when no gross profit is
        tagged: revenue less cost of revenue from the same filing). Concise rows omit
        gross_profit_method: a change of method between two years shows as mixed_methods in
        the full scores, and detailed rows show the method of each year.
        scores, per fiscal year returned: piotroski = the nine Piotroski (2000) criteria, each
        1, 0 or null with a reason (missing_input, missing_prior_year, non_positive_denominator,
        mixed_methods), with the two values compared; score is their sum, null with
        incomplete_components unless all nine are known (components_known says how many).
        value is the year's figure and prior_value the prior year's, except: roa_positive and
        cfo_positive have prior_value null, and accrual has value = cash flow from operations /
        opening total assets and prior_value = ROA of the same year (not a prior-year value).
        Returns and turnover use opening total assets; earlier fiscal years outside the window
        serve as prior years. Departures from the paper: net income as reported (not before
        extraordinary items), total debt under this server's debt definition instead of
        long-term debt (a company with no debt in both years keeps the point), share count
        instead of equity issuance, and the ebit field (operating income, or pretax income plus
        interest, see ebit_method) instead of Altman's EBIT. altman_z2 = Altman (1995) Z'' for
        non-manufacturers: 6.56 x1 + 3.26 x2 + 6.72 x3 + 1.05 x4 with x1 working capital / total
        assets, x2 retained earnings / total assets, x3 ebit / total assets, x4 book equity /
        total liabilities. The reference_* values are the cut-offs published by the authors, shown
        for reading only: nothing here classifies the company. Not computed for banks, insurers
        and REITs (reason financial_issuer).
        beneish = Beneish (1999) M-score, 8-variable unweighted model: M = -4.84 + 0.920 dsri +
        0.528 gmi + 0.404 aqi + 0.892 sgi + 0.115 depi - 0.172 sgai + 4.679 tata - 0.327 lvgi.
        Each index gives value (the index), current and prior (the ratio in this year and the
        prior year; gmi and depi put the prior year on top; for sgi, the two revenues), tata gives value only. Null with a
        reason (missing_input, missing_prior_year, non_positive_denominator, mixed_methods when an
        input's definition changed between the two years); score is null with
        incomplete_components unless all eight are known. In the 1999 sample (1982-1992), higher
        scores were closer to the companies that manipulated earnings; beneish_reference (-1.78)
        is the paper's cut-off, shown for reading only. Departures from the paper: total debt
        instead of long-term debt in lvgi, depreciation and amortization when depreciation alone
        is not tagged, selling plus general and administrative expenses when SG&A is not tagged
        as one line, net income as reported, and tata computed from the cash-flow statement
        (net income minus cash flow from operations, over total assets; the authors' 2013
        version) instead of the 1999 balance-sheet accruals method.
        Detailed rows also carry the Beneish inputs receivables, ppe_net, depreciation and sga
        (null with *_reason not_reported or tag_conflict), depreciation_method ("depreciation", or
        "depreciation_and_amortization"), sga_method ("tagged", or "selling_plus_ga": selling
        and marketing plus general and administrative expenses from the same filing) and
        receivables_method ("accounts_receivable" for trade receivables, "receivables_total" for
        all receivables: dsri is null with mixed_methods when it changes between the two years);
        concise rows omit them.
"""

VALUATION_OVERVIEW = """\
Point-in-time valuation figures at as_of (YYYY-MM-DD, default today): market cap,
        risk-free rate rf = max(DGS10, 4%) (rf_rule; rf_floor_applied is true when DGS10 is below
        the floor, false when DGS10 is at or above it, null if DGS10 is unknown), earnings power value (EPV), owner earnings, their yield, the
        growth implied by the price (reverse DCF) and 1 - market cap / EPV equity.
        Owner earnings = OCF - maintenance CapEx - SBC; maintenance CapEx = min(CapEx, median
        CapEx/revenue over up to 10 fiscal years ending that year x revenue).
        epv and oe0 are null with reason mixed_revenue_definitions when the fiscal years each one
        uses include both a revenue corrected to a proven total and a doubtful one
        (revenue_method and revenue_doubtful in vm_financials): a median ratio from one definition
        of revenue times a revenue from another would be wrong. margin_of_safety is then null with
        missing_epv, oe_yield and implied_growth with missing_input. Limit: a contract revenue that
        is the only amount published is not doubtful, even if partial, and doubtful years beside
        older totals with no corrected year are still combined.
"""

VALUATION_MARKET_CAP = """\
Market cap comes from Alpaca prices when configured, or from ONE value you give:
        market_cap (USD) or price (USD per share); give the price or market cap as of as_of.
        price must be the price actually traded at as_of, NOT adjusted for later splits (many
        sites show split-adjusted history): a split after as_of cannot be detected.
        With market_cap, the value is used as is and Alpaca is never called. With price, market
        cap = price x diluted shares of the last 10-K; the latest cover-page count (dei
        EntityCommonStockSharesOutstanding, 10-K or 10-Q, filed on or before as_of) is only a
        freshness and split check, shown as cover_shares, cover_shares_filed and cover_shares_basis
        (cover_page or sum_of_classes). shares and
        shares_filed are always the diluted shares of the last 10-K and its filing date
        (shares_basis). Market cap is null (with a reason) if the cover count was filed before
        the last 10-K or more than 120 days before as_of (stale_shares), or if it moved 1.2x or
        more against the last 10-K's diluted share count (a split, even 6:5, 5:4 or 4:3; a
        share count change of 20% or more; or a bad cover value: possible_split_use_market_cap).
        It is also null with shares_scale_suspect (the last 10-K's share count looks 1,000x or 1,000,000x off,
        see shares_method in vm_financials) or implausible_market_cap (computed market cap under 1,000,000 USD
        with more revenue than that); pass market_cap then.
        These cover checks run first and do not call Alpaca. When the cover count is missing, in conflict
        (one value per share class, e.g. GOOGL/GOOG) or stale, the XBRL document of the latest filing is read:
        share classes (two or more, one value each) summing within 1.2x of the diluted count confirm it
        (cover_shares_basis sum_of_classes, the same 1.10 gap warning, and a stale cover no longer refuses). Classes
        that do not match (a class worth several shares, as in BRK-B) confirm nothing: the market cap is price x diluted
        shares of the last 10-K with share_count_unchecked, even if the simple cover count was stale (0.1.20 refused it).
        A document unreadable or over 20 s gives the 0.1.20 answer, stale_shares included. A small
        non-economic class (Up-C) can push the sum past 1.10 and raise the gap warning. Whenever a market cap is still computed in price mode, and only then, Alpaca is
        read for splits alone (when its keys are set): the split factor between the filing date
        of the last 10-K's share count (shares_filed) and as_of is returned as split_factor. A
        factor other than 1 (a split or reverse split) makes the market cap null with reason
        split_since_last_10k, since the price and the share count would be on different bases:
        pass market_cap. When that check cannot run (no or refused Alpaca keys, an Alpaca or
        price-data error, no answer within 20 seconds, or a price series that does not cover that
        period), the market cap is still price x diluted shares of the last 10-K, split_factor is
        null and warning split_unchecked is added: check for a split yourself. An Alpaca error never fails the
        tool in this mode. split_factor 1.0 means no split found by Alpaca in the period, not that
        the share basis was verified. Not seen: a split effective today when as_of is today
        (closed sessions only); an ADS that the cover page does not link to the ticker (only warned,
        or not seen at all when that page shows no ADS; also in Alpaca mode); share distributions Alpaca does not class as a split.
        Pass market_cap in these cases.
        listing_basis: what the cover page of the last annual filing says about the security behind the ticker: ads,
        ordinary or unknown. No ADS ratio is read. When a title linked to the ticker by its trading symbol is an ADS (ads),
        a computed market cap (Alpaca and price modes) is null with ads_listing, which replaces any other reason, like every
        figure derived from it, even when one ADS is one share: pass market_cap (raw_close is still shown). ordinary: the
        ticker is linked to a title and no title of the page is an ADS. unknown: otherwise; the value is unchanged, with
        warning possible_ads_listing when another title of the page is an ADS, or listing_basis_unchecked (see warnings).
        A market_cap you give is used as is.
        In Alpaca mode split_factor is already applied to market_cap; it is null when market_cap
        is given. Multi-class issuers: the diluted share count
        covers all classes, so a market cap from one class's price (Alpaca or price mode)
        assumes every class trades at that price; GOOGL and GOOG therefore give slightly
        different market caps (the real price gap between classes). For an exact figure, pass
        market_cap. If an issuer tags only one class's count without a class label, the
        cover check can be wrong: pass market_cap.
        market_cap_source names the path used ("alpaca", "user_market_cap", "user_price",
        "none") and stays "user_price" when the market cap is null with a reason.
        Price-based figures without a market cap are null with a reason and a hint (market_cap_hint).
        dgs10 is the observed 10-year yield and its date; raw_close the unadjusted close of price_day used
        in Alpaca mode (null otherwise).
        implied_price = market cap / diluted shares of the last 10-K, so it is on the last 10-K's
        share basis and differs from the quoted price after a split since that 10-K. Warning
        implied_price_below_listing_minimum only when you gave market_cap or price and
        implied_price is under $1 for a NYSE or Nasdaq issuer (check the value you gave); never
        for Alpaca prices. After a reverse split since the last 10-K, a correct market_cap can
        still raise it (implied_price stays on the 10-K share basis).
"""

VALUATION_EPV_AND_OWNER_EARNINGS = """\
oe0 is null (financial_sector_out_of_model) for an issuer in SIC 6000-6799, like epv. So are oe0_detail,
oe_yield, implied_growth and oe0_vs_fcf_after_sbc (BDCs included).
        assumptions (hurdle, terminal growth, horizon, EPV premium and discount rate, rf floor) and inputs
        (fiscal year, filing and accession behind excess_cash and debt) are shown as used. ttm_check compares
        fcf_ttm (the four last quarters of vm_financials) with fcf_fiscal_year (ocf - capex of the last fiscal
        year): differs when signs are opposite or the gap is 25% or more of the larger of the two |fcf| (0.1.24; it was
        25% of |ocf|); null with a reason if unknown (reason: the quarterly fcf reason, e.g. capex_not_confirmed when the last
        year's capex_method is not tagged, as after a re-read on the investing lines). ttm_check also gives sbc_ttm (sbc_ttm_method "ttm", or
        "sum_of_4_quarters_mixed_tags" when the four quarters are known but tagged differently) and
        fcf_after_sbc_ttm = fcf_ttm - sbc_ttm (sbc_ttm null when the quarterly sbc is sbc_not_confirmed). oe0_vs_fcf_after_sbc = oe0 / fcf_after_sbc_ttm (null with a
        reason if a term is missing or the denominator is not positive). For a financial issuer every value of ttm_check is null (financial_sector_out_of_model). price_lag_days = t - price_day:
        Alpaca serves closed sessions only. inputs.debt_as_of is the fiscal year end of the debt read and
        inputs.debt_older_than_latest_10q tells whether a newer 10-Q exists (the debt is NOT re-read from it:
        bonds issued since are missing; for a 20-F issuer, which files no 10-Q, it is null with debt_older_than_latest_10q_reason foreign_annual_filer). debt_latest_10q rereads the debt in that 10-Q with the same rules as the 10-K debt (proofs and debt checks; capital leases
        before ASC 842: 10-K only). Null with the 10-K reason when the 10-K debt is null; debt_10q_not_confirmed when a
        10-Q file the checks need cannot be read; sec_unavailable_debt_rules_not_applied when the SEC did not answer. Fields: value,
        method, reason, assumed_zero = components counted 0 because untagged in that 10-Q (a 10-Q often has no lease note), change_vs_10k, change_vs_10k_pct; both changes are null with change_reason finance_lease_not_in_10q when a finance lease is counted 0 in the 10-Q only); null without a 10-Q. It does not feed epv, margin_of_safety or graham, which stay on the last 10-K.
        epv_latest_10q_balance: epv.operations (still the annual NOPAT) with the cash and debt of the last
        10-Q instead: excess_cash (read in the same 10-Q under the same tags as in the 10-K, never a
        fallback; when the 10-K securities were proven zero or read from the balance-sheet structure,
        the same proof is run on the 10-Q filing, excess_cash_method says which; excess_cash_reason:
        cash_method_not_rereadable, not_in_10q, securities_unproven_in_10q or unreadable; a 10-K row with securities_method not_on_balance_sheet gives cash_method_not_rereadable, so this excess_cash is null),
        debt = debt_latest_10q.value, equity = operations + excess_cash - debt,
        margin_of_safety = 1 - market_cap / equity. reason: missing_epv, cash_unavailable,
        debt_10q_unavailable or debt_10q_not_comparable (lease missing from the 10-Q); when equity is
        known, reason is the margin_of_safety reason (missing_market_cap, non_positive_epv). null without
        a 10-Q. Debt issued after the 10-Q is not seen. equity_change_vs_10k = equity - epv.equity and
        equity_change_vs_10k_pct = that / |epv.equity| (0.1.26), null when either is null.
        margin_of_safety reading: 1 - market cap / EPV equity, so -6.66 means market cap is 7.66
        times EPV equity; it is not a percentage to read as a -666 % loss. margin_of_safety_reason says why
        it is null.
        epv_detail: what epv.operations is built from (margin_median of EBIT/revenue over margin_years,
        tax_rate_median, revenue of revenue_fiscal_year_end, nopat, discount_rate; nopat /
        discount_rate = operations). oe0_detail: ocf, capex, sbc, maintenance_capex, the median
        capex/revenue (capex_to_revenue_median over median_years), growth_capex_excluded = capex - maintenance_capex, and
        fcf_after_sbc = ocf - capex - sbc of the SAME fiscal year, so oe0 - fcf_after_sbc =
        growth_capex_excluded. Each is all null, with that reason, when epv.operations or oe0 is null.
        epv_detail also gives operating_margin_ttm = quarterly ttm operating_income / ttm revenue of
        vm_financials (published operating income, not the ebit field behind margin_median), with
        operating_margin_ttm_period_end and operating_margin_ttm_reason (the missing term's or the quarterly block's reason,
        non_positive_revenue or the financial reason). It does not feed epv: compare it with margin_median.
"""

VALUATION_WARNINGS = """\
warnings, in this order: "sector_unknown" when the SIC code cannot be read; "financial_sector_out_of_model" or a family warning
        (financial_bank ... financial_other, with a financial block of price ratios: price_to_tbv, price_to_ffo, price_to_nav) for SIC 6000-6799 (epv is then
        null with that reason, since operating income of banks and insurers includes interest,
        so margin_of_safety is null too); "share_count_unchecked" then "split_unchecked" (both
        above); "cover_shares_gap" (the cover page of the latest 10-K or 10-Q, filed after the last 10-K and within 120 days, counts 10% or more shares than the last 10-K's diluted count (split-adjusted in Alpaca mode): the market cap is kept but may be too low, check it; with price it applies below the 1.2 refusal, with Alpaca prices there is no upper limit; a smaller cover count is not flagged; cover_shares and cover_shares_filed show it); "possible_ads_listing" (the cover page shows an ADS title that is not linked to the ticker: if the ticker is that ADS and one ADS is not one ordinary share, market_cap is wrong by that ratio); "listing_basis_unchecked" (the cover page could not be read, or has no title and the filer files a 20-F: the value is computed as for an ordinary share); "capex_surge" when the latest fiscal year's CapEx/revenue is well above its median
        (owner earnings then count much less CapEx as maintenance than was spent); "ttm_differs_from_fiscal_year"
        when ttm_check.differs is true (never for a financial issuer, whose ttm_check is null); the listing
        warning above; then, new in 0.1.24, "oe0_above_fcf_after_sbc" (oe0 > 0 and fcf after SBC <= 0 or oe0 more than
        1.5 times it), "price_not_latest_session" (Alpaca price older than the last weekday before t; holidays not
        modelled); "mixed_revenue_definitions" when the fiscal years read, including the earlier
        ones behind the CapEx median, include both a corrected and a doubtful revenue (epv or oe0
        can still be computed if its own years do not mix); last, new in 0.1.26, "epv_10q_gap" when
        |epv_latest_10q_balance.equity_change_vs_10k_pct| >= 0.10 (a reading mark, not a tested cut-off;
        silent when either EPV equity is null, which is common: see the block's reason). history_note: same as vm_financials (null, or why fewer earlier years fed the CapEx median behind owner earnings).
        epv.missing_inputs: [] normally; with reason missing_balance_sheet it lists which of
        "excess_cash" and "debt" could not be read.
        Warning "stale_annual_figures" (vm_financials and vm_valuation): the latest fiscal year served ended more than 550 days before as_of (today without as_of): the figures are old, whatever the cause (no later annual report read: a filer that stopped filing US GAAP, a late filer); only the date is checked and no value changes.
"""

VALUATION_GRAHAM_AND_SCORES = """\
graham: Graham's balance-sheet and price ratios for the latest fiscal year (fiscal_year_end),
        each with a *_reason when null: net_cash (excess cash - debt), net_cash_to_cap, net_cash_excl_finance_leases (the same minus the finance-lease liabilities inside the debt; null finance_leases_not_separated when the debt already includes them without a published amount),
        current_ratio, ncav (current assets - total liabilities - preferred stock), ncav_to_cap,
        pe (pe_price / mean diluted EPS of the last 3 fiscal years, split-aligned), pb (market cap /
        equity), pe_x_pb. pe_price is implied_price (market cap / diluted shares of the last 10-K),
        whatever the market cap source. pe_price is null when market_cap is null (see
        market_cap_reason), even if you gave price. ncav_to_cap_reference (1.5) and pe_x_pb_reference (22.5) are
        Graham's published marks, shown for reading only: nothing is compared in code. rd_intensive
        is the status of that red flag (expensed R&D understates book value). The block is also
        returned for SIC 6000-6799, where epv is null.
        latest_10q: the most recent 10-Q filed on or before as_of and after the annual
        filing of the latest fiscal year returned, for a period ending after that fiscal year: {form, filed, period_end,
        accession}. It only signals fresher unaudited figures; every figure here
        comes from annual filings. null with latest_10q_reason "foreign_annual_filer" (20-F
        issuers file no 10-Q) or "none_filed_after_last_annual". 10-Q/A amendments are ignored. For a 20-F issuer the warning annual_figures_only is added after the others (topic financials.warnings_and_history).
        capital_return: dividend_yield, buyback_yield and shareholder_yield (their sum) = last
        fiscal year amounts / market_cap (basis last_fiscal_year, not trailing twelve months);
        null with a reason when an input or market_cap is missing; market_cap <= 0 gives
        non_positive_market_cap. For an issuer that tags no dividend, see dividends_paid_reason
        in vm_financials.
        altman_z: Altman (1968) Z = 1.2 x1 + 1.4 x2 + 3.3 x3 + 0.6 x4 + 1.0 x5, x4 = market_cap /
        total liabilities, x5 = revenue / total assets, on the last fiscal year balance sheet
        (the model was fitted on manufacturers). Dates differ: market cap at as_of, balance
        sheet at fiscal_year_end (same offset as graham). x3 uses the ebit field, not
        Altman's EBIT. reference_lower 1.81 and reference_upper 2.99
        are the published cut-offs, shown for reading only. Null with a reason (missing_input,
        non_positive_denominator, non_positive_market_cap, the market_cap reason,
        financial_issuer).
        No recommendation.
"""

SCREEN = """\
vm_screen: for 1 to 10 tickers, the eight F1 elimination conditions and the price figures, one row per company,
alphabetical. as_of works as in vm_valuation. The figures are those of vm_financials and vm_valuation (no second
computation); their field-by-field meaning is in the financials.* and valuation.* topics.
Each condition has id, name, result (true, false, null), value, threshold and reason (set when result
or value is null).
F1.1 not_financial: SIC outside 6000-6799; null sector_unknown.
F1.2 market_cap: at least 300,000,000 USD; null with the market_cap_reason of vm_valuation.
F1.3 positive_net_income_years: net income above 0 in at least 9 of the last 10 fiscal years, all 10 known; value is the
count of positive years. False as soon as 2 known years are not positive; otherwise null fewer_than_10_known_years.
F1.4 roic_total_median: median total ROIC at least 0.10 with at least 5 known years; null fewer_than_5_known_years.
F1.5 owner_earnings: oe0 above 0.
F1.6 debt_payback, F1.7 net_dilution, F1.8 ebit_discontinuity: the red flag of vm_financials is clear; value is the
flag's figure; an unknown flag gives null with its detail. F1.8: one fiscal year without
EBIT raises the flag, so the condition is false; it is null only when no fiscal year has a known EBIT. F1.6 can be false with a
null value: debt above 0 and mean FCF at or below 0 give no number of years.
Financial issuers (SIC 6000-6799 or a financial family): F1.4, F1.5, F1.6 and F1.8 are null
financial_sector_out_of_model.
price: figures only, no threshold. warnings: those of vm_valuation and vm_financials for that company.
No overall verdict, count or ranking is given. The thresholds are one lab's choices; in two backtests numeric filters
did not show that they rank future returns.
Errors: a row may carry error {code, message, retryable} while the others are served. TIME_BUDGET: the call spent its
time before that ticker was fully read; call again with the remaining tickers (what was read is cached).
No recommendation.
"""

COMPANY_SHEET = """\
vm_company_sheet: for 1 to 25 tickers, the annual answer of vm_financials kept per company, one row per company,
alphabetical. as_of works as in vm_financials; years: 3 to 10, default 5. No second computation: a sheet is the
detailed answer of vm_financials; the field-by-field meaning is in the financials.* topics.
Key of a sheet: CIK, accession number of the latest annual filing (10-K, 10-K/A, 20-F, 20-F/A, 40-F, 40-F/A) filed on or
before as_of in the SEC quarterly form index, years and server version. Two dates that see the same annual filing get
the same sheet; a new annual filing or a new server version gives a new key, and the older sheet stays for older dates.
Kept blocks: rows, buffett, flags, capital_allocation, trends, scores, with identity, history gaps and yearly warnings.
Never kept: quarterly, latest_10q and financial (call vm_financials for them, vm_valuation for valuation figures).
stale_annual_figures and years_note depend on the date only and are computed again at each answer.
Row: ticker, cik, state, annual_filing {form, filed, accession} (the filing that keys the sheet), fiscal_years (the
concise yearly rows of vm_financials), warnings, error.
state: reused (sheet kept by an earlier call, no SEC request for its figures), read (read now), error, time_budget.
counts gives the number of rows per state. file is the path of a JSON file with the complete sheets (detailed form).
When the answer would exceed its size bound, fiscal_years is null in every row (truncated: true); file holds them.
Warnings of a row:
- sheet_not_stored_filing_mismatch: the latest annual filing read by vm_financials is not the one of the key (the
  quarterly form index lists a new filing from the next day on); the sheet is served but not kept.
- no_annual_filing_in_index: no annual filing since 2009 in the form index; the sheet is read and not kept.
A kept sheet (or kept error) is served only when the form index of the as_of quarter is settled (quarter closed for 3
days, or index file copied at or after the end of the as_of day in US Eastern time plus 6 hours, i.e. 11:00 UTC the next
day); otherwise a filing made that day may be missing from the index, so the ticker is read in full (state read)
instead of reused.
Errors: NO_ANNUAL_FINANCIALS, OUT_OF_SCOPE and UNSUPPORTED_FILER are kept for that annual filing and server version and
returned without a new reading until a new annual filing; UPSTREAM_ERROR (network or 5xx, retryable) is never kept: the
next call reads again; other errors are not kept. time_budget (error TIME_BUDGET, retryable): the call spent its time before that ticker was fully read;
call again with the remaining tickers (what was read is kept).
First use: the form index is loaded quarter by quarter from the SEC (once per closed quarter), which can take minutes.
No recommendation.
"""

PREFILTER = """\
vm_prefilter: for 1 to 500 tickers, a volume pre-filter on annual revenue read in the SEC Financial Statement Data Sets
(FSDS), one row per ticker, alphabetical. It is a volume screen, not a quality verdict: unknown is never a reject (read
those companies in full), and the figures kept for analysis are those of vm_financials. min_revenue_usd and
min_growth_pct are required: the server holds no threshold. as_of: nothing filed after it is read.
Reading: annual filings 10-K, 10-K/A, 20-F, 40-F; a value counts when it covers four quarters, in USD, without segment
or co-registrant, at the fiscal year end of its filing; the first tag present among Revenues,
RevenueFromContractWithCustomerExcludingAssessedTax, SalesRevenueNet,
RevenueFromContractWithCustomerIncludingAssessedTax.
latest: among those filings filed on or before as_of, the greatest fiscal year end, then the last filing filed for it
(same day: greatest accession). If that filing has no qualifying tag: unknown, no_revenue_tag (no fallback to an earlier
filing of the same year).
prior: the fiscal year ending exactly 12 months earlier (FSDS fiscal year ends are month ends), read by the same rule;
none (for example after a change of fiscal year end): unknown, no_prior_year.
prior_revenue zero or negative: unknown, prior_not_positive (no growth computed).
growth_pct = (revenue / prior_revenue - 1) * 100. state: pass when revenue >= min_revenue_usd and growth_pct >=
min_growth_pct; fail otherwise; unknown when a figure is missing or prior_revenue is not positive.
A fail becomes unknown, fsds_quarter_not_published, when some quarters are not published and the next fiscal year
(fiscal_year_end + 12 months) ends on or before the end of the last of them: its next annual report may be there. A
pass stays pass.
Row: ticker, cik, state, revenue, prior_revenue, growth_pct, fiscal_year_end, accession (the filing of revenue),
reason (unknown only): no_annual_filing_in_fsds, no_revenue_tag, no_prior_year, prior_not_positive, ticker_unknown
(not in the SEC ticker map), fsds_quarter_not_published. counts gives the number of rows per state.
fsds_quarters: read (quarters as_of minus 3 years to as_of, kept as revenue rows only) and not_published (the current
quarter, or a quarter the SEC has not published yet; warning fsds_quarters_not_published: filings made in it are not
seen, so a company may show an older fiscal year or unknown).
First use: each missing quarter (about 100 MB) is downloaded once; past 150 s the call answers error TIME_BUDGET
(retryable, quarters_left): call again with the same arguments.
No recommendation.
"""
