"""Outils chiffres : identite d'un emetteur, historique comptable, valorisation.

Chaque outil appelle un service existant (``service.company_profile``,
``pipeline.company_report``, ``pipeline.valuation_report``) et rend un dict JSON borne par
``fit``. Aucune recommandation ni classe : des chiffres, leurs raisons d'absence et leurs sources.
"""
from __future__ import annotations

from typing import Any

from mcp.server import MCPServer

from value_machine import pipeline
from value_machine.mcp.errors import log, mask, tool_errors
from value_machine.mcp.params import as_of_date as _as_of
from value_machine.mcp.params import invalid as _invalid
from value_machine.mcp.params import response_format as _response_format
from value_machine.mcp.serialize import fit, to_jsonable
from value_machine.providers.sec_edgar import service

MIN_YEARS = 3
MAX_YEARS = 15
DISCLAIMER = "Research data. Not investment advice. No recommendation is produced."
COMPANYFACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik_padded}.json"

# Banques, assurances, foncieres (SIC 6000-6799) : EPV, owner earnings et dette ne s'y lisent
# pas comme ailleurs ; les chiffres sont rendus, avec cet avertissement.
FINANCIAL_SIC = range(6000, 6800)
FINANCIAL_WARNING = "financial_sector_out_of_model"

# Indice joint a la raison d'une capitalisation absente : ce que l'appelant peut faire.
MARKET_CAP_HINTS: dict[str, str] = {
    "missing_price_credentials": "Set ALPACA_API_KEY and ALPACA_SECRET_KEY, or pass market_cap or price.",
    "price_credentials_refused": (
        "Alpaca refused the configured keys (revoked, wrong account, or data outside the "
        "subscription): check ALPACA_API_KEY and ALPACA_SECRET_KEY, or pass market_cap or price."),
    "possible_split_use_market_cap": (
        f"The share count moved {pipeline.SPLIT_GUARD_RATIO}x or more since the last 10-K (a "
        "split, a large issuance or buyback, or a bad cover-page value): pass market_cap."),
    "stale_shares": (
        "The latest cover-page share count was filed before the last 10-K or more than "
        f"{pipeline.COVER_MAX_AGE_DAYS} days before as_of: pass market_cap."),
    "missing_shares": (
        "No usable share count (multi-class issuers usually have none in SEC company facts): "
        "pass market_cap."),
}

# Champs de ``FinancialYear.values`` lus par buffett_metrics, owner_earnings et valuation
# (EPV, OE_0) : la forme concise ne garde qu'eux.
CONCISE_FIELDS: tuple[str, ...] = (
    "revenue", "ebit", "tax_rate_normalized", "nopat", "net_income",
    "ocf", "capex", "sbc",
    "equity", "debt", "excess_cash", "diluted_shares_latest_basis",
)


# ------------------------------------------------------------------ parametres

def _years(years: int) -> int:
    if not MIN_YEARS <= years <= MAX_YEARS:
        raise _invalid(f"years must be between {MIN_YEARS} and {MAX_YEARS}, got {years}.")
    return years


# ------------------------------------------------------------------ calculs purs

def mos(market_cap: float | None, epv_equity: float | None) -> tuple[float | None, str | None]:
    """Marge de securite ``1 - capitalisation / EPV equity`` ; ``(None, raison)`` si incalculable."""
    if market_cap is None:
        return None, "missing_market_cap"
    if epv_equity is None:
        return None, "missing_epv"
    if epv_equity <= 0:
        return None, "non_positive_epv"
    return 1.0 - market_cap / epv_equity, None


def sector_warnings(sic: Any) -> list[str]:
    """``[FINANCIAL_WARNING]`` si le code SIC est dans ``FINANCIAL_SIC`` ; inconnu -> ``[]``."""
    try:
        code = int(str(sic).strip())
    except (TypeError, ValueError):
        return []
    return [FINANCIAL_WARNING] if code in FINANCIAL_SIC else []


async def _warnings(ticker: str) -> list[str]:
    """Avertissements de secteur. Les submissions SEC ont deja ete lues par le rapport
    (historique 8-K) : cache du provider. Un echec de lecture du SIC ne fait jamais echouer
    l'outil (simple avis) : ``[]``, raison au journal (stderr, masquee)."""
    try:
        profile = await service.company_profile(ticker)
    except Exception as exc:  # noqa: BLE001 - avis facultatif : on degrade, on journalise
        log.warning("SIC lookup failed for %s, no sector warning: %s: %s",
                    ticker, type(exc).__name__, mask(str(exc)))
        return []
    return sector_warnings(profile.get("sic"))


def _concise_report(report: pipeline.CompanyReport) -> dict[str, Any]:
    rows = [{"fiscal_year_end": r.fiscal_year_end.isoformat(),
             "original_filing_date": r.original_filing_date.isoformat(),
             **{k: to_jsonable(r.values.get(k)) for k in CONCISE_FIELDS}}
            for r in report.rows]
    return {
        "ticker": report.ticker, "name": report.name, "cik": int(report.cik_padded),
        "buffett": to_jsonable(report.buffett), "flags": to_jsonable(report.flags),
        "rows": rows, "source": COMPANYFACTS_URL.format(cik_padded=report.cik_padded),
    }


