"""Outils chiffres : identite d'un emetteur, historique comptable, valorisation.

Chaque outil appelle un service existant (``service.company_profile``,
``pipeline.company_report``, ``pipeline.valuation_report``) et rend un dict JSON borne par
``fit``. Aucune recommandation ni classe : des chiffres, leurs raisons d'absence et leurs sources.
"""
from __future__ import annotations

from typing import Any

from mcp.server import MCPServer

from value_machine import pipeline
from value_machine.quant import valuation as _valuation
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
        "split, an issuance or buyback of 20% or more, or a bad cover-page value): pass market_cap."),
    "stale_shares": (
        "The latest cover-page share count was filed before the last 10-K or more than "
        f"{pipeline.COVER_MAX_AGE_DAYS} days before as_of: pass market_cap."),
    "missing_shares": (
        "No diluted share count in the last 10-K (SEC company facts): pass market_cap."),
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


def financial_epv() -> dict[str, Any]:
    """EPV des banques, assureurs et foncieres (SIC 6000-6799) : non calculee (REGISTER 0.1.4) ;
    leur resultat d'exploitation porte les interets, l'EPV n'y a pas de sens."""
    return {"operations": None, "equity": None, "reason": FINANCIAL_WARNING}


def capex_warnings(flags: Any) -> list[str]:
    """``["capex_surge"]`` si ce drapeau du dernier exercice est leve (seuil gele des red_flags) :
    l'owner earnings retient alors une CapEx de maintenance bien inferieure a la CapEx reelle."""
    return ["capex_surge"] if "capex_surge" in getattr(flags, "raised", ()) else []


def sector_warnings(sic: Any) -> list[str]:
    """``[FINANCIAL_WARNING]`` si le code SIC est dans ``FINANCIAL_SIC`` ; inconnu -> ``[]``."""
    try:
        code = int(str(sic).strip())
    except (TypeError, ValueError):
        return []
    return [FINANCIAL_WARNING] if code in FINANCIAL_SIC else []


LISTING_MIN_PRICE_USD = 1.0                       # REGISTER "Serveur MCP 0.1.2 - prix implicite"
LISTED_EXCHANGES = frozenset({"NYSE", "Nasdaq"})
LISTING_WARNING = "implied_price_below_listing_minimum"
# REGISTER "prix implicite, amendement 1" : avertissement seulement sur une valeur fournie
USER_VALUE_SOURCES = frozenset({"user_market_cap", "user_price"})


def implied_price(market_cap: float | None, shares: float | None) -> float | None:
    """``capitalisation / actions diluees du dernier 10-K`` ; None si l'un est inconnu ou actions <= 0."""
    if market_cap is None or shares is None or shares <= 0:
        return None
    return market_cap / shares


def listing_warnings(price: float | None, exchanges: Any, source: str | None) -> list[str]:
    """``[LISTING_WARNING]`` si la capitalisation vient d'une valeur fournie (``source`` dans
    ``USER_VALUE_SOURCES``, amendement 1), ``price < 1 $`` (strict) et un emetteur NYSE ou Nasdaq
    (casse ignoree). Jamais pour un prix Alpaca : apres un split depuis le 10-K, le prix
    implicite (base d'actions du 10-K) n'est pas le cours cote.

    Limite assumee (revue, documentee seulement) : en mode ``market_cap``, une capitalisation
    juste apres un regroupement d'actions depuis le 10-K peut lever l'avertissement, car le
    prix implicite reste sur la base d'actions du 10-K ; la page de garde n'y est pas lue. En
    mode ``price``, un ecart >= ``SPLIT_GUARD_RATIO`` annule deja la capitalisation, donc
    aucun prix implicite ni avertissement : un test de split ici n'ajouterait rien."""
    if source not in USER_VALUE_SOURCES:
        return []
    if price is None or not price < LISTING_MIN_PRICE_USD:
        return []
    listed = {e.lower() for e in LISTED_EXCHANGES}
    names = {str(e).strip().lower() for e in (exchanges or [])}
    return [LISTING_WARNING] if names & listed else []


async def _profile_warnings(ticker: str) -> tuple[list[str], list[str]]:
    """``(avertissements de secteur, bourses)``, une seule lecture du profil. Les submissions SEC
    ont deja ete lues par le rapport (historique 8-K) : cache du provider. Un echec de lecture
    ne fait jamais echouer l'outil (simple avis) : ``([], [])``, raison au journal (stderr, masquee)."""
    try:
        profile = await service.company_profile(ticker)
    except Exception as exc:  # noqa: BLE001 - avis facultatif : on degrade, on journalise
        log.warning("SIC lookup failed for %s, no sector warning: %s: %s",
                    ticker, type(exc).__name__, mask(str(exc)))
        return [], []
    return sector_warnings(profile.get("sic")), list(profile.get("exchanges") or [])


