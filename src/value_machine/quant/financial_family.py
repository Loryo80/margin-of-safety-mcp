"""Financieres par famille (REGISTER 0.1.23, S31) : detection de la famille et avertissement propre a la famille.

Fonctions pures sur companyfacts ; aucun appel reseau. Les chiffres de chaque famille sont ajoutes plus bas (S31.5 a S31.8).
"""
from __future__ import annotations

import dataclasses
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from value_machine.quant import parser_xbrl as px

FINANCIAL_SIC = range(6000, 6800)
REIT_SIC = 6798
CONSUMER_CREDIT_SIC = 6141              # S45.5 : credit aux particuliers ; l'assurance liee aux prets n'en fait pas un assureur
OTHER = "financial_other"
FAMILIES = ("bdc", "reit", "bank", "insurer", OTHER)

NAV_TAG = "NetAssetValuePerShare"
BANK_TAGS = ("Deposits", "InterestIncomeExpenseNet")
INSURER_TAGS = ("PremiumsEarnedNet",)


def last_annual(cf: px.CompanyFacts, as_of: date | None) -> tuple[str, date] | None:
    """(accession, fin d'exercice) du dernier 10-K connu a ``as_of`` qui porte ``Assets`` (instant) ; None si aucun."""
    best: tuple[tuple[date, str, date], px.Fact] | None = None
    for f in cf.facts.get(("us-gaap", "Assets"), {}).get("USD", ()):
        if f.form not in ("10-K", "10-K/A") or f.start is not None or (as_of is not None and f.filed > as_of):
            continue
        key = (f.filed, f.accession, f.end)
        if best is None or key > best[0]:
            best = (key, f)
    return None if best is None else (best[1].accession, best[1].end)


def prior_year_end(cf: px.CompanyFacts, accession: str, end: date) -> date | None:
    """Fin de l'exercice d'ouverture : la date de bilan la plus proche avant ``end`` dans le MEME depot, a un an (350 a 380 jours),
    sinon None (le comparatif du 10-K ; jamais un exercice plus ancien)."""
    ends = {f.end for f in cf.facts.get(("us-gaap", "Assets"), {}).get("USD", ())
            if f.accession == accession and f.start is None and f.end < end}
    if not ends:
        return None
    prior = max(ends)
    return prior if px.ANNUAL_MIN_DAYS <= (end - prior).days <= px.ANNUAL_MAX_DAYS else None


def has_tag(cf: px.CompanyFacts, tag: str, accession: str, end: date) -> bool:
    """``tag`` (us-gaap) porte au moins un fait de ce depot a cette fin d'exercice."""
    return any(f.accession == accession and f.end == end
               for units in cf.facts.get(("us-gaap", tag), {}).values() for f in units)


def _sic(sic: Any) -> int | None:
    try:
        return int(str(sic).strip())
    except (TypeError, ValueError):
        return None


def detect_family(cf: px.CompanyFacts, sic: Any, *, as_of: date | None) -> str | None:
    """Family of the issuer (S31.1), in this order: bdc, reit, bank, insurer, financial_other; None for a non-financial.

    Tags are read only in the last 10-K known at ``as_of``. Without a readable 10-K, a financial SIC gives ``financial_other``
    (the SIC is the only information left) and an unknown SIC gives nothing. SIC 6141: never ``insurer`` (S45.5); bdc and
    bank still come first. S53.5 P5: outside the financial SIC range, ``bank`` when the last 10-K holds every tag of
    ``BANK_TAGS``."""
    found = last_annual(cf, as_of)
    code = _sic(sic)
    if found is not None and has_tag(cf, NAV_TAG, *found):
        return "bdc"
    if code not in FINANCIAL_SIC:
        # S53.5 P5: a bank filed under a non-financial SIC code (CASS): every bank tag in the last 10-K
        if found is not None and all(has_tag(cf, t, *found) for t in BANK_TAGS):
            return "bank"
        return None
    if code == REIT_SIC:
        return "reit"
    if found is not None:
        if any(has_tag(cf, t, *found) for t in BANK_TAGS):
            return "bank"
        if code != CONSUMER_CREDIT_SIC and any(has_tag(cf, t, *found) for t in INSURER_TAGS):
            return "insurer"
    return OTHER


