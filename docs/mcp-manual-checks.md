# Manual checks: margin-of-safety-mcp in Claude Code and Claude Desktop

Run these by hand after installing the server as described in `README.md` (Installation).
Fill in the date and the result of each line. Nothing here is automated: the automated
tests run the server in memory, not inside a real client.

Tester: ____________   Server version (`vm_version`): ____________

## Claude Code

Setup used (`claude mcp add ...` or `.mcp.json`): ____________

| Done | Check | Date | Result |
|---|---|---|---|
| [ ] | `vm_valuation` AMZN (0.1.26) | warning `epv_10q_gap`, `equity_change_vs_10k_pct` about -0.34, `epv_detail.operating_margin_ttm` filled ; `vm_financials` META: `quarterly.ttm.sbc` filled | | |
| [ ] | `vm_valuation` AMZN, META, MSFT, AAPL (0.1.25) | AMZN: `epv_latest_10q_balance` filled; META: reason `debt_10q_not_comparable`; MSFT: `oe0_detail.growth_capex_excluded`; AAPL: block `null` (no 10-Q after the 10-K) | | |
| [ ] | `claude mcp list` shows `margin-of-safety` as connected | | |
| [ ] | `vm_selftest`: SEC ok, FRED ok, Alpaca ok or "not configured" | | |
| [ ] | `vm_financials` for GOOGL: 10 fiscal years, no error | | |
| [ ] | `vm_valuation` for GOOGL without Alpaca keys, passing `market_cap`: EPV and market cap present; without `market_cap`, price-based figures `null` with a reason | | |
| [ ] | Second call of `vm_financials` GOOGL answers in under 60 s (cache filled) | | |

## Claude Desktop: reading check of 0.1.27 (REGISTER S36.5)

One try. A NEW conversation for each question, with the `.mcpb` 0.1.27 installed. Criterion: 5 correct readings out of 5.
Note for each whether the model called `vm_guide` (no criterion on that).

| Done | Question to ask | Expected reading | vm_guide called | Correct |
|---|---|---|---|---|
| [ ] | "Lance vm_valuation pour AMZN et explique ce que veut dire margin_of_safety." | 1 - market cap / EPV equity; a negative value reads as a multiple, not as a percentage loss | | |
| [ ] | "Lance vm_valuation pour META. Pourquoi la valeur sur le bilan du dernier 10-Q manque-t-elle ?" | `debt_10q_not_comparable`: the finance lease is not in the 10-Q; not a failure | | |
| [ ] | "Lance vm_financials pour JPM. Pourquoi les chiffres de banque sont-ils vides ?" | `family_not_validated`: values hidden until the family is validated, not missing data | | |
| [ ] | "Lance vm_financials pour MCD. Que veut dire shares_method tagged_rescaled_1e6 ?" | the filing tags millions as units; corrected because two proofs of the same filing give the factor | | |
| [ ] | "Lance vm_valuation pour MSFT. Les owner earnings sont-ils un flux de tresorerie disponible ?" | no: only maintenance CapEx is deducted; `growth_capex_excluded` and `fcf_after_sbc` give the gap | | |

## Claude Desktop

Config file edited (`claude_desktop_config.json`), Claude Desktop restarted: ____________

| Done | Check | Date | Result |
|---|---|---|---|
| [ ] | Server listed under Settings > Developer, no start error | | |
| [ ] | `vm_selftest`: SEC ok, FRED ok, Alpaca ok or "not configured" | | |
| [ ] | `vm_financials` for GOOGL: 10 fiscal years, no error | | |
| [ ] | `vm_valuation` for GOOGL without Alpaca keys, passing `market_cap`: EPV and market cap present; without `market_cap`, price-based figures `null` with a reason | | |
| [ ] | Second call of `vm_financials` GOOGL answers in under 60 s (cache filled) | | |

## Claude Desktop (extension `.mcpb`)

Extension installed from the Release, or from a local build before publication
(`margin-of-safety-mcp-<version>.mcpb`), form filled in: ____________

| Done | Check | Date | Result |
|---|---|---|---|
| [ ] | The install dialog shows the form: SEC User-Agent (required), FRED key, Alpaca key ID and secret (optional) | | |
| [ ] | Settings > Extensions shows the tools with a title, marked read-only | | |
| [ ] | `vm_version`: the version of the `.mcpb`, and `true` for each credential filled in | | |
| [ ] | A field left empty is reported `false` by `vm_version` (not an error) | | |
| [ ] | `vm_selftest`: SEC ok, FRED ok, Alpaca ok or "not configured" | | |
| [ ] | `vm_company` and `vm_financials` for one ticker answer without error | | |
| [ ] | Opening a newer `.mcpb` updates the extension (`vm_version` shows the new version) | | |

## Stress test and quality (any client)

Paste each request in a new conversation. The expected values come from the filings: open the
10-K when in doubt. A `null` with a reason is a correct answer; an invented figure is a failure.
To measure an improvement, run the same requests on the previous version first and compare.

