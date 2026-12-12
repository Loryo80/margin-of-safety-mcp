"""Outils chiffres : identite d'un emetteur, historique comptable, valorisation.

Chaque outil appelle un service existant (``service.company_profile``,
``pipeline.company_report``, ``pipeline.valuation_report``) et rend un dict JSON borne par
``fit``. Aucune recommandation ni classe : des chiffres, leurs raisons d'absence et leurs sources.
"""
from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from typing import Annotated, Any

from mcp.server import MCPServer
from pydantic import Field

from value_machine import pipeline
from value_machine.mcp.errors import log, mask, tool_errors
from value_machine.mcp.params import AsOf, ResponseFormat, Ticker, read_only
from value_machine.mcp.params import as_of_date as _as_of
from value_machine.mcp.params import invalid as _invalid
from value_machine.mcp.params import response_format as _response_format
from value_machine.mcp.serialize import compact_json, fit, to_jsonable
from value_machine.providers.sec_edgar import calculation, instance, service
from value_machine.providers.sec_edgar.errors import EdgarError
from value_machine.quant import balance_structure as _bs
from value_machine.quant import buffett_metrics as _bm
from value_machine.quant import capital as _capital
from value_machine.quant import financial_family as _ffam
from value_machine.quant import financials_10y as _f10
from value_machine.quant import graham_metrics as _graham
from value_machine.quant import normalizer as _nz
from value_machine.quant import parser_xbrl as _px
from value_machine.quant import quarterly as _quarterly
from value_machine.quant import revenue as _revenue
from value_machine.quant import scores as _scores
from value_machine.quant import trends as _trends
from value_machine.quant import valuation as _valuation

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
    "shares_scale_suspect": (
        "The last 10-K's share count looks 1,000x or 1,000,000x off and the same filing does not prove the right "
        "one. Pass market_cap."),
    "implausible_market_cap": (
        "The computed market cap is under 1,000,000 USD for an issuer with more revenue than that: a share "
        "count or price on the wrong scale. Pass market_cap."),
    "possible_split_use_market_cap": (
        f"The share count moved {pipeline.SPLIT_GUARD_RATIO}x or more since the last 10-K (a "
        "split, an issuance or buyback of 20% or more, or a bad cover-page value): pass market_cap."),
    "split_since_last_10k": (
        "Alpaca shows a stock split between the last 10-K's share count (shares_filed) and "
        "as_of (split_factor): the price and the share count are on different bases. Pass "
        "market_cap."),
    "stale_shares": (
        "The latest cover-page share count was filed before the last 10-K or more than "
        f"{pipeline.COVER_MAX_AGE_DAYS} days before as_of: pass market_cap."),
    "missing_shares": (
        "No diluted share count in the last 10-K (SEC company facts): pass market_cap."),
}

# Entrees des scores rendues en forme concise (REGISTER 0.1.8, point 1) ; ``cost_of_revenue``
# (champ de service du repli) et ``gross_profit_method`` restent en forme detaillee seulement.
CONCISE_SCORE_FIELDS: tuple[str, ...] = ("total_assets", "retained_earnings", "gross_profit")

# Champs de ``FinancialYear.values`` lus par buffett_metrics, owner_earnings et valuation
# (EPV, OE_0), plus dividendes et rachats (REGISTER 0.1.7) et entrees des scores (0.1.8) :
# la forme concise ne garde qu'eux.
CONCISE_FIELDS: tuple[str, ...] = (
    "revenue", "ebit", "tax_rate_normalized", "nopat", "net_income",
    "ocf", "capex", "sbc", "interest_expense",
    "equity", "debt", "excess_cash", "diluted_shares_latest_basis",
    *_f10.CAPITAL_FIELDS,
    *CONCISE_SCORE_FIELDS,
)

# Blocs de vm_financials que ``sections`` choisit, dans l'ordre de la documentation ; le reste de la
# reponse (identite, avertissements, trous, couverture) est toujours rendu.
BLOCKS: tuple[str, ...] = ("rows", "buffett", "flags", "quarterly", "capital_allocation", "trends", "scores", "financial")
HINT_FINANCIALS = "ask for fewer blocks (sections), fewer years or the concise format."
# Ce que le resume garde de chaque score d'un exercice ; le detail est rendu sur demande.
SCORE_SUMMARY: dict[str, tuple[str, ...]] = {
    "piotroski": ("score", "reason", "components_known"),
    "altman_z2": ("score", "reason"),
    "beneish": ("score", "reason", "components_known"),
}


# ------------------------------------------------------------------ parametres

def _years(years: int) -> int:
    if not MIN_YEARS <= years <= MAX_YEARS:
        raise _invalid(f"years must be between {MIN_YEARS} and {MAX_YEARS}, got {years}.")
    return years


# ------------------------------------------------------------------ calculs purs

def _sections(raw: list[str] | None) -> tuple[str, ...] | None:
    """Blocs demandes, dans l'ordre de ``BLOCKS`` ; ``None`` si rien n'est demande. Casse, espaces et
    doublons ignores ; nom inconnu -> ``INVALID_PARAMS``."""
    wanted = {s.strip().casefold() for s in raw or () if s.strip()}
    if not wanted:
        return None
    unknown = sorted(wanted - set(BLOCKS))
    if unknown:
        raise _invalid(f"unknown section(s) {unknown}; expected any of {', '.join(BLOCKS)}.")
    return tuple(b for b in BLOCKS if b in wanted)


def select_blocks(payload: dict[str, Any], chosen: tuple[str, ...] | None) -> dict[str, Any]:
    """``payload`` reduit aux blocs ``chosen`` ; les autres sont nommes dans ``sections_omitted`` :
    un bloc omis ne se lit pas comme une donnee absente. ``None`` : tout, sans cette cle."""
    if chosen is None:
        return payload
    omitted = [b for b in BLOCKS if b not in chosen]
    return {**{k: v for k, v in payload.items() if k not in omitted}, "sections_omitted": omitted}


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
    return {"operations": None, "equity": None, "reason": FINANCIAL_WARNING, "missing_inputs": []}


def capex_warnings(flags: Any) -> list[str]:
    """``["capex_surge"]`` si ce drapeau du dernier exercice est leve (seuil gele des red_flags) :
    l'owner earnings retient alors une CapEx de maintenance bien inferieure a la CapEx reelle."""
    return ["capex_surge"] if "capex_surge" in getattr(flags, "raised", ()) else []


def mixed_revenue_warnings(report: pipeline.CompanyReport) -> list[str]:
    """``["mixed_revenue_definitions"]`` si les annees lues (fenetre et historique) melangent un CA
    corrige et un CA douteux (REGISTER 0.1.13)."""
    return [_revenue.MIXED_DEFINITIONS] if _revenue.is_mixed((*report.history, *report.rows)) else []


SECTOR_UNKNOWN = "sector_unknown"                 # REGISTER 0.1.21, S29.5


def sector_warnings(sic: Any) -> list[str]:
    """``[FINANCIAL_WARNING]`` si le code SIC est dans ``FINANCIAL_SIC`` ; absent ou non numerique
    -> ``[SECTOR_UNKNOWN]`` (une financiere sans SIC ne passe plus sans avertissement)."""
    try:
        code = int(str(sic).strip())
    except (TypeError, ValueError):
        return [SECTOR_UNKNOWN]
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


GRAHAM_MEASURES = ("net_cash", "net_cash_to_cap", "net_cash_excl_finance_leases", "current_ratio", "ncav", "ncav_to_cap",
                   "pe", "pb", "pe_x_pb")


def graham_block(rows: Any, market_cap: float | None, price: float | None, flags: Any) -> dict[str, Any]:
    """Mesures de Graham du dernier exercice, au prix implicite (REGISTER 0.1.5, point 1).
    Chaque mesure : valeur + raison ; reperes publies affiches seulement, aucune comparaison."""
    g = _graham.at_price(rows, market_cap, price)
    out: dict[str, Any] = {"fiscal_year_end": g.fiscal_year_end.isoformat()}
    for name in GRAHAM_MEASURES:
        ratio = getattr(g, name)
        out[name], out[f"{name}_reason"] = to_jsonable(ratio.value), ratio.reason
    out["ncav_to_cap_reference"] = _graham.NCAV_TO_CAP_REFERENCE
    out["pe_x_pb_reference"] = _graham.PE_X_PB_REFERENCE
    out["rd_intensive"] = flags["rd_intensive"].status
    out["pe_price"] = to_jsonable(price)
    out["pe_price_basis"] = "implied_price"
    return out


def valuation_assumptions(rf: float | None) -> dict[str, Any]:
    """Hypotheses gelees de la valorisation, lues dans ``quant.valuation`` (REGISTER 0.1.21, S29 ; jamais recopiees)."""
    return {"hurdle_rate": _valuation.HURDLE, "terminal_growth": _valuation.TERMINAL_GROWTH,
            "horizon_years": _valuation.HORIZON_YEARS, "epv_premium": _valuation.EPV_PREMIUM,
            "epv_discount_rate": None if rf is None else _valuation.wacc_epv(rf), "rf_floor": _valuation.RF_FLOOR}


