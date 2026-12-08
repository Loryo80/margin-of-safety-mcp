# Manual checks: margin-of-safety-mcp in Claude Code and Claude Desktop

Run these by hand after installing the server as described in `README.md` (Installation).
Fill in the date and the result of each line. Nothing here is automated: the automated
tests run the server in memory, not inside a real client.

Tester: ____________   Server version (`vm_version`): ____________

## Claude Code

Setup used (`claude mcp add ...` or `.mcp.json`): ____________

| Done | Check | Date | Result |
|---|---|---|---|
| [ ] | `claude mcp list` shows `margin-of-safety` as connected | | |
| [ ] | `vm_selftest`: SEC ok, FRED ok, Alpaca ok or "not configured" | | |
| [ ] | `vm_financials` for GOOGL: 10 fiscal years, no error | | |
| [ ] | `vm_valuation` for GOOGL without Alpaca keys, passing `market_cap`: EPV and market cap present; without `market_cap`, price-based figures `null` with a reason | | |
| [ ] | Second call of `vm_financials` GOOGL answers in under 60 s (cache filled) | | |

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

Extension installed from the Release (`margin-of-safety-mcp-<version>.mcpb`), form filled in: ____________

| Done | Check | Date | Result |
|---|---|---|---|
| [ ] | The install dialog shows the form: SEC User-Agent (required), FRED key, Alpaca key ID and secret (optional) | | |
| [ ] | `vm_version`: the version of the `.mcpb`, and `true` for each credential filled in | | |
| [ ] | A field left empty is reported `false` by `vm_version` (not an error) | | |
| [ ] | `vm_selftest`: SEC ok, FRED ok, Alpaca ok or "not configured" | | |
| [ ] | `vm_company` and `vm_financials` for one ticker answer without error | | |
| [ ] | Opening a newer `.mcpb` updates the extension (`vm_version` shows the new version) | | |

## Notes

Anything unexpected (error text, slow call, missing value): ____________