def family_warning(family: str | None) -> list[str]:
    """``["financial_<famille>"]`` (``financial_other`` pour ``OTHER``) ; ``[]`` sans famille."""
    if family is None:
        return []
    return [family if family == OTHER else f"financial_{family}"]


def family_sector_warnings(sector: Sequence[str], family: str | None) -> list[str]:
    """Avertissements de secteur rendus : sans famille, inchanges ; avec une famille, l'avertissement de la famille remplace
    ``financial_sector_out_of_model`` et ``sector_unknown`` (S31.2)."""
    if family is None:
        return list(sector)
    drop = {"financial_sector_out_of_model", "sector_unknown"}
    return [*family_warning(family), *(w for w in sector if w not in drop)]


# ------------------------------------------------------------------ chiffres (S31.3 a S31.5, S31.12)

@dataclass(frozen=True)
class Figure:
    """Un chiffre ou sa raison d'absence : ``value`` None <=> ``reason`` posee. ``tags`` : balises lues ; ``method`` :
    ``tagged`` ou ``none_reported_instance`` (zero prouve par le document XBRL, S31.4)."""
    value: float | None
    reason: str | None = None
    tags: tuple[str, ...] = ()
    method: str | None = None


EQUITY = ("StockholdersEquity",)
PREFERRED = ("PreferredStockValue", "PreferredStockValueOutstanding",
             "PreferredStockIncludingAdditionalPaidInCapitalNetOfDiscount", "PreferredStockIncludingAdditionalPaidInCapital")
GOODWILL = ("Goodwill",)
INTANGIBLES = ("IntangibleAssetsNetExcludingGoodwill",)
AOCI = ("AccumulatedOtherComprehensiveIncomeLossNetOfTax",)
NET_INCOME_COMMON = ("NetIncomeLossAvailableToCommonStockholdersBasic",)
SHARES_OUTSTANDING = ("CommonStockSharesOutstanding",)
NET_INTEREST_INCOME = ("InterestIncomeExpenseNet",)
NONINTEREST_INCOME = ("NoninterestIncome",)
NONINTEREST_EXPENSE = ("NoninterestExpense",)
PROVISION = ("ProvisionForLoanLeaseAndOtherLosses", "ProvisionForLoanLossesExpensed")

# nom du champ -> (prefixe du concept, poste du compte de resultat ?) pour la preuve d'absence (S31.4, S31.12.1)
ABSENT_PREFIXES: dict[str, tuple[str, bool]] = {
    "preferred": ("PreferredStock", False), "goodwill": ("Goodwill", False), "intangibles": ("IntangibleAssetsNet", False),
    "gain_on_sale": ("GainLoss", True), "real_estate_impairment": ("ImpairmentOfRealEstate", True),
}
NONE_REPORTED = "none_reported_instance"

# Familles dont les chiffres sont rendus (S31.9) : fige par la mesure sur des societes neuves (tache 6) ; sinon chaque valeur
# est rendue null avec la raison ``family_not_validated``.
# Fige par la mesure S31.10 du 2026-12-12 (reports/mcp-0.1.23/result.jsonl) : seul l'assureur tient (15 sur 15) ; banque 18 sur 32, REIT 3 sur 6, BDC 3 sur 6.
FAMILY_VALIDATED: dict[str, bool] = {"bank": False, "insurer": True, "reit": False, "bdc": False}