EPV_DETAIL_FIELDS = ("margin_median", "margin_years", "tax_rate_median", "revenue", "revenue_fiscal_year_end",
                     "nopat", "discount_rate")


def epv_detail_payload(rows: Any, rf: float | None, financial_reason: str | None) -> dict[str, Any]:
    """S33.1 : composantes de ``epv.operations`` ; tout null avec la raison quand le NOPAT n'est pas calcule."""
    reason = financial_reason or (None if rf is not None else "missing_dgs10")
    parts = _valuation.nopat_parts(rows) if reason is None else None
    if parts is None or parts.value is None:
        return {**dict.fromkeys(EPV_DETAIL_FIELDS), "reason": reason or parts.reason}
    values = (parts.margin_median, parts.margin_years, parts.tax_rate_median, parts.revenue,
              parts.revenue_fiscal_year_end, parts.value, _valuation.wacc_epv(rf))
    return {**{k: to_jsonable(x) for k, x in zip(EPV_DETAIL_FIELDS, values)}, "reason": None}


NON_POSITIVE_REVENUE = "non_positive_revenue"


def margin_ttm_payload(block: _quarterly.QuarterlyBlock | None, financial_reason: str | None) -> dict[str, Any]:
    """S35.3 : ``quarterly.ttm.operating_income / quarterly.ttm.revenue`` (memes valeurs que vm_financials, aucun repli)."""
    ttm = block.ttm if block is not None else None
    end = ttm.period_end.isoformat() if ttm is not None else None
    value, reason = None, financial_reason
    if reason is None and ttm is None:
        reason = (block.reason if block is not None else None) or QUARTERLY_NOT_COMPUTED
    elif reason is None:
        revenue, income = ttm.values["revenue"], ttm.values["operating_income"]
        if revenue.value is None:
            reason = revenue.reason or _quarterly.MISSING_INPUT
        elif income.value is None:
            reason = income.reason or _quarterly.MISSING_INPUT
        elif revenue.value <= 0:
            reason = NON_POSITIVE_REVENUE
        else:
            value = income.value / revenue.value
    return {"operating_margin_ttm": to_jsonable(value), "operating_margin_ttm_period_end": end,
            "operating_margin_ttm_reason": reason}


def oe0_detail_payload(detail: _valuation.OEDetail, financial_reason: str | None) -> dict[str, Any]:
    """S33.2 : composantes de ``oe0`` ; ``oe0 - fcf_after_sbc = growth_capex_excluded``."""
    if financial_reason is not None:
        detail = _valuation.OEDetail(reason=financial_reason)
    return {f.name: to_jsonable(getattr(detail, f.name)) for f in dataclasses.fields(detail)}


def valuation_inputs(rows: Any) -> dict[str, Any] | None:
    """Exercice et depot lus pour l'EPV et le cash net : dernier exercice de ``rows``."""
    if not rows:
        return None
    last = max(rows, key=lambda r: r.fiscal_year_end)
    original = last.original or last.sources.get("revenue")
    return {"fiscal_year_end": last.fiscal_year_end.isoformat(),
            "accession": original.accession if original else None,
            "filed": last.original_filing_date.isoformat(),
            "excess_cash": to_jsonable(last["excess_cash"]), "debt": to_jsonable(last["debt"]),
            "debt_accession": last.debt.accession if last.debt else None}


def listing_warnings(price: float | None, exchanges: Any, source: str | None) -> list[str]:
    """``[LISTING_WARNING]`` si la capitalisation vient d'une valeur fournie (``source`` dans
    ``USER_VALUE_SOURCES``, amendement 1), ``price < 1 $`` (strict) et un emetteur NYSE ou Nasdaq
    (casse ignoree). Jamais pour un prix Alpaca : apres un split depuis le 10-K, le prix
    implicite (base d'actions du 10-K) n'est pas le cours cote.

    Limite assumee (revue, documentee seulement) : en mode ``market_cap``, une capitalisation
    juste apres un regroupement d'actions depuis le 10-K peut lever l'avertissement, car le
    prix implicite reste sur la base d'actions du 10-K ; la page de garde n'y est pas lue. En
    mode ``price``, un ecart >= ``SPLIT_GUARD_RATIO`` annule deja la capitalisation, donc
    aucun prix implicite ni avertissement ; un split vu par Alpaca depuis le 10-K (0.1.12)
    annule aussi la capitalisation : un test de split ici n'ajouterait rien."""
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
    ne fait jamais echouer l'outil (simple avis) : ``([SECTOR_UNKNOWN], [])``, raison au journal (stderr, masquee)."""
    try:
        profile = await service.company_profile(ticker)
    except Exception as exc:  # noqa: BLE001 - avis facultatif : on degrade, on journalise
        log.warning("SIC lookup failed for %s, sector unknown: %s: %s",
                    ticker, type(exc).__name__, mask(str(exc)))
        return [SECTOR_UNKNOWN], []
    return sector_warnings(profile.get("sic")), list(profile.get("exchanges") or [])


async def _warnings(ticker: str) -> list[str]:
    """Avertissements de secteur (voir ``_profile_warnings``)."""
    return (await _profile_warnings(ticker))[0]


FAMILY_NOT_VALIDATED = "family_not_validated"                # REGISTER 0.1.23, S31.9


def _figure_out(fig: Any, shown: bool, detailed: bool) -> dict[str, Any]:
    if not shown:
        return {"value": None, "reason": FAMILY_NOT_VALIDATED}
    out: dict[str, Any] = {"value": to_jsonable(fig.value), "reason": fig.reason}
    if detailed:
        out["tags"], out["method"] = list(fig.tags), fig.method
    return out


def financial_payload(block: Any, validated: Mapping[str, bool], *, detailed: bool) -> dict[str, Any] | None:
    """Bloc ``financial`` (S31.5 a S31.8) : famille, exercice, depot et chiffres ``{value, reason}`` ; une famille non validee
    (S31.9) rend chaque valeur null avec ``family_not_validated``. ``None`` sans bloc (hors financieres)."""
    if block is None:
        return None
    shown = bool(validated.get(block.family))
    out: dict[str, Any] = {"family": block.family, "fiscal_year_end": block.fiscal_year_end.isoformat(),
                           "accession": block.accession, "validated": shown,
                           "figures": {name: _figure_out(fig, shown, detailed) for name, fig in block.figures.items()}}
    if not block.figures:
        out["reason"] = "no_family_figures"
    return out


# famille -> (ratio, chiffre au denominateur, base du numerateur, raison d'un denominateur nul ou negatif)
_PRICE_RATIOS = {"bank": ("price_to_tbv", "tce", "market_cap", "non_positive_tce"),
                 "reit": ("price_to_ffo", "ffo_per_share", "price", "non_positive_ffo"),
                 "bdc": ("price_to_nav", "nav_per_share", "price", "non_positive_nav")}


def price_ratios_payload(block: Any, market_cap: float | None, price: float | None,
                         validated: Mapping[str, bool]) -> dict[str, Any]:
    """Ratios de prix observes d'une famille (P/TBV, P/FFO, P/NAV), jamais une valeur cible ; ``price`` = prix implicite."""
    out: dict[str, Any] = {"family": block.family, "ratios": {}}
    spec = _PRICE_RATIOS.get(block.family)
    if spec is None:
        return out
    name, figure, basis, non_positive = spec
    value: float | None = None
    fig = block.figures.get(figure)
    numerator = market_cap if basis == "market_cap" else price
    if not validated.get(block.family):
        reason: str | None = FAMILY_NOT_VALIDATED
    elif numerator is None:
        reason = "missing_market_cap" if basis == "market_cap" else "missing_price"
    elif fig is None or fig.value is None:
        reason = fig.reason if fig is not None else "not_reported"
    elif fig.value <= 0:
        reason = non_positive
    else:
        value, reason = numerator / fig.value, None
    out["ratios"][name] = {"value": to_jsonable(value), "reason": reason}
    return out


async def _family_block(report: pipeline.CompanyReport, as_of: date | None) -> Any:
    """Bloc de la famille de ``report`` ; toute erreur -> None, journal ticker et type (un avis ne fait jamais echouer l'outil)."""
    if report.family is None:
        return None
    try:
        cf = await pipeline.company_facts(report.cik_padded)
        return await pipeline.family_block(report.ticker, int(report.cik_padded), cf, report.family, as_of)
    except Exception as exc:  # noqa: BLE001 - bloc facultatif : on degrade, on journalise
        log.warning("family block skipped for %s: %s", report.ticker, type(exc).__name__)
        return None


async def _financial_only(ticker: str, years: int, as_of: date | None) -> dict[str, Any] | None:
    """Reponse de ``vm_financials`` d'une financiere sans chiffre d'affaires annuel (BDC, S31.8) : le bloc ``financial`` seul.
    None si l'emetteur n'est d'aucune famille ou si rien ne se lit : l'appelant garde alors son erreur."""
    try:
        ident = await service.resolve_ticker(ticker)
        cf = await pipeline.company_facts(ident["cik_padded"])
        family = _ffam.detect_family(cf, (await service.company_profile(ticker)).get("sic"), as_of=as_of)
        if family != "bdc":                                     # S31.8 : seule une BDC remplace l'erreur
            return None
        block = await pipeline.family_block(ident["ticker"], ident["cik"], cf, family, as_of)
    except Exception as exc:  # noqa: BLE001 - repli facultatif : on garde l'erreur d'origine
        log.warning("financial-only reading skipped for %s: %s", ticker, type(exc).__name__)
        return None
    if block is None:
        return None
    return {"ticker": ident["ticker"], "name": ident["name"], "cik": int(ident["cik"]), "rows": [],
            "reason": "no_annual_revenue", "warnings": _ffam.family_warning(family),
            "financial": financial_payload(block, _ffam.FAMILY_VALIDATED, detailed=False),
            "years_requested": years, "years_returned": 0, "disclaimer": DISCLAIMER}