# ------------------------------------------------------------------ outils

def register_numbers(server: MCPServer) -> None:
    """Outils chiffres : vm_company, vm_financials, vm_valuation."""

    @server.tool()
    @tool_errors
    async def vm_company(ticker: str) -> dict[str, Any]:
        """Identity of a US-listed issuer from SEC: CIK, name, SIC industry code, exchanges,
        fiscal year end (MMDD) and its most recent 10-K (None with a reason if there is none,
        e.g. a foreign issuer filing 20-F)."""
        return fit(await service.company_profile(ticker))

    @server.tool()
    @tool_errors
    async def vm_financials(ticker: str, years: int = 10, as_of: str | None = None,
                            response_format: str = "concise") -> dict[str, Any]:
        """SEC XBRL financials with Buffett metrics and red flags: 10 fiscal years by default
        (the audited depth; 11 are read for 10 ROIC values). years: 3..15; years beyond 10
        are not verified against printed 10-Ks. as_of: YYYY-MM-DD, nothing filed after it is read (point in time).
        concise: key fields per year; detailed: every field with its source filing.
        Missing data is null with a reason, never 0. warnings: ["financial_sector_out_of_model"]
        for banks, insurers and real estate (SIC 6000-6799), else []."""
        n, t, fmt = _years(years), _as_of(as_of), _response_format(response_format)
        report = await pipeline.company_report(ticker, years=n, as_of=t)
        warnings = await _warnings(report.ticker)
        concise = {**_concise_report(report), "warnings": warnings}
        if fmt == "concise":
            return fit(concise)
        detailed = {**to_jsonable(report), "source": concise["source"], "warnings": warnings}
        return fit(detailed, concise=lambda: concise)

    @server.tool()
    @tool_errors
    async def vm_valuation(ticker: str, as_of: str | None = None, market_cap: float | None = None,
                           price: float | None = None) -> dict[str, Any]:
        """Point-in-time valuation figures at as_of (YYYY-MM-DD, default today): market cap,
        risk-free rate (DGS10), earnings power value (EPV), owner earnings, their yield, the
        growth implied by the price (reverse DCF) and 1 - market cap / EPV equity.
        Market cap comes from Alpaca prices when configured, or from ONE value you give:
        market_cap (USD) or price (USD per share); give the price or market cap as of as_of.
        A given value is used as is and Alpaca is not called. With price, shares are the latest
        cover-page count (dei EntityCommonStockSharesOutstanding, 10-K or 10-Q) filed on or
        before as_of, shown with shares_filed. Market cap is null (with a reason) if that count
        was filed before the last 10-K or more than 120 days before as_of (stale_shares), or if
        it moved 1.5x or more against the last 10-K's diluted share count (a split, a large
        issuance or buyback, or a bad cover value: possible_split_use_market_cap). A split
        between that cover filing and as_of is not detected: check shares_filed, or give
        market_cap. Multi-class issuers (e.g. GOOGL, BRK-B) usually get null in price mode,
        because SEC company facts carry no per-class share counts: pass market_cap. If an
        issuer tags only one class's count without a class label, price mode can understate
        the market cap: pass market_cap for multi-class issuers.
        market_cap_source names the path used ("alpaca", "user_market_cap", "user_price",
        "none") and stays "user_price" when the market cap is null with a reason.
        Price-based figures without a market cap are null with a reason and a hint.
        warnings: ["financial_sector_out_of_model"] for SIC 6000-6799, else []. No recommendation."""
        t = _as_of(as_of)
        try:
            pipeline.check_user_value(market_cap, price)
        except ValueError as exc:
            raise _invalid(str(exc)) from None
        r = await pipeline.valuation_report(ticker, as_of=t, missing_prices_ok=True,
                                            market_cap=market_cap, price=price)
        warnings = await _warnings(r.company.ticker)
        margin, margin_reason = mos(r.market_cap, getattr(r.epv, "equity", None))
        return fit({
            "ticker": r.company.ticker, "name": r.company.name, "cik": int(r.company.cik_padded),
            "t": to_jsonable(r.t), "price_day": to_jsonable(r.price_day),
            "raw_close": to_jsonable(r.raw_close), "shares": to_jsonable(r.shares),
            "shares_filed": to_jsonable(r.shares_filed),
            "market_cap": to_jsonable(r.market_cap), "market_cap_reason": r.market_cap_reason,
            "market_cap_hint": MARKET_CAP_HINTS.get(r.market_cap_reason or ""),
            "market_cap_source": r.market_cap_source,
            "rf": to_jsonable(r.rf),
            "dgs10": ({"value": to_jsonable(r.dgs10[0]), "date": to_jsonable(r.dgs10[1])}
                      if r.dgs10 else None),
            "epv": to_jsonable(r.epv), "oe0": to_jsonable(r.oe0),
            "oe_yield": to_jsonable(r.oe_yield), "implied_growth": to_jsonable(r.implied_growth),
            "margin_of_safety": to_jsonable(margin), "margin_of_safety_reason": margin_reason,
            "warnings": warnings, "disclaimer": DISCLAIMER,
        })