def absent_in_instance(facts: Iterable[Any], prefix: str, ends: Collection[date], *, flow: bool) -> bool:
    """Vrai si le document XBRL ne porte aucun fait monetaire (USD, sans dimension) non nul d'un concept (us-gaap OU d'extension) dont le nom
    commence par ``prefix`` a l'une des dates ``ends`` : fait instantane pour un poste du bilan, fait de periode annuelle
    (350 a 380 jours) pour un poste du compte de resultat (S31.12.1)."""
    wanted = set(ends)
    for f in facts:
        if (not f.name.startswith(prefix) or f.unit != "USD" or f.dims
                or f.end not in wanted or f.value == 0):
            continue
        if flow:
            if f.start is not None and px.ANNUAL_MIN_DAYS <= (f.end - f.start).days <= px.ANNUAL_MAX_DAYS:
                return False
        elif f.start is None:
            return False
    return True


def read(cf: px.CompanyFacts, chain: Sequence[str], end: date, accession: str, *, unit: str = "USD",
         kind: px.Kind = "instant") -> Figure:
    """Premier tag de ``chain`` present dans le depot ``accession`` a ``end`` ; deux valeurs -> ``tag_conflict`` ;
    aucun -> ``not_reported``."""
    for tag in chain:
        try:
            found = px.fact_in_filing(cf, tag, unit=unit, end=end, accession=accession, kind=kind)
        except px.XbrlError as exc:
            if not px.is_conflict(exc):
                raise
            return Figure(None, "tag_conflict", (tag,))
        if found is not None:
            return Figure(found.value, None, (tag,), "tagged")
    return Figure(None, "not_reported")


def component(cf: px.CompanyFacts, chain: Sequence[str], end: date, accession: str, name: str,
              absent: Mapping[str, bool | None], *, kind: px.Kind = "instant") -> Figure:
    """Un poste qui peut manquer sans que ce soit un zero : lu s'il est balise, 0 si le document prouve l'absence (S31.4),
    sinon null ``<name>_unrecognized`` (un concept de meme famille hors chaine) ou ``<name>_unknown``."""
    fig = read(cf, chain, end, accession, kind=kind)
    if fig.reason != "not_reported":
        return fig
    proof = absent.get(name)
    if proof is True:
        return Figure(0.0, None, (), NONE_REPORTED)
    return Figure(None, f"{name}_unrecognized" if proof is False else f"{name}_unknown")


def _first_null(*figs: Figure) -> Figure | None:
    return next((f for f in figs if f.value is None), None)


def _tce(cf: px.CompanyFacts, end: date, accession: str, absent: Mapping[str, bool | None]) -> tuple[dict[str, Figure], Figure]:
    parts = {"equity": read(cf, EQUITY, end, accession),
             "preferred": component(cf, PREFERRED, end, accession, "preferred", absent),
             "goodwill": component(cf, GOODWILL, end, accession, "goodwill", absent),
             "intangibles": component(cf, INTANGIBLES, end, accession, "intangibles", absent)}
    bad = _first_null(*parts.values())
    if bad is not None:
        return parts, Figure(None, bad.reason)
    p = parts
    return parts, Figure(p["equity"].value - p["preferred"].value - p["goodwill"].value - p["intangibles"].value)


def _ex_aoci(tce: Figure, aoci: Figure) -> Figure:
    if tce.value is None:
        return Figure(None, tce.reason)
    if aoci.value is None:
        return Figure(None, "aoci_not_reported" if aoci.reason == "not_reported" else aoci.reason)
    return Figure(tce.value - aoci.value)


def _average_return(income: Figure, closing: Figure, opening: Figure, non_positive: str = "non_positive_tce") -> Figure:
    bad = _first_null(income, closing, opening)
    if bad is not None:
        return Figure(None, bad.reason)
    if closing.value <= 0 or opening.value <= 0:
        return Figure(None, non_positive)
    return Figure(income.value / ((closing.value + opening.value) / 2))


def _per_share(tce: Figure, shares: Figure) -> Figure:
    if tce.value is None:
        return Figure(None, tce.reason)
    if tce.value <= 0:
        return Figure(None, "non_positive_tce")
    if shares.value is None:
        return Figure(None, shares.reason)
    if shares.value <= 0:
        return Figure(None, "non_positive_denominator")
    return Figure(tce.value / shares.value)