def years_note(returned: int, as_of: Any) -> str:
    """Note quand moins d'exercices que demandes ont pu etre lus ; singulier/pluriel, date seulement si as_of."""
    when = f" on or before {as_of.isoformat()}" if as_of is not None else ""
    noun = "fiscal year" if returned == 1 else "fiscal years"
    return f"only {returned} {noun} could be read from SEC XBRL data{when}"


def _debt_components(debt: Any) -> dict[str, float] | None:
    if debt is None or not debt.components:
        return None
    return {tag: to_jsonable(v) for tag, v in debt.components}


# Bloc quarterly (REGISTER 0.1.6, point 7) : texte exact de "basis".
QUARTERLY_BASIS = ("unaudited 10-Q figures and audited 10-K figures; quarters derived as stated "
                   "in method")
QUARTERLY_NOT_COMPUTED = "not_computed"
_QUARTERLY_FIELDS = (*_quarterly.FLOW_FIELDS, _quarterly.FCF_FIELD, _quarterly.SHARES_FIELD)


def quarterly_payload(block: _quarterly.QuarterlyBlock | None,
                      fiscal_years: Sequence[tuple[date, date]] = (), financial: bool = False) -> dict[str, Any]:
    """Bloc ``quarterly`` de vm_financials, meme dict en concise et detailed. ``fiscal_years``
    (debut, fin) donne la fin de l'exercice d'un trimestre ; exercice en cours -> null.
    ``block`` None (calcul en echec, point 9) -> aucun trimestre, raison ``not_computed``.
    ``financial`` (SIC 6000-6799, S30.4) : ``non_operating_gap`` inconnu, jamais d'avertissement."""
    if block is None:
        return {"basis": QUARTERLY_BASIS, "quarters": [], "ttm": None,
                "reason": QUARTERLY_NOT_COMPUTED, "warnings": []}
    ends = dict(fiscal_years)
    quarters = []
    for q in block.quarters:
        out: dict[str, Any] = {
            "fiscal_year_start": q.fiscal_year_start.isoformat(),
            "fiscal_year_end": to_jsonable(ends.get(q.fiscal_year_start)),
            "fiscal_quarter": f"Q{q.fiscal_quarter}",
            "period_start": q.period_start.isoformat(), "period_end": q.period_end.isoformat(),
        }
        for f in _QUARTERLY_FIELDS:
            v = q.values[f]
            out[f], out[f"{f}_reason"], out[f"{f}_method"] = to_jsonable(v.value), v.reason, v.method
            out[f"{f}_sources"] = list(v.sources)
        out["non_operating_gap"] = None if financial else _quarterly.quarter_gap(q.values)
        out["non_operating_ratio"] = None if financial else to_jsonable(_quarterly.quarter_ratio(q.values))
        out["diluted_shares_latest_basis"] = to_jsonable(q.diluted_shares_latest_basis)
        out["diluted_shares_latest_basis_reason"] = q.diluted_shares_latest_basis_reason
        quarters.append(out)
    ttm = None
    if block.ttm is not None:
        ttm = {"period_start": block.ttm.period_start.isoformat(),
               "period_end": block.ttm.period_end.isoformat()}
        for f in _QUARTERLY_FIELDS:
            v = block.ttm.values[f]
            ttm[f], ttm[f"{f}_reason"], ttm[f"{f}_method"] = to_jsonable(v.value), v.reason, v.method
        sbc, sbc_method = _sbc_ttm(block)
        if sbc_method == SBC_MIXED_SUM:                 # S35.4 : meme somme que ttm_check.sbc_ttm
            ttm["sbc"], ttm["sbc_reason"], ttm["sbc_method"] = to_jsonable(sbc), None, SBC_MIXED_SUM
        ttm["non_operating_gap"] = None if financial else _quarterly.quarter_gap(block.ttm.values)
        ttm["non_operating_ratio"] = None if financial else to_jsonable(_quarterly.quarter_ratio(block.ttm.values))
    warnings = [w for w in block.warnings if not (financial and w == _quarterly.NON_OPERATING_GAP)]
    return {"basis": QUARTERLY_BASIS, "quarters": quarters, "ttm": ttm, "reason": block.reason,
            "warnings": warnings}


# ------------------------------------------------------------------ 12 derniers mois contre exercice (REGISTER 0.1.22, S30.5)

def ttm_check_payload(block: _quarterly.QuarterlyBlock | None, ocf: float | None, capex: float | None) -> dict[str, Any]:
    """Bloc ``ttm_check`` de vm_valuation : flux libre des 12 derniers mois (bloc trimestriel) contre ``ocf - capex`` du
    dernier exercice. ``differs`` : voir ``quarterly.ttm_differs`` ; inconnu -> ``None`` avec une raison."""
    ttm = block.ttm if block is not None else None
    fcf = ttm.values.get(_quarterly.FCF_FIELD) if ttm is not None else None
    fcf_ttm = fcf.value if fcf is not None else None
    fcf_year = ocf - capex if ocf is not None and capex is not None else None
    differs = _quarterly.ttm_differs(fcf_ttm, fcf_year)
    reason = None
    if differs is None:
        if ttm is None:
            reason = (block.reason if block is not None else None) or QUARTERLY_NOT_COMPUTED
        elif fcf_ttm is None:
            reason = fcf.reason or _quarterly.MISSING_INPUT
        elif fcf_year is None:
            reason = _quarterly.MISSING_INPUT
    sbc_ttm, sbc_method = _sbc_ttm(block)
    fcf_after = fcf_ttm - sbc_ttm if fcf_ttm is not None and sbc_ttm is not None else None
    return {"fcf_ttm": to_jsonable(fcf_ttm), "fcf_fiscal_year": to_jsonable(fcf_year),
            "period_end": to_jsonable(ttm.period_end) if ttm is not None else None,
            "differs": differs, "reason": reason,
            "sbc_ttm": to_jsonable(sbc_ttm), "sbc_ttm_method": sbc_method,
            "fcf_after_sbc_ttm": to_jsonable(fcf_after)}


SBC_MIXED_SUM = "sum_of_4_quarters_mixed_tags"
OE0_ABOVE_FCF = "oe0_above_fcf_after_sbc"
OE0_FCF_RATIO = 1.5                 # S32.4 : avertissement si oe0 / fcf apres SBC 12 mois > 1,5 (ou fcf apres SBC <= 0)
PRICE_NOT_LATEST = "price_not_latest_session"
DEBT_OLDER_THAN_10Q = "debt_older_than_latest_10q"


def _sbc_ttm(block: _quarterly.QuarterlyBlock | None) -> tuple[float | None, str | None]:
    """S32.4 : SBC des 12 mois : le TTM s'il est connu ; sinon, quand seules les balises different (``mixed_tags``) et que
    les quatre trimestres sont connus, leur somme etiquetee ``sum_of_4_quarters_mixed_tags`` (S27.2 inchangee pour ``ttm.sbc``)."""
    if block is None or block.ttm is None:
        return None, None
    v = block.ttm.values.get("sbc")
    if v is not None and v.value is not None:
        return float(v.value), "ttm"
    if v is not None and v.reason == _quarterly.MIXED_TAGS and len(block.quarters) == 4:
        parts = [q.values["sbc"].value for q in block.quarters]
        if all(x is not None for x in parts):
            return float(sum(parts)), SBC_MIXED_SUM
    return None, None


def oe0_vs_fcf_payload(oe0: float | None, fcf_after_sbc: float | None) -> dict[str, Any]:
    """S32.4 : ``oe0 / fcf apres SBC sur 12 mois`` ; null avec raison si un terme manque ou si le fcf apres SBC est <= 0."""
    if oe0 is None or fcf_after_sbc is None:
        return {"ratio": None, "reason": "missing_input"}
    if fcf_after_sbc <= 0:
        return {"ratio": None, "reason": "non_positive_denominator"}
    return {"ratio": to_jsonable(oe0 / fcf_after_sbc), "reason": None}


def oe0_warnings(oe0: float | None, fcf_after_sbc: float | None) -> list[str]:
    """``[oe0_above_fcf_after_sbc]`` : oe0 > 0 et (fcf apres SBC <= 0 ou rapport > ``OE0_FCF_RATIO``)."""
    if oe0 is None or fcf_after_sbc is None or oe0 <= 0:
        return []
    return [OE0_ABOVE_FCF] if fcf_after_sbc <= 0 or oe0 / fcf_after_sbc > OE0_FCF_RATIO else []