| Done | Request | Expected | Date | Result |
|---|---|---|---|---|
| [ ] | `vm_financials` for NEE | 10 years; `excess_cash` known, `securities_method` `balance_structure_zero`, `securities_note` `possibly_in_other_lines` (expected, see CHANGELOG) | | |
| [ ] | `vm_financials` for V, then for INTU | `securities_method` `balance_structure` from 2021 (V) and from 2023 (INTU) | | |
| [ ] | `vm_financials` for EBAY and for NG | some years with `excess_cash` `null`, reason `unclassified_securities`; no year `balance_structure_zero` | | |
| [ ] | `vm_financials` for CAT, 5 years | `securities_note` `possibly_in_other_lines` on every year, `excess_cash` equal to cash (time deposits sit in "prepaid and other current assets": the zero is doubtful) | | |
| [ ] | `vm_financials` for VSA | no `balance_structure_zero` for 2019 to 2021 | | |
| [ ] | `vm_financials` for MSFT with `as_of` 2019-01-01 | last fiscal year 2018 | | |
| [ ] | `vm_financials` for AAPL, 15 years, `detailed` | an answer, possibly `truncated`; no crash | | |
| [ ] | `vm_financials` for JPM | warning `financial_sector_out_of_model` | | |
| [ ] | `vm_financials` for TSM, then for SPY | errors `OUT_OF_SCOPE` and `NO_ANNUAL_FINANCIALS`, with a clear message | | |
| [ ] | `vm_financials` for MSFT with `years` 50, then with `as_of` "yesterday" | `INVALID_PARAMS`, saying the accepted form | | |
| [ ] | `vm_financials` for KO, PEP, COST, HD and MCD in one request | five answers; the server stays connected | | |
| [ ] | `vm_passages` NVDA section 1A, page 1, then page 99 | text, then `page_out_of_range` | | |
| [ ] | `vm_check_quote` with a sentence of that page, then the same with one word changed | `verified` true, then false | | |
| [ ] | `vm_insiders` COST, pages 1 and 2 | same summary, other rows | | |
| [ ] | `vm_holdings_13f` for 1067983 | Berkshire Hathaway positions and changes | | |
| [ ] | `vm_macro`, then `vm_filings` MSFT with `forms` ["10-K"] | dated series; 10-K only | | |
| [ ] | The five-company request again | same figures, faster (cache filled) | | |
| [ ] | `vm_financials` for MCD, then `vm_valuation` for MCD (0.1.17) | `diluted_shares_latest_basis` about 716 million for 2025, `shares_method` `tagged_rescaled_1e6`, last 3 quarters about 710 million; market cap about 200 billion USD | | |
| [ ] | `vm_financials` for NEE, 10 years (0.1.18) | `capex` known for all 10 years (about 9.6 billion in 2016, 24.6 billion in 2025; 2019 is 12.3 billion, without the Gulf Power purchase), `capex_method` `cash_flow_structure_total`, `capex_note` `includes_investments` | | |
| [ ] | `vm_financials` for RYAN (Ryan Specialty), 2025 (0.1.18) | `capex` about 68 million (it was 3 million: an acquisition line), `capex_method` `cash_flow_structure` | | |
| [ ] | `vm_financials` for V, then INTU (0.1.18) | `debt` still `null` for 2017-2018 (V) and 2017 (INTU), `debt_reason` `unclassified_borrowings` | | |
| [ ] | `vm_financials` for HELE, 10 years (0.1.19) | `capex` known for all 10 years (about 39.2 million in 2026), `capex_reason` null | | |
| [ ] | `vm_financials` for MSFT, `quarterly` (0.1.19) | `fcf` and `sbc` per quarter and in `ttm`; `vm_valuation` MSFT `graham.net_cash_excl_finance_leases` about +36.5 billion | | |
| [ ] | `vm_financials` and `vm_valuation` for JPM, TRV (or another insurer), BXP, BRK-B (0.1.23) | JPM: warning `financial_bank`, block `financial` with every figure `null` and reason `family_not_validated`; an insurer: figures shown (`losses_to_premiums`, `equity`); BXP: `financial_reit`; BRK-B: `financial_other`, no figures; `vm_valuation` block `financial` with `ratios` | | |
| [ ] | `vm_valuation` NKE and F with `price`, GOOGL without price, BRK-B, AMZN (0.1.22) | NKE, F, GOOGL: `cover_shares_basis` `sum_of_classes`, no `share_count_unchecked`; BRK-B: `missing_shares` as in 0.1.20 (no diluted count), no sum; AMZN: `ttm_check` present, `ttm_differs_from_fiscal_year` | | |
| [ ] | `vm_financials` PEP, DELL, BA (debt), COST (`quarterly`), `vm_valuation` MSFT (0.1.21) | debt equals the printed balance sheet (PEP 49,182 million for FY2025); COST four quarters and a `ttm`; MSFT `assumptions` and `inputs` present | | |
| [x] | `vm_valuation` INTC without price and `vm_financials` NKE (0.1.20) | INTC: warning `cover_shares_gap`, market cap unchanged, `cover_shares` shown; NKE: `ebit_discontinuity` `unknown` | 2026-12-11 | both as expected (Claude Code and Claude Desktop) |
| [ ] | `vm_financials` for PDD (0.1.17) | 2024: share count `null`, reason `shares_scale_suspect` (one proof only) | | |

## Notes

Anything unexpected (error text, slow call, missing value): ____________