def _efficiency(expense: Figure, interest: Figure, other: Figure) -> Figure:
    bad = _first_null(expense, interest, other)
    if bad is not None:
        return Figure(None, bad.reason)
    revenue = interest.value + other.value
    return Figure(None, "non_positive_denominator") if revenue <= 0 else Figure(expense.value / revenue)


def bank_figures(cf: px.CompanyFacts, end: date, accession: str, prior_end: date | None,
                 absent: Mapping[str, bool | None]) -> dict[str, Figure]:
    """Chiffres comptables d'une banque (S31.5) pour l'exercice ``end`` du depot ``accession`` ; ``prior_end`` : exercice
    d'ouverture du meme depot (None -> moyennes ``missing_prior_year``) ; ``absent`` : preuves d'absence du document."""
    parts, tce = _tce(cf, end, accession, absent)
    aoci = read(cf, AOCI, end, accession)
    if prior_end is None:
        tce_open, aoci_open = Figure(None, "missing_prior_year"), Figure(None, "missing_prior_year")
    else:
        tce_open, aoci_open = _tce(cf, prior_end, accession, absent)[1], read(cf, AOCI, prior_end, accession)
    tce_ex, tce_open_ex = _ex_aoci(tce, aoci), _ex_aoci(tce_open, aoci_open)
    income = read(cf, NET_INCOME_COMMON, end, accession, kind="flow")
    shares = read(cf, SHARES_OUTSTANDING, end, accession, unit="shares")
    interest = read(cf, NET_INTEREST_INCOME, end, accession, kind="flow")
    other = read(cf, NONINTEREST_INCOME, end, accession, kind="flow")
    expense = read(cf, NONINTEREST_EXPENSE, end, accession, kind="flow")
    return {**parts, "aoci": aoci, "tce": tce, "tce_ex_aoci": tce_ex, "shares_outstanding": shares,
            "tbv_per_share": _per_share(tce, shares), "net_income_common": income,
            "rotce": _average_return(income, tce, tce_open), "rotce_ex_aoci": _average_return(income, tce_ex, tce_open_ex),
            "net_interest_income": interest, "noninterest_income": other, "noninterest_expense": expense,
            "efficiency_ratio": _efficiency(expense, interest, other),
            "provision_for_credit_losses": read(cf, PROVISION, end, accession, kind="flow"),
            "cet1_ratio": Figure(None, "not_in_xbrl_facts")}


# ------------------------------------------------------------------ assureur, REIT, BDC (S31.6 a S31.8)

PREMIUMS = ("PremiumsEarnedNet",)
CLAIMS = ("PolicyholderBenefitsAndClaimsIncurredNet",)
DEPRECIATION = ("DepreciationDepletionAndAmortization", "DepreciationAndAmortization")
GAIN_ON_SALE = ("GainLossOnSaleOfProperties", "GainLossOnDispositionOfAssets")
REAL_ESTATE_IMPAIRMENT = ("ImpairmentOfRealEstate",)
DILUTED_SHARES = ("WeightedAverageNumberOfDilutedSharesOutstanding",)
DIVIDENDS_DECLARED = "CommonStockDividendsPerShareDeclared"
DIVIDENDS = (DIVIDENDS_DECLARED, "CommonStockDividendsPerShareCashPaid")
NAV_PER_SHARE = ("NetAssetValuePerShare",)
NET_INVESTMENT_INCOME = ("NetInvestmentIncome",)


def _ratio(numerator: Figure, denominator: Figure) -> Figure:
    bad = _first_null(numerator, denominator)
    if bad is not None:
        return Figure(None, bad.reason)
    return Figure(None, "non_positive_denominator") if denominator.value <= 0 else Figure(numerator.value / denominator.value)