def price_lag_payload(t: date, price_day: date | None, source: str | None) -> tuple[int | None, list[str]]:
    """S32.3 : ecart en jours entre ``t`` et la seance du cours, et ``[price_not_latest_session]`` quand le cours vient
    d'Alpaca et que la seance est anterieure au dernier jour ouvre (lundi a vendredi) avant ``t``. Feries non modelises."""
    if price_day is None:
        return None, []
    lag = (t - price_day).days
    last = t - timedelta(days=1)
    while last.weekday() >= 5:
        last -= timedelta(days=1)
    return lag, ([PRICE_NOT_LATEST] if source == "alpaca" and price_day < last else [])


def _quarter_view(cf: Any, accession: str) -> Any:
    """Vue des seuls faits du depot ``accession`` (un 10-Q), dont la forme est lue comme annuelle : les lecteurs de bilan
    de ``normalizer`` n'acceptent que les formes annuelles. Rien n'est ecrit ; ``cf`` n'est pas modifie."""
    facts = {key: {unit: tuple(dataclasses.replace(f, form="10-K") for f in fl if f.accession == accession)
                   for unit, fl in units.items()} for key, units in cf.facts.items()}
    return dataclasses.replace(cf, facts=facts)


def debt_10q_payload(cf: Any, latest_10q: Any, debt_10k: float | None,
                     assumed_zero_10k: Sequence[str] = ()) -> dict[str, Any] | None:
    """S32.10 : dette relue dans le dernier 10-Q (meme definition que le 10-K, composantes du MEME depot) et son ecart
    avec la dette du 10-K ; ``None`` sans 10-Q ou sans fin de periode. Aucun repli, aucun zero."""
    if latest_10q is None or latest_10q.period_end is None:
        return None
    res = _nz.debt_in_filing(_quarter_view(cf, latest_10q.accession), latest_10q.period_end,
                             latest_10q.accession, latest_10q.filed)
    value = res.value
    change = value - debt_10k if value is not None and debt_10k is not None else None
    # revue 0.1.24 : une location-financement comptee 0 dans le 10-Q seul (pas de note de locations) rend l'ecart non comparable
    not_comparable = "FinanceLeaseLiability" in res.assumed_zero and "FinanceLeaseLiability" not in assumed_zero_10k
    change_reason = "finance_lease_not_in_10q" if change is not None and not_comparable else None
    if change_reason:
        change = None
    pct = change / debt_10k if change is not None and debt_10k else None
    return {"period_end": latest_10q.period_end.isoformat(), "accession": latest_10q.accession,
            "value": to_jsonable(value), "method": res.method, "reason": None if value is not None else res.method,
            # composantes non taguees comptees 0 (ex. location-financement absente d'un 10-Q sans note de locations) :
            # l'ecart avec le 10-K peut en venir
            "assumed_zero": list(res.assumed_zero),
            "change_vs_10k": to_jsonable(change), "change_vs_10k_pct": to_jsonable(pct), "change_reason": change_reason}


CASH_NOT_REREADABLE, NOT_IN_10Q = "cash_method_not_rereadable", "not_in_10q"


def cash_10q(cf: Any, latest_10q: Any, last_row: Any) -> tuple[float | None, str | None, str | None]:
    """S33.3 : ``(tresorerie, methode, raison)`` du dernier 10-Q, sous les balises du 10-K et dans le MEME depot.
    Aucun repli, aucun zero."""
    if last_row.securities_method == "tagged" and last_row.cash_method == "tagged":
        method, fields = "tagged", ("cash", "short_term_securities")
    elif last_row.securities_method == "cash_and_short_term":
        method, fields = "cash_and_short_term", ("cash_and_short_term",)
    else:
        return None, None, CASH_NOT_REREADABLE
    if any(f not in last_row.sources for f in fields):
        return None, None, CASH_NOT_REREADABLE
    view = _quarter_view(cf, latest_10q.accession)
    values = []
    for name in fields:
        fact = _px.fact_in_filing(view, last_row.sources[name].tag, unit="USD", end=latest_10q.period_end,
                                  accession=latest_10q.accession, kind="instant")
        if fact is None:
            return None, None, NOT_IN_10Q
        values.append(fact.value)
    return float(sum(values)), method, None


# S34 : voies du 10-K prouvees ; la meme chaine est appliquee au depot du 10-Q
PROOF_ROUTES = ("none_reported_instance", "balance_structure", "balance_structure_zero")
SECURITIES_UNPROVEN, UNREADABLE = "securities_unproven_in_10q", "unreadable"


async def cash_10q_route(cik: int, cf: Any, latest_10q: Any,
                         last_row: Any) -> tuple[float | None, str | None, str | None]:
    """S34 : ``cash_10q`` pour les voies lues ; sinon preuve d'absence des titres sur l'instance du 10-Q,
    a defaut structure de calcul du 10-Q (la chaine du 10-K)."""
    if not (last_row.cash_method == "tagged" and last_row.securities_method in PROOF_ROUTES and "cash" in last_row.sources):
        return cash_10q(cf, latest_10q, last_row)
    tag, end, accession = last_row.sources["cash"].tag, latest_10q.period_end, latest_10q.accession
    fact = _px.fact_in_filing(_quarter_view(cf, accession), tag, unit="USD", end=end, accession=accession, kind="instant")
    if fact is None:
        return None, None, NOT_IN_10Q
    try:
        facts = await instance.fetch_instance(cik, accession)
        # S34.2 : une instance qui ne porte pas cette tresorerie ne prouve aucune absence
        covers = facts is not None and any(f.name == tag and f.value == fact.value and f.end == end and f.start is None
                                           and f.unit == "USD" and not f.dims for f in facts)
        if not covers:
            return None, None, UNREADABLE
        if _nz.no_securities_reported(facts, end, proven_tags=last_row.revenue_method is not None):
            return fact.value, "none_reported_instance", None
        roles = await calculation.fetch_calculation(cik, accession)
    except EdgarError:                                      # champ annexe : jamais une panne de la valorisation
        return None, None, UNREADABLE
    if roles is None:
        return None, None, UNREADABLE
    out = _bs.current_securities(roles, facts, end, tag, fact.value)
    if out.value is None:
        return None, None, SECURITIES_UNPROVEN
    return fact.value + out.value, out.method, None


def epv_10q_payload(operations: float | None, cash: tuple[float | None, str | None, str | None],
                    debt_10q: Mapping[str, Any] | None, market_cap: float | None, latest_10q: Any,
                    financial_reason: str | None, debt_10k: float | None = 0.0,
                    equity_10k: float | None = None) -> dict[str, Any] | None:
    """S33.4 : EPV des fonds propres au bilan du dernier 10-Q (NOPAT annuel inchange) ; ``None`` sans 10-Q."""
    if latest_10q is None or latest_10q.period_end is None:
        return None
    base = {"period_end": latest_10q.period_end.isoformat(), "accession": latest_10q.accession}
    if financial_reason is not None:
        return {**base, "excess_cash": None, "excess_cash_method": None, "excess_cash_reason": None, "debt": None,
                "equity": None, "margin_of_safety": None, "reason": financial_reason,
                "equity_change_vs_10k": None, "equity_change_vs_10k_pct": None}
    value, method, cash_reason = cash
    debt = None if debt_10q is None else debt_10q.get("value")
    equity, margin, reason = None, None, None
    if operations is None:
        reason = "missing_epv"
    elif value is None:
        reason = "cash_unavailable"
    elif debt is None:
        reason = "debt_10q_unavailable"
    elif debt_10q.get("change_reason") is not None or (                  # S34.5
            debt_10k is None and "FinanceLeaseLiability" in debt_10q.get("assumed_zero", ())):
        reason = "debt_10q_not_comparable"
    else:
        equity = operations + value - debt
        margin, reason = mos(market_cap, equity)
    return {**base, "excess_cash": to_jsonable(value), "excess_cash_method": method, "excess_cash_reason": cash_reason,
            "debt": to_jsonable(debt), "equity": to_jsonable(equity), "margin_of_safety": to_jsonable(margin),
            "reason": reason, **_equity_change(equity, equity_10k)}


def _equity_change(equity: float | None, equity_10k: float | None) -> dict[str, Any]:
    """S35.1 : ecart de l'EPV des fonds propres, 10-Q moins 10-K, et sa part de |10-K| (null si une valeur manque ou base 0)."""
    change = equity - equity_10k if equity is not None and equity_10k is not None else None
    pct = change / abs(equity_10k) if change is not None and equity_10k != 0 else None
    return {"equity_change_vs_10k": to_jsonable(change), "equity_change_vs_10k_pct": to_jsonable(pct)}


EPV_10Q_GAP, EPV_10Q_GAP_THRESHOLD = "epv_10q_gap", 0.10          # S35.2 : convention de lecture, non mesuree


def epv_10q_gap_warnings(block: Mapping[str, Any] | None) -> list[str]:
    """S35.2 : ``[epv_10q_gap]`` quand |equity_change_vs_10k_pct| >= 0,10 ; muet si l'ecart est inconnu."""
    pct = block.get("equity_change_vs_10k_pct") if block else None
    return [EPV_10Q_GAP] if pct is not None and abs(pct) >= EPV_10Q_GAP_THRESHOLD else []