async def _warnings(ticker: str) -> list[str]:
    """Avertissements de secteur (voir ``_profile_warnings``)."""
    return (await _profile_warnings(ticker))[0]


def years_note(returned: int, as_of: Any) -> str:
    """Note quand moins d'exercices que demandes existent ; singulier/pluriel, date seulement si as_of."""
    when = f" on or before {as_of.isoformat()}" if as_of is not None else ""
    verb = "fiscal year was" if returned == 1 else "fiscal years were"
    return f"only {returned} {verb} filed in XBRL{when}"


def _debt_components(debt: Any) -> dict[str, float] | None:
    if debt is None or not debt.components:
        return None
    return {tag: to_jsonable(v) for tag, v in debt.components}


def _concise_report(report: pipeline.CompanyReport) -> dict[str, Any]:
    rows = [{"fiscal_year_end": r.fiscal_year_end.isoformat(),
             "original_filing_date": r.original_filing_date.isoformat(),
             **{k: to_jsonable(r.values.get(k)) for k in CONCISE_FIELDS},
             # composantes de la dette (element XBRL -> valeur) et methode ; null si dette inconnue
             "debt_components": _debt_components(r.debt), "debt_method": r.debt.method if r.debt else None}
            for r in report.rows]
    return {
        "ticker": report.ticker, "name": report.name, "cik": int(report.cik_padded),
        "buffett": to_jsonable(report.buffett), "flags": to_jsonable(report.flags),
        "rows": rows, "source": COMPANYFACTS_URL.format(cik_padded=report.cik_padded),
        "history_note": report.history_note,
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
        (the audited depth). One more year is read for the opening balance of the first ROIC,
        and up to 10 earlier fiscal years (SEC company facts only) for the CapEx median and
        capex_surge. years: 3..15; years beyond 10
        are not verified against printed 10-Ks. as_of: YYYY-MM-DD, nothing filed after it is read (point in time).
        concise: key fields per year; detailed: every field with its source filing.
        Missing data is null with a reason, never 0. debt_method says which debt definition
        the year used: "incl_finance_leases" (a total tag that includes finance-lease
        liabilities), "excl_finance_leases" (a total tag without them), "noncurrent_components"
        (debt rebuilt from its tagged parts), "none_reported_instance" (the filing shows no
        borrowings: 0) or "unavailable"; suffix "_later_filing" when a later 10-K supplied the
        value. debt_components lists the parts that sum to the debt value; operating leases
        are never debt.
        warnings: ["financial_sector_out_of_model"] for banks, insurers and real estate
        (SIC 6000-6799), else [].
        history_note: null, or a sentence when an early filing has conflicting XBRL values and
        only the opening year (not up to 10 earlier years) fed the CapEx median and capex_surge."""
        n, t, fmt = _years(years), _as_of(as_of), _response_format(response_format)
        report = await pipeline.company_report(ticker, years=n, as_of=t)
        warnings = await _warnings(report.ticker)
        concise = {**_concise_report(report), "warnings": warnings, "years_requested": n,
                   "years_returned": len(report.rows)}
        if len(report.rows) < n:
            concise["years_note"] = years_note(len(report.rows), t)
        coverage = {k: concise[k] for k in ("years_requested", "years_returned", "years_note") if k in concise}
        if fmt == "concise":
            return fit(concise)
        detailed = {**to_jsonable(report), "source": concise["source"], "warnings": warnings, **coverage}
        detailed.pop("history", None)               # exercices de mediane seulement : hors fenetre affichee
        return fit(detailed, concise=lambda: concise)

    def _rf_rule() -> str:
        pct = f"{_valuation.RF_FLOOR * 100:g}%"
        return f"max(DGS10, {pct})"

    def _rf_floor_applied(dgs10: Any) -> bool | None:
        """True if the floor binds (DGS10 strictly below it); a tie leaves it not applied."""
        if not dgs10:
            return None
        return dgs10[0] / 100 < _valuation.RF_FLOOR

    @server.tool()
    @tool_errors
    async def vm_valuation(ticker: str, as_of: str | None = None, market_cap: float | None = None,
                           price: float | None = None) -> dict[str, Any]:
        """Point-in-time valuation figures at as_of (YYYY-MM-DD, default today): market cap,
        risk-free rate rf = max(DGS10, 4%) (rf_rule; rf_floor_applied is true when DGS10 is below
        the floor, false when DGS10 is at or above it, null if DGS10 is unknown), earnings power value (EPV), owner earnings, their yield, the
        growth implied by the price (reverse DCF) and 1 - market cap / EPV equity.
        Owner earnings = OCF - maintenance CapEx - SBC; maintenance CapEx = min(CapEx, median
        CapEx/revenue over up to 10 fiscal years ending that year x revenue).
        Market cap comes from Alpaca prices when configured, or from ONE value you give:
        market_cap (USD) or price (USD per share); give the price or market cap as of as_of.
        A given value is used as is and Alpaca is not called. With price, market cap = price x
        diluted shares of the last 10-K; the latest cover-page count (dei
        EntityCommonStockSharesOutstanding, 10-K or 10-Q, filed on or before as_of) is only a
        freshness and split check, shown as cover_shares and cover_shares_filed. shares and
        shares_filed are always the diluted shares of the last 10-K and its filing date
        (shares_basis). Market cap is null (with a reason) if the cover count was filed before
        the last 10-K or more than 120 days before as_of (stale_shares), or if it moved 1.2x or
        more against the last 10-K's diluted share count (a split, even 6:5, 5:4 or 4:3; a
        share count change of 20% or more; or a bad cover value: possible_split_use_market_cap). A split between that cover filing
        and as_of is not detected: check cover_shares_filed, or give market_cap. With no usable
        cover count (none filed, or one value per share class, e.g. GOOGL/GOOG), the market cap
        is still price x diluted shares of the last 10-K, with warning share_count_unchecked
        (freshness and split checks not run). Multi-class issuers: the diluted share count
        covers all classes, so a market cap from one class's price (Alpaca or price mode)
        assumes every class trades at that price; GOOGL and GOOG therefore give slightly
        different market caps (the real price gap between classes). For an exact figure, pass
        market_cap. If an issuer tags only one class's count without a class label, the
        cover check can be wrong: pass market_cap.
        market_cap_source names the path used ("alpaca", "user_market_cap", "user_price",
        "none") and stays "user_price" when the market cap is null with a reason.
        Price-based figures without a market cap are null with a reason and a hint.
        implied_price = market cap / diluted shares of the last 10-K, so it is on the last 10-K's
        share basis and differs from the quoted price after a split since that 10-K. Warning
        implied_price_below_listing_minimum only when you gave market_cap or price and
        implied_price is under $1 for a NYSE or Nasdaq issuer (check the value you gave); never
        for Alpaca prices. After a reverse split since the last 10-K, a correct market_cap can
        still raise it (implied_price stays on the 10-K share basis).
        warnings, in this order: "financial_sector_out_of_model" for SIC 6000-6799 (epv is then
        null with that reason, since operating income of banks and insurers includes interest,
        so margin_of_safety is null too); "share_count_unchecked" (above); "capex_surge" when
        the latest fiscal year's CapEx/revenue is well above its median (owner earnings then
        count much less CapEx as maintenance than was spent); the listing warning above. history_note: same as vm_financials (null, or why fewer
        earlier years fed the CapEx median behind owner earnings). No recommendation."""
        t = _as_of(as_of)
        try:
            pipeline.check_user_value(market_cap, price)
        except ValueError as exc:
            raise _invalid(str(exc)) from None
        r = await pipeline.valuation_report(ticker, as_of=t, missing_prices_ok=True,
                                            market_cap=market_cap, price=price)
        sector, exchanges = await _profile_warnings(r.company.ticker)
        price_implied = implied_price(r.market_cap, r.shares)
        warnings = [*sector, *r.warnings, *capex_warnings(r.company.flags),
                    *listing_warnings(price_implied, exchanges, r.market_cap_source)]
        epv = financial_epv() if FINANCIAL_WARNING in sector else to_jsonable(r.epv)
        margin, margin_reason = mos(r.market_cap, epv.get("equity") if isinstance(epv, dict) else None)
        return fit({
            "ticker": r.company.ticker, "name": r.company.name, "cik": int(r.company.cik_padded),
            "t": to_jsonable(r.t), "price_day": to_jsonable(r.price_day),
            "raw_close": to_jsonable(r.raw_close), "shares": to_jsonable(r.shares),
            "shares_filed": to_jsonable(r.shares_filed), "shares_basis": r.shares_basis,
            "cover_shares": to_jsonable(r.cover_shares),
            "cover_shares_filed": to_jsonable(r.cover_shares_filed),
            "implied_price": to_jsonable(price_implied),
            "market_cap": to_jsonable(r.market_cap), "market_cap_reason": r.market_cap_reason,
            "market_cap_hint": MARKET_CAP_HINTS.get(r.market_cap_reason or ""),
            "market_cap_source": r.market_cap_source,
            "rf": to_jsonable(r.rf), "rf_rule": _rf_rule(),
            "rf_floor_applied": _rf_floor_applied(r.dgs10),
            "dgs10": ({"value": to_jsonable(r.dgs10[0]), "date": to_jsonable(r.dgs10[1])}
                      if r.dgs10 else None),
            "epv": epv, "oe0": to_jsonable(r.oe0),
            "history_note": r.company.history_note,
            "oe_yield": to_jsonable(r.oe_yield), "implied_growth": to_jsonable(r.implied_growth),
            "margin_of_safety": to_jsonable(margin), "margin_of_safety_reason": margin_reason,
            "warnings": warnings, "disclaimer": DISCLAIMER,
        })