def insurer_figures(cf: px.CompanyFacts, end: date, accession: str, prior_end: date | None,
                    absent: Mapping[str, bool | None]) -> dict[str, Figure]:
    """Chiffres comptables d'un assureur (S31.6). Les versions avec et sans AOCI sont toujours rendues ; ``absent`` : sans objet."""
    equity, aoci = read(cf, EQUITY, end, accession), read(cf, AOCI, end, accession)
    if prior_end is None:
        equity_open, aoci_open = Figure(None, "missing_prior_year"), Figure(None, "missing_prior_year")
    else:
        equity_open, aoci_open = read(cf, EQUITY, prior_end, accession), read(cf, AOCI, prior_end, accession)
    ex, ex_open = _ex_aoci(equity, aoci), _ex_aoci(equity_open, aoci_open)
    income = read(cf, NET_INCOME_COMMON, end, accession, kind="flow")
    premiums, claims = read(cf, PREMIUMS, end, accession, kind="flow"), read(cf, CLAIMS, end, accession, kind="flow")
    return {"equity": equity, "aoci": aoci, "equity_ex_aoci": ex, "net_income_common": income,
            "roe": _average_return(income, equity, equity_open, "non_positive_equity"),
            "roe_ex_aoci": _average_return(income, ex, ex_open, "non_positive_equity"),
            "premiums_earned": premiums, "claims_incurred": claims, "losses_to_premiums": _ratio(claims, premiums),
            "combined_ratio": Figure(None, "not_in_xbrl_facts"), "embedded_value": Figure(None, "not_computable_from_xbrl")}


def reit_figures(cf: px.CompanyFacts, end: date, accession: str, prior_end: date | None,
                 absent: Mapping[str, bool | None]) -> dict[str, Figure]:
    """Chiffres comptables d'un REIT (S31.7) : FFO selon la definition Nareit, jamais d'AFFO ni de NAV."""
    income = read(cf, NET_INCOME_COMMON, end, accession, kind="flow")
    depreciation = read(cf, DEPRECIATION, end, accession, kind="flow")
    gain = component(cf, GAIN_ON_SALE, end, accession, "gain_on_sale", absent, kind="flow")
    impairment = component(cf, REAL_ESTATE_IMPAIRMENT, end, accession, "real_estate_impairment", absent, kind="flow")
    bad = _first_null(income, depreciation, gain, impairment)
    if bad is None:
        ffo = Figure(income.value + depreciation.value - gain.value + impairment.value)
    else:
        keep = bad is income or bad.reason == "tag_conflict"
        ffo = Figure(None, bad.reason if keep else "ffo_component_missing")
    shares = read(cf, DILUTED_SHARES, end, accession, unit="shares", kind="flow")
    dividend = read(cf, DIVIDENDS, end, accession, unit="USD/shares", kind="flow")
    if dividend.value is not None:
        dividend = dataclasses.replace(dividend, method="declared" if dividend.tags == (DIVIDENDS_DECLARED,) else "paid")
    return {"net_income_common": income, "depreciation": depreciation, "gain_on_sale": gain,
            "real_estate_impairment": impairment, "ffo": ffo, "diluted_shares": shares, "ffo_per_share": _ratio(ffo, shares),
            "dividends_per_share": dividend, "affo": Figure(None, "not_standardized"),
            "nav": Figure(None, "not_computable_from_xbrl")}


def bdc_figures(cf: px.CompanyFacts, end: date, accession: str, prior_end: date | None,
                absent: Mapping[str, bool | None]) -> dict[str, Figure]:
    """Chiffres comptables d'une BDC (S31.8) : valeur d'actif net par action et revenu net d'investissement."""
    return {"nav_per_share": read(cf, NAV_PER_SHARE, end, accession, unit="USD/shares"),
            "net_investment_income": read(cf, NET_INVESTMENT_INCOME, end, accession, kind="flow")}


_BUILDERS = {"bank": bank_figures, "insurer": insurer_figures, "reit": reit_figures, "bdc": bdc_figures}



def family_figures(family: str | None, cf: px.CompanyFacts, end: date, accession: str, prior_end: date | None,
                   absent: Mapping[str, bool | None]) -> dict[str, Figure] | None:
    """Chiffres de la famille ; None pour ``financial_other`` (aucun chiffre propre) et hors financieres."""
    build = _BUILDERS.get(family or "")
    return None if build is None else build(cf, end, accession, prior_end, absent)