def debt_age_payload(rows: Any, latest_10q: Any) -> tuple[dict[str, Any], list[str]]:
    """S32.5 : ``debt_as_of`` (fin d'exercice de la dette lue) et ``debt_older_than_latest_10q`` ; la dette n'est pas relue du 10-Q."""
    if not rows:
        return {"debt_as_of": None, "debt_older_than_latest_10q": None}, []
    last = max(rows, key=lambda r: r.fiscal_year_end)
    q = to_jsonable(latest_10q) if latest_10q is not None else None
    older = bool(q and q.get("period_end") and q["period_end"] > last.fiscal_year_end.isoformat())
    # revue 0.1.24 : plus d'avertissement (vrai pour presque tout emetteur toute l'annee) ; `debt_latest_10q` donne l'ecart
    return {"debt_as_of": last.fiscal_year_end.isoformat(), "debt_older_than_latest_10q": older}, []


def ttm_warnings(check: Mapping[str, Any]) -> list[str]:
    """``[ttm_differs_from_fiscal_year]`` quand le controle est vrai."""
    return [_quarterly.TTM_DIFFERS] if check.get("differs") is True else []


# ------------------------------------------------------------------ allocation du capital, tendances
# REGISTER "Serveur MCP 0.1.7" : chiffres descriptifs, aucun seuil ni drapeau.

def capital_reasons(r: _f10.FinancialYear) -> dict[str, str | None]:
    """``{dividends_paid_reason, buybacks_reason}`` d'une ligne (None si la valeur est connue)."""
    return {f"{name}_reason": _f10.capital_reason(r, name) for name in _f10.CAPITAL_FIELDS}


def _ratio(x: _bm.Ratio) -> dict[str, Any]:
    return {"value": to_jsonable(x.value), "reason": x.reason}


def capital_allocation_payload(rows: Sequence[_f10.FinancialYear]) -> list[dict[str, Any]]:
    """Bloc ``capital_allocation`` : un element par exercice rendu, dans l'ordre des lignes."""
    return [{"fiscal_year_end": r.fiscal_year_end.isoformat(),
             "payout_ratio": _ratio(_capital.payout_ratio(r)),
             "shareholder_return_to_fcf": _ratio(_capital.shareholder_return_to_fcf(r)),
             "buybacks_to_fcf": _ratio(_capital.buybacks_to_fcf(r))}
            for r in rows]


def _trend(t: _trends.Trend) -> dict[str, Any]:
    return {"n_years": t.n_years, "n_known": t.n_known,
            "first_half_median": to_jsonable(t.first_half_median),
            "last_half_median": to_jsonable(t.last_half_median), "change": to_jsonable(t.change),
            "declines": t.declines, "pairs_compared": t.pairs_compared, "reason": t.reason}


def trends_payload(rows: Sequence[_f10.FinancialYear], buffett: _bm.BuffettReport) -> dict[str, Any]:
    """Bloc ``trends`` sur les exercices rendus (``history`` exclu) ; dates du TCAM a part
    (REGISTER 0.1.7, point 5 : ``revenue_cagr_from`` / ``revenue_cagr_to``)."""
    t = _trends.trends(rows, buffett)
    cagr = t.revenue_cagr
    return {"window_years": len(rows),
            "revenue": _trend(t.revenue), "operating_margin": _trend(t.operating_margin),
            "roic_total": _trend(t.roic_total), "roic_ex_cash": _trend(t.roic_ex_cash),
            "revenue_cagr": {"value": to_jsonable(cagr.value), "reason": cagr.reason},
            "revenue_cagr_from": to_jsonable(cagr.period_from),
            "revenue_cagr_to": to_jsonable(cagr.period_to)}


def capital_return_payload(rows: Sequence[_f10.FinancialYear], market_cap: float | None,
                           market_cap_reason: str | None) -> dict[str, Any] | None:
    """Bloc ``capital_return`` de vm_valuation sur le dernier exercice ; None sans exercice."""
    if not rows:
        return None
    last = max(rows, key=lambda r: r.fiscal_year_end)
    c = _capital.capital_return(last, market_cap, market_cap_reason)
    out = {"fiscal_year_end": c.fiscal_year_end.isoformat(), "basis": c.basis,
           "dividend_yield": _ratio(c.dividend_yield), "buyback_yield": _ratio(c.buyback_yield),
           "shareholder_yield": _ratio(c.shareholder_yield)}
    # S32.6 : la raison dit QUEL champ manque (jamais un zero invente)
    named = {"dividend_yield": "dividends_not_reported" if _f10.capital_reason(last, "dividends_paid") == "not_reported" else None,
             "buyback_yield": "buybacks_not_reported" if _f10.capital_reason(last, "buybacks") == "not_reported" else None}
    named["shareholder_yield"] = named["dividend_yield"] or named["buyback_yield"]
    for k, v in named.items():
        if v and out[k]["value"] is None and out[k]["reason"] == _quarterly.MISSING_INPUT:
            out[k] = {**out[k], "reason": v}
    return out


# ------------------------------------------------------------------ scores Piotroski, Altman et Beneish
# REGISTER "Serveur MCP 0.1.8" (et 0.1.9 pour Beneish) : chiffres descriptifs ; les reperes publies
# sont des nombres nommes ``*reference*``, aucun classement. Emetteur financier (point 8) : non calcules.
FINANCIAL_ISSUER = "financial_issuer"


def _criterion(c: _scores.Criterion) -> dict[str, Any]:
    return {"point": c.point, "reason": c.reason,
            "value": to_jsonable(c.value), "prior_value": to_jsonable(c.prior_value)}


def _year_scores(y: _scores.YearScores) -> dict[str, Any]:
    p, z = y.piotroski, y.altman_z2
    return {"fiscal_year_end": y.fiscal_year_end.isoformat(),
            "piotroski": {"score": p.score, "reason": p.reason,
                          "components_known": p.components_known,
                          "criteria": {k: _criterion(p.criteria[k]) for k in _scores.CRITERIA}},
            "altman_z2": {"score": to_jsonable(z.score), "reason": z.reason,
                          "x1": to_jsonable(z.x1), "x2": to_jsonable(z.x2),
                          "x3": to_jsonable(z.x3), "x4": to_jsonable(z.x4)},
            "beneish": _beneish(y.beneish)}


def _index(name: str, ix: _scores.Index) -> dict[str, Any]:
    out = {"value": to_jsonable(ix.value), "reason": ix.reason}
    if name != "tata":   # tata n'utilise que t : ni current ni prior (REGISTER 0.1.9 point 3)
        out.update(current=to_jsonable(ix.current), prior=to_jsonable(ix.prior))
    return out


def _beneish(b: _scores.Beneish) -> dict[str, Any]:
    return {"score": to_jsonable(b.score), "reason": b.reason, "components_known": b.components_known,
            "indices": {k: _index(k, b.indices[k]) for k in _scores.BENEISH_INDICES}}


def scores_payload(rows: Sequence[_f10.FinancialYear], history: Sequence[_f10.FinancialYear],
                   financial: bool) -> dict[str, Any]:
    """Bloc ``scores`` complet de vm_financials (``scores_summary`` en tire le resume) : un element
    par exercice rendu ; ``history`` sert de t-1 / t-2 au premier exercice. Emetteur financier
    (SIC 6000-6799) -> ``years`` vide, raison ``financial_issuer``."""
    years = [] if financial else [_year_scores(y) for y in _scores.yearly_scores(rows, history)]
    return {"piotroski_reference_low_max": _scores.PIOTROSKI_REFERENCE_LOW_MAX,
            "piotroski_reference_high_min": _scores.PIOTROSKI_REFERENCE_HIGH_MIN,
            "altman_z2_reference_lower": _scores.Z2_REFERENCE[0],
            "altman_z2_reference_upper": _scores.Z2_REFERENCE[1],
            "beneish_reference": _scores.BENEISH_REFERENCE,
            "reason": FINANCIAL_ISSUER if financial else None,
            "detail": "full",
            "years": years}


def scores_summary(scores: dict[str, Any]) -> dict[str, Any]:
    """Bloc ``scores`` sans les criteres, ratios et indices : scores, raisons, composantes connues."""
    years = [{"fiscal_year_end": y["fiscal_year_end"],
              **{name: {k: y[name][k] for k in kept} for name, kept in SCORE_SUMMARY.items()}}
             for y in scores["years"]]
    return {**scores, "detail": "summary", "years": years}


def altman_z_payload(rows: Sequence[_f10.FinancialYear], market_cap: float | None,
                     market_cap_reason: str | None, financial: bool) -> dict[str, Any] | None:
    """Bloc ``altman_z`` de vm_valuation sur le bilan du dernier exercice ; None sans exercice.
    Emetteur financier -> score et ratios null, raison ``financial_issuer``."""
    if not rows:
        return None
    last = max(rows, key=lambda r: r.fiscal_year_end)
    refs = {"reference_lower": _scores.Z_REFERENCE[0], "reference_upper": _scores.Z_REFERENCE[1]}
    if financial:
        return {"fiscal_year_end": last.fiscal_year_end.isoformat(), "basis": _capital.BASIS,
                "score": None, "reason": FINANCIAL_ISSUER,
                **{f"x{i}": None for i in range(1, 6)}, **refs}
    z = _scores.altman_z(last, market_cap, market_cap_reason)
    return {"fiscal_year_end": z.fiscal_year_end.isoformat(), "basis": z.basis,
            "score": to_jsonable(z.score), "reason": z.reason,
            "x1": to_jsonable(z.x1), "x2": to_jsonable(z.x2), "x3": to_jsonable(z.x3),
            "x4": to_jsonable(z.x4), "x5": to_jsonable(z.x5), **refs}


ROW_REASON_FIELDS = ("net_income", "ocf", "sbc", "equity", "interest_expense")


def row_reasons(r: _f10.FinancialYear) -> dict[str, str | None]:
    """Raisons des champs de base inconnus d'une ligne annuelle (REGISTER 0.1.19, S24 : jamais un ``null`` muet)."""
    return {"ebit_reason": _f10.ebit_reason(r), "nopat_reason": _f10.nopat_reason(r),
            **{f"{k}_reason": _f10.field_reason(r, k) for k in ROW_REASON_FIELDS}}


def _concise_report(report: pipeline.CompanyReport, gaps: Sequence[tuple[date, date]],
                    financial: bool = False) -> dict[str, Any]:
    rows = [{"fiscal_year_end": r.fiscal_year_end.isoformat(),
             "original_filing_date": r.original_filing_date.isoformat(),
             **{k: to_jsonable(r.values.get(k)) for k in CONCISE_FIELDS},
             **capital_reasons(r), **row_reasons(r),
             **{f"{k}_reason": _f10.field_reason(r, k) for k in CONCISE_SCORE_FIELDS},
             # composantes de la dette (element XBRL -> valeur) et methode ; null si dette inconnue
             "debt_components": _debt_components(r.debt), "debt_method": r.debt.method if r.debt else None,
             "debt_note": r.debt.note if r.debt else None,
             "debt_leases_inside": to_jsonable(r.debt.leases_inside) if r.debt else None,
             # methode du CA et raison d'un excess_cash inconnu (REGISTER 0.1.13, B7) ; cash_method : detaille seulement
             "revenue_method": r.revenue_method, "excess_cash_reason": r.excess_cash_reason,
             "revenue_doubtful": r.revenue_doubtful,
             # voie des titres courants (REGISTER 0.1.15, S7) ; lignes lues : detaille seulement
             "securities_method": r.securities_method, "securities_note": r.securities_note,
             # voie du nombre d'actions et raison de son absence (REGISTER 0.1.17, S20)
             "shares_method": r.shares.method if r.shares is not None else None,
             "diluted_shares_latest_basis_reason": _f10.shares_reason(r),
             # voie du capex, raisons d'un capex ou d'une dette inconnus (REGISTER 0.1.18, S22.5)
             "capex_method": r.capex_method, "capex_note": r.capex_note, "capex_reason": _f10.capex_reason(r),
             "debt_reason": _f10.debt_reason(r)}
            for r in report.rows]
    return {
        "ticker": report.ticker, "name": report.name, "cik": int(report.cik_padded),
        "buffett": to_jsonable(report.buffett), "flags": to_jsonable(report.flags),
        "rows": rows, "source": COMPANYFACTS_URL.format(cik_padded=report.cik_padded),
        "history_note": report.history_note,
        "history_gaps": [{"after": a.isoformat(), "before": b.isoformat()}
                         for a, b in gaps],
        "latest_10q": to_jsonable(report.latest_10q), "latest_10q_reason": report.latest_10q_reason,
        "quarterly": quarterly_payload(report.quarterly,
                                       pipeline.fiscal_years((*report.history, *report.rows)), financial),
        "capital_allocation": capital_allocation_payload(report.rows),
        "trends": trends_payload(report.rows, report.buffett),
    }


# ------------------------------------------------------------------ outils

def register_numbers(server: MCPServer) -> None:
    """Outils chiffres : vm_company, vm_financials, vm_valuation."""

    @server.tool(**read_only("Company identity"))
    @tool_errors
    @compact_json
    async def vm_company(ticker: Ticker) -> dict[str, Any]:
        """Identity of a US-listed issuer from SEC: CIK, name, SIC industry code, exchanges,
        fiscal year end (MMDD) and its most recent 10-K (None with a reason if there is none,
        e.g. a foreign issuer filing 20-F)."""
        return fit(await service.company_profile(ticker))

    @server.tool(**read_only("10-year financials, metrics and scores"))
    @tool_errors
    @compact_json
    async def vm_financials(
            ticker: Ticker,
            years: Annotated[int, Field(description="Number of fiscal years, 3 to 15.")] = 10,
            as_of: AsOf = None,
            response_format: ResponseFormat = "concise",
            sections: Annotated[list[str] | None, Field(
                description="Blocks to return, among rows, buffett, flags, quarterly, capital_allocation, trends, "
                            "scores, financial. Default: all, with scores summarized.")] = None,
    ) -> dict[str, Any]:
        """SEC XBRL financials with Buffett metrics and red flags: 10 fiscal years by default.
        One more year is read for the opening balance of the first ROIC,
        and up to 10 earlier fiscal years (SEC company facts only) for the CapEx median and
        capex_surge. years: 3..15; years beyond 10
        are not verified against printed 10-Ks. as_of: YYYY-MM-DD, nothing filed after it is read (point in time).
        concise: key fields per year; detailed: every field with its source filing.
        sections: which blocks to return, any of rows, buffett, flags, quarterly,
        capital_allocation, trends, scores; the blocks left out are named in sections_omitted
        Omitted: all blocks, with a summary of the scores (scores.detail is
        "summary": each score, its reason and components_known; reason incomplete_components means the
        cause of each gap, mixed_methods included, is in the full scores). For the criteria, ratios and
        indices described below, ask sections=["scores"] or detailed (scores.detail is "full",
        unless the answer is truncated).
        Missing data is null with a reason, never 0. debt_method, the debt definition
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
        (maybe double) or finance_lease_location_unclear. debt_leases_inside: finance leases already
        in the debt lines. "borrowings_only_by_dimension": borrowings tagged
        only by a dimension (segment, entity), so debt is null, never 0.
        Each year also carries revenue_method: "chain" (the usual revenue tags), "proven_total" (an
        income-statement total replaces the usual figure: the filing's operating income, costs and
        revenue add up for it within 0.5 %, or the gap is the gain or loss on asset
        disposals; also given to a year the usual tags lack, filled from the regulated-revenue total
        on the same proof) or "goods_net_proven" (a year the usual tags lack, taken from the
        goods-net-sales tag after gross profit plus cost of sales matched it). Detailed rows give
        sources.revenue.tag and sources.cash.tag. Revenue's definition can change
        between years: read revenue_method. revenue_doubtful is
        true when the revenue kept comes from a revenue-from-contracts tag the check above does not
        prove, while the same filing publishes another total (more than 0.5 % apart, or
        conflicting). A figure whose own years include both a proven_total and a doubtful year is
        not computed (mixed_revenue_definitions): the revenue and operating_margin trends and
        revenue_cagr are null, capex_surge and rd_intensive unknown; gross_margin_up,
        asset_turnover_up, dsri, gmi, sgi and sgai are null with mixed_methods;
        owner_earnings_maint_est is null without a reason field (an input is missing, or the years
        of its CapEx/revenue median are mixed). Limit: a sole published
        contract revenue is not flagged, even if partial; doubtful years beside older totals with no proven_total year are still compared. excess_cash_reason explains an unknown
        excess_cash: "unclassified_securities" (cash is known, but a securities item of the
        filing is not classified and the balance sheet structure does not settle it) or
        "not_reported" (the filing does not report it, or its XBRL instance could not be read).
        securities_method (where current securities come from): "tagged", "cash_and_short_term"
        (published subtotal), "none_reported_instance" (zero: no tag known as a security; an unusual
        deposit tag can be missed), "balance_structure" (a line of the filing's own current assets
        sum), "balance_structure_zero" (that sum matches its total and every nonzero line is
        recognized as something else) or null (unknown). securities_note "possibly_in_other_lines"
        marks such a zero when a line like "prepaid and other current assets" is not empty and
        placements reach 3 % of current assets: doubtful. Limit:
        securities inside "other current assets" are not seen. Detailed rows add securities_lines
        and cash_method: "tagged" or "total_minus_restricted" (total cash less restricted parts,
        when cash itself is not tagged).
        shares_method: "tagged" (as filed); "tagged_rescaled_1e3" / "_1e6" ("_1e-3", "_1e-6" the
        other way) when the filing tags thousands or millions as units (McDonald's: 716.4) and both
        its own net income / diluted EPS and its cover page give that factor; "implied_ni_over_eps";
        "_later_filing" when read in a later 10-K; "shares_scale_suspect" (null: contradicted, no
        factor proven). diluted_shares_latest_basis_reason says why it is null. Limit: a wrong count
        with neither proof is not seen. Quarters use "reported_3m_rescaled_1e6", same
        proofs.
        capex_method: how capex was read (tagged, or summed from the cash-flow statement with acquisitions on their own line
        left out); capex_note: includes_investments, unconfirmed_line (doubtful printed label, value kept) or intangibles_only (software or intangibles on the only investing line, value kept); capex_reason and
        debt_reason
        say why capex or debt is null (values: README); ebit_reason, nopat_reason, net_income_reason, ocf_reason, sbc_reason and
        equity_reason do the same for those fields (no_interest_expense: pre-tax result known, no interest expense to rebuild EBIT); interest_expense (0.1.24) is a concise field with its own reason; detailed rows add capex_lines.
        warnings: "sector_unknown" (first) when the SIC code cannot be read, no figure changes;
        a family warning (financial_bank, financial_insurer, financial_reit, financial_bdc, financial_other) replaces "financial_sector_out_of_model" for SIC
        6000-6799 or a BDC; the block financial gives that family's figures ({value, reason}; null "family_not_validated" until validated; README); "fiscal_year_gap" (listed after it) when two consecutive fiscal years
        returned end more than 400 days apart; "mixed_revenue_definitions" (last) when the years
        read, returned or earlier, include both a proven_total and a doubtful year; else []. history_gaps lists such pairs as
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
        issuers file no 10-Q) or "none_filed_after_last_annual". 10-Q/A are ignored.
        quarterly: a block SEPARATE from the audited years (nothing here feeds the metrics or flags; vm_valuation reads its ttm in ttm_check and epv_detail):
        the last 4 fiscal quarters known at as_of and their trailing-twelve-month sum
        (ttm) for revenue, operating_income, net_income, ocf, capex, sbc, fcf and diluted_shares. fcf = ocf - capex of the same quarter (SBC not deducted; method ocf_minus_capex; missing_input if one is null; capex_not_confirmed when the latest year's capex is not method tagged without a note, because quarterly capex is not checked against its printed label). 10-Q figures
        are unaudited. Each value states its method and source filings: reported_3m (published
        three-month figure), ytd_difference (two year-to-date figures with the same XBRL tag) or
        fy_minus_9m (Q4). When the first-filed terms carry different tags, both come from one tag
        and one may be a later, possibly restated, filing: compare the sources. If the latest year's
        revenue is proven_total, quarterly revenue and its ttm come from that tag only (null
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
        10-Q) or no_quarterly_data.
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
        concise rows omit them."""
        n, t, fmt = _years(years), _as_of(as_of), _response_format(response_format)
        chosen = _sections(sections)
        try:
            report = await pipeline.company_report(ticker, years=n, as_of=t)
        except _px.XbrlError as exc:
            only = await _financial_only(ticker, n, t) if exc.code == _px.NO_ANNUAL_FINANCIALS else None
            if only is None:
                raise
            return fit(only, hint=HINT_FINANCIALS)
        block = await _family_block(report, t)
        sector = await _warnings(report.ticker)                 # avertissements de secteur : seuls a piloter la logique financiere
        financial = FINANCIAL_WARNING in sector or report.family is not None
        sector = _ffam.family_sector_warnings(sector, report.family)       # S31.2 : l'avertissement de la famille
        gaps = pipeline.history_gaps(report.rows)
        warnings = [*sector, *(["fiscal_year_gap"] if gaps else []),
                    *mixed_revenue_warnings(report)]
        scores = scores_payload(report.rows, report.history, financial)
        concise = {**_concise_report(report, gaps, financial),
                   "scores": scores_summary(scores) if chosen is None else scores,
                   "warnings": warnings, "years_requested": n,
                   "years_returned": len(report.rows)}
        if block is not None:
            concise["financial"] = financial_payload(block, _ffam.FAMILY_VALIDATED, detailed=False)
        if len(report.rows) < n:
            concise["years_note"] = years_note(len(report.rows), t)
        coverage = {k: concise[k] for k in ("years_requested", "years_returned", "years_note") if k in concise}
        if fmt == "concise":
            return fit(select_blocks(concise, chosen), hint=HINT_FINANCIALS)
        detailed = {**to_jsonable(report), "source": concise["source"], "warnings": warnings,
                    "history_gaps": concise["history_gaps"], **coverage}
        detailed.pop("history", None)               # exercices de mediane seulement : hors fenetre affichee
        detailed["quarterly"] = concise["quarterly"]  # meme bloc que la forme concise
        for row, r in zip(detailed["rows"], report.rows):
            # Champs de service des replis Beneish (REGISTER 0.1.9) : jamais rendus
            for name in _f10.SERVICE_FIELDS:
                row["values"].pop(name, None)
                row["sources"].pop(name, None)
            row["conflicts"] = [c for c in row["conflicts"] if c not in _f10.SERVICE_FIELDS]
            row.pop("structure_unknown", None)             # cause interne (mesure S8)
            row["securities_lines"] = [{"tag": tag, "value": to_jsonable(v)} for tag, v in r.securities_lines]
            row["capex_lines"] = [{"tag": tag, "value": to_jsonable(v)} for tag, v in r.capex_lines]
            row.pop("capex_unknown", None)                 # causes internes, rendues par les deux raisons
            row.pop("borrowings_unclassified", None)
            row["capex_reason"], row["debt_reason"] = _f10.capex_reason(r), _f10.debt_reason(r)
            row["debt_note"] = r.debt.note if r.debt else None
            row["debt_leases_inside"] = to_jsonable(r.debt.leases_inside) if r.debt else None
            row.update(capital_reasons(r))
            row.update(row_reasons(r))
            row["diluted_shares_latest_basis_reason"] = _f10.shares_reason(r)
            for name in ("revenue", "cash"):               # balise lue : ces deux sources seulement (B7)
                if name in r.sources:
                    row["sources"][name]["tag"] = r.sources[name].tag
            row.update({f"{k}_reason": _f10.field_reason(r, k) for k in CONCISE_SCORE_FIELDS})
            # entrees Beneish (REGISTER 0.1.9 point 5) : forme detaillee seulement
            row.update({f"{k}_reason": _f10.field_reason(r, k) for k in _f10.BENEISH_FIELDS})
        detailed["capital_allocation"] = concise["capital_allocation"]
        detailed["trends"] = concise["trends"]
        detailed["scores"] = scores
        if block is not None:
            detailed["financial"] = financial_payload(block, _ffam.FAMILY_VALIDATED, detailed=True)
        return fit(select_blocks(detailed, chosen), concise=lambda: select_blocks(concise, chosen),
                   hint=HINT_FINANCIALS)

    def _rf_rule() -> str:
        pct = f"{_valuation.RF_FLOOR * 100:g}%"
        return f"max(DGS10, {pct})"

    def _rf_floor_applied(dgs10: Any) -> bool | None:
        """True if the floor binds (DGS10 strictly below it); a tie leaves it not applied."""
        if not dgs10:
            return None
        return dgs10[0] / 100 < _valuation.RF_FLOOR

    @server.tool(**read_only("Valuation figures"))
    @tool_errors
    @compact_json
    async def vm_valuation(
            ticker: Ticker,
            as_of: AsOf = None,
            market_cap: Annotated[float | None, Field(
                description="Market cap in USD, used as is. Not with price.")] = None,
            price: Annotated[float | None, Field(
                description="Share price in USD actually traded at as_of, not adjusted for later splits. "
                            "Not with market_cap.")] = None,
    ) -> dict[str, Any]:
        """Point-in-time valuation figures at as_of (YYYY-MM-DD, default today): market cap,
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
        (closed sessions only); an ADS price when one ADS is several ordinary shares or the
        reverse (also in Alpaca mode); share distributions Alpaca does not class as a split.
        Pass market_cap in these cases.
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
        A null oe0 for an issuer in SIC 6000-6799 carries the reason financial_sector_out_of_model.
        assumptions (hurdle, terminal growth, horizon, EPV premium and discount rate, rf floor) and inputs
        (fiscal year, filing and accession behind excess_cash and debt) are shown as used. ttm_check compares
        fcf_ttm (the four last quarters of vm_financials) with fcf_fiscal_year (ocf - capex of the last fiscal
        year): differs when signs are opposite or the gap is 25% or more of the larger of the two |fcf| (0.1.24; it was
        25% of |ocf|); null with a reason if unknown. ttm_check also gives sbc_ttm (sbc_ttm_method "ttm", or
        "sum_of_4_quarters_mixed_tags" when the four quarters are known but tagged differently) and
        fcf_after_sbc_ttm = fcf_ttm - sbc_ttm. oe0_vs_fcf_after_sbc = oe0 / fcf_after_sbc_ttm (null with a
        reason if a term is missing or the denominator is not positive). price_lag_days = t - price_day:
        Alpaca serves closed sessions only. inputs.debt_as_of is the fiscal year end of the debt read and
        inputs.debt_older_than_latest_10q tells whether a newer 10-Q exists (the debt is NOT re-read from it:
        bonds issued since are missing). debt_latest_10q rereads the debt in that 10-Q with the same definition (value,
        method, reason, assumed_zero = components counted 0 because untagged in that 10-Q (a 10-Q often has no lease note), change_vs_10k, change_vs_10k_pct; both changes are null with change_reason finance_lease_not_in_10q when a finance lease is counted 0 in the 10-Q only); null without a 10-Q. It does not feed epv, margin_of_safety or graham, which stay on the last 10-K.
        epv_latest_10q_balance: epv.operations (still the annual NOPAT) with the cash and debt of the last
        10-Q instead: excess_cash (read in the same 10-Q under the same tags as in the 10-K, never a
        fallback; when the 10-K securities were proven zero or read from the balance-sheet structure,
        the same proof is run on the 10-Q filing, excess_cash_method says which; excess_cash_reason:
        cash_method_not_rereadable, not_in_10q, securities_unproven_in_10q or unreadable),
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
        warnings, in this order: "sector_unknown" when the SIC code cannot be read; "financial_sector_out_of_model" or a family warning
        (financial_bank ... financial_other, with a financial block of price ratios: price_to_tbv, price_to_ffo, price_to_nav) for SIC 6000-6799 (epv is then
        null with that reason, since operating income of banks and insurers includes interest,
        so margin_of_safety is null too); "share_count_unchecked" then "split_unchecked" (both
        above); "cover_shares_gap" (the cover page of the latest 10-K or 10-Q, filed after the last 10-K and within 120 days, counts 10% or more shares than the last 10-K's diluted count (split-adjusted in Alpaca mode): the market cap is kept but may be too low, check it; with price it applies below the 1.2 refusal, with Alpaca prices there is no upper limit; a smaller cover count is not flagged; cover_shares and cover_shares_filed show it); "capex_surge" when the latest fiscal year's CapEx/revenue is well above its median
        (owner earnings then count much less CapEx as maintenance than was spent); "ttm_differs_from_fiscal_year"
        when ttm_check.differs is true; the listing
        warning above; then, new in 0.1.24, "oe0_above_fcf_after_sbc" (oe0 > 0 and fcf after SBC <= 0 or oe0 more than
        1.5 times it), "price_not_latest_session" (Alpaca price older than the last weekday before t; holidays not
        modelled); "mixed_revenue_definitions" when the fiscal years read, including the earlier
        ones behind the CapEx median, include both a corrected and a doubtful revenue (epv or oe0
        can still be computed if its own years do not mix); last, new in 0.1.26, "epv_10q_gap" when
        |epv_latest_10q_balance.equity_change_vs_10k_pct| >= 0.10 (a reading mark, not a tested cut-off;
        silent when either EPV equity is null, which is common: see the block's reason). history_note: same as vm_financials (null, or why fewer earlier years fed the CapEx median behind owner earnings).
        epv.missing_inputs: [] normally; with reason missing_balance_sheet it lists which of
        "excess_cash" and "debt" could not be read.
        graham: Graham's balance-sheet and price ratios for the latest fiscal year (fiscal_year_end),
        each with a *_reason when null: net_cash (excess cash - debt), net_cash_to_cap, net_cash_excl_finance_leases (the same minus the finance-lease liabilities inside the debt; null finance_leases_not_separated when the debt tag already includes them),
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
        issuers file no 10-Q) or "none_filed_after_last_annual". 10-Q/A amendments are ignored.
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
        No recommendation."""
        t = _as_of(as_of)
        try:
            pipeline.check_user_value(market_cap, price)
        except ValueError as exc:
            raise _invalid(str(exc)) from None
        r = await pipeline.valuation_report(ticker, as_of=t, missing_prices_ok=True,
                                            market_cap=market_cap, price=price)
        sector, exchanges = await _profile_warnings(r.company.ticker)
        block = await _family_block(r.company, t)
        financial = FINANCIAL_WARNING in sector or r.company.family is not None
        sector = _ffam.family_sector_warnings(sector, r.company.family)    # S31.2 : l'avertissement de la famille
        price_implied = implied_price(r.market_cap, r.shares)
        last_row = r.company.rows[-1]
        ttm_check = ttm_check_payload(r.company.quarterly, last_row["ocf"], last_row["capex"])
        oe0_val = r.oe0.value if getattr(r.oe0, "value", None) is not None else None
        fcf_after = ttm_check.get("fcf_after_sbc_ttm")
        price_lag, lag_warnings = price_lag_payload(r.t, r.price_day, r.market_cap_source)
        debt_age, debt_warnings = debt_age_payload(r.company.rows, r.company.latest_10q)
        debt_10q = None
        cash = (None, None, "unreadable")
        if r.company.latest_10q is not None and r.company.latest_10q.period_end is not None:
            facts = None
            try:
                facts = await pipeline.company_facts(r.company.cik_padded)
                debt_10q = debt_10q_payload(facts, r.company.latest_10q,
                                            last_row["debt"], getattr(last_row.debt, "assumed_zero", ()))
            except (_px.XbrlError, EdgarError):         # champ annexe : jamais une panne de toute la valorisation
                debt_10q = {"period_end": r.company.latest_10q.period_end.isoformat(),
                            "accession": r.company.latest_10q.accession, "value": None, "method": None,
                            "reason": "unreadable", "assumed_zero": [], "change_vs_10k": None, "change_vs_10k_pct": None,
                            "change_reason": None}
            if facts is not None:                       # lecture a part : son echec ne touche pas debt_latest_10q
                try:
                    cash = await cash_10q_route(int(r.company.cik_padded), facts, r.company.latest_10q, last_row)
                except _px.XbrlError:
                    cash = (None, None, "unreadable")
        warnings = [*sector, *r.warnings, *capex_warnings(r.company.flags), *ttm_warnings(ttm_check),
                    *listing_warnings(price_implied, exchanges, r.market_cap_source),
                    *mixed_revenue_warnings(r.company), *oe0_warnings(oe0_val, fcf_after),
                    *lag_warnings, *debt_warnings]
        epv = financial_epv() if financial else to_jsonable(r.epv)
        margin, margin_reason = mos(r.market_cap, epv.get("equity") if isinstance(epv, dict) else None)
        epv_10q = epv_10q_payload(getattr(r.epv, "operations", None) if not financial else None, cash, debt_10q,
                                  r.market_cap, r.company.latest_10q, FINANCIAL_WARNING if financial else None,
                                  debt_10k=last_row["debt"],
                                  equity_10k=epv.get("equity") if isinstance(epv, dict) else None)
        warnings += epv_10q_gap_warnings(epv_10q)
        oe0 = to_jsonable(r.oe0)
        if financial and oe0.get("value") is None:
            oe0 = {**oe0, "reason": FINANCIAL_WARNING}     # 0.1.12 : meme raison que l'EPV
        out = {
            "ticker": r.company.ticker, "name": r.company.name, "cik": int(r.company.cik_padded),
            "t": to_jsonable(r.t), "price_day": to_jsonable(r.price_day), "price_lag_days": price_lag,
            "raw_close": to_jsonable(r.raw_close), "shares": to_jsonable(r.shares),
            "shares_filed": to_jsonable(r.shares_filed), "shares_basis": r.shares_basis,
            "cover_shares": to_jsonable(r.cover_shares),
            "cover_shares_filed": to_jsonable(r.cover_shares_filed),
            "cover_shares_basis": r.cover_shares_basis,
            "split_factor": to_jsonable(r.split_factor),
            "implied_price": to_jsonable(price_implied),
            "market_cap": to_jsonable(r.market_cap), "market_cap_reason": r.market_cap_reason,
            "market_cap_hint": MARKET_CAP_HINTS.get(r.market_cap_reason or ""),
            "market_cap_source": r.market_cap_source,
            "rf": to_jsonable(r.rf), "rf_rule": _rf_rule(),
            "rf_floor_applied": _rf_floor_applied(r.dgs10),
            "dgs10": ({"value": to_jsonable(r.dgs10[0]), "date": to_jsonable(r.dgs10[1])}
                      if r.dgs10 else None),
            "epv": epv, "epv_detail": {**epv_detail_payload(r.company.rows, r.rf, FINANCIAL_WARNING if financial else None),
                                       **margin_ttm_payload(r.company.quarterly, FINANCIAL_WARNING if financial else None)},
            "oe0": oe0,
            "oe0_detail": oe0_detail_payload(_valuation.owner_earnings_detail(r.company.rows, r.company.history),
                                             FINANCIAL_WARNING if financial and r.oe0.value is None else None),
            "assumptions": valuation_assumptions(r.rf),
            "inputs": ({**valuation_inputs(r.company.rows), **debt_age} if r.company.rows else None),
            "debt_latest_10q": debt_10q, "epv_latest_10q_balance": epv_10q, "ttm_check": ttm_check, "oe0_vs_fcf_after_sbc": oe0_vs_fcf_payload(oe0_val, fcf_after),
            "history_note": r.company.history_note,
            "latest_10q": to_jsonable(r.company.latest_10q),
            "latest_10q_reason": r.company.latest_10q_reason,
            "graham": graham_block(r.company.rows, r.market_cap, price_implied, r.company.flags),
            "capital_return": capital_return_payload(r.company.rows, r.market_cap,
                                                     r.market_cap_reason),
            "altman_z": altman_z_payload(r.company.rows, r.market_cap, r.market_cap_reason,
                                         financial),
            "oe_yield": to_jsonable(r.oe_yield), "implied_growth": to_jsonable(r.implied_growth),
            "margin_of_safety": to_jsonable(margin), "margin_of_safety_reason": margin_reason,
            "warnings": warnings, "disclaimer": DISCLAIMER,
        }
        if block is not None:
            out["financial"] = price_ratios_payload(block, r.market_cap, price_implied, _ffam.FAMILY_VALIDATED)
        return fit(out)
