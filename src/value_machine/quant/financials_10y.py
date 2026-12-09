"""Reconstitution d'un historique annuel (10 ans par defaut) avec garde Point-in-Time.

Chaque ligne garde, pour chaque valeur, le fait XBRL qui l'a fournie (tag, depot, date)
et ``known_at`` = date de depot la plus tardive parmi les faits utilises : la ligne
n'etait pas connue du marche avant cette date. Avec ``as_of``, aucun fait depose apres
la date n'est lu (garde PIT de bout en bout, via parser_xbrl).

Absent n'est jamais zero : un champ non tague vaut None.

DETTE : regle REGISTER (emprunts + location-financement + court terme), toutes les
composantes lues dans le MEME 10-K (normalizer.debt_in_filing).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from value_machine.quant import normalizer as nz
from value_machine.quant import parser_xbrl as px

# Regle gelee (REGISTER 2026-12-07) ; mappage XBRL valide face a la verite terrain GOOGL
# (tests/test_quant_googl.py). Si False, toute metrique utilisant la dette est provisoire.
DEBT_DEFINITION_FROZEN = True

# champ -> (tags par priorite, unite, nature)
CONCEPTS: dict[str, tuple[list[str], str, px.Kind]] = {
    "revenue": (px.CHAINS["revenue"], "USD", "flow"),
    "ebit": (["OperatingIncomeLoss"], "USD", "flow"),
    # Repli EBIT (sans ligne "resultat d'exploitation", ex. ADP) : RAI + charge d'interets,
    # lus dans le MEME depot (REGISTER, amendement 2026-12-07).
    "interest_expense": (["InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt",
                          "InterestExpenseOperating"], "USD", "flow"),  # ADP FY2024
    "pretax_income": (px.CHAINS["pretax_income"], "USD", "flow"),
    "income_tax": (["IncomeTaxExpenseBenefit"], "USD", "flow"),
    "net_income": (nz.NET_INCOME_CHAIN, "USD", "flow"),
    "rd_expense": (["ResearchAndDevelopmentExpense",
                    "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost"], "USD", "flow"),  # ON
    "ocf": (["NetCashProvidedByUsedInOperatingActivities"], "USD", "flow"),
    # NVIDIA FY2022+ : PaymentsToAcquireProductiveAssets (PP&E + incorporels).
    # ADP : PaymentsToAcquireOtherPropertyPlantAndEquipment = ligne "Capital expenditures".
    "capex": (["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets",
               "PaymentsToAcquireOtherPropertyPlantAndEquipment"], "USD", "flow"),
    # Caterpillar : seule la charge du compte de resultat est taguee (meme montant).
    "sbc": (["ShareBasedCompensation", "AllocatedShareBasedCompensationExpense"], "USD", "flow"),
    "eps_diluted": ([nz.EPS_DILUTED_TAG], "USD/shares", "flow"),
    # Extreme Networks FY2019-2021 : ligne "Cash and cash equivalents" taguee `Cash`.
    "cash": (["CashAndCashEquivalentsAtCarryingValue", "Cash"], "USD", "instant"),
    # Sous-total imprime "cash et placements court terme" (Caterpillar FY2016-2019, Coca-Cola) :
    # repli du cash excedentaire quand cash + titres ne sont pas tous deux tagues.
    "cash_and_short_term": (["CashCashEquivalentsAndShortTermInvestments"], "USD", "instant"),
    "short_term_securities": (
        ["MarketableSecuritiesCurrent", "AvailableForSaleSecuritiesCurrent",
         "AvailableForSaleSecuritiesDebtSecuritiesCurrent", "ShortTermInvestments"],
        "USD", "instant"),
    "current_assets": (["AssetsCurrent"], "USD", "instant"),
    "current_liabilities": (["LiabilitiesCurrent"], "USD", "instant"),
    "total_liabilities": (["Liabilities"], "USD", "instant"),
    # A5.4 : preferentielles ; une valeur 0 taguee compte comme taguee (NCAV : Task 5).
    "preferred_stock": (nz.PREFERRED_CHAIN, "USD", "instant"),
    # Entegris : seul le total incluant les minoritaires est tague.
    "equity": (["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"],
               "USD", "instant"),
    # Baux : exclus de la dette (REGISTER), gardes comme engagement pour red_flags.
    "operating_lease_liabilities": (["OperatingLeaseLiability"], "USD", "instant"),
}


@dataclass
class FinancialYear:
    fiscal_year_end: date
    values: dict[str, float | None]
    sources: dict[str, px.Fact] = field(default_factory=dict)
    shares: nz.SharesResult | None = None
    split_factor: float | None = None       # base du depot des actions -> base la plus recente
    debt: nz.DebtResult | None = None
    original: px.Fact | None = None         # un fait du depot annuel d'origine
    ebit_method: str | None = None          # "operating_income" | "pretax_plus_interest"
    zero_from_instance: tuple[str, ...] = ()  # champs mis a 0 sur preuve d'absence (instance)
    net_income_method: str | None = None    # "chain" | "basic_available" | "profitloss_minus_nci"
    liabilities_method: str | None = None   # "chain" | "total_minus_equity" | "total_minus_equity_no_nci"
    eps_split_factor: float | None = None   # base du depot du BPA dilue -> base la plus recente (A6.1)
    conflicts: tuple[str, ...] = ()         # champs laisses inconnus pour conflit de balises (A6.2)

    def note_conflicts(self, names) -> None:
        """Ajoute des champs en conflit (sans doublon, ordre d'arrivee)."""
        self.conflicts = tuple(dict.fromkeys((*self.conflicts, *names)))

    @property
    def debt_method(self) -> str | None:
        return None if self.debt is None else self.debt.method

    def __getitem__(self, key: str) -> float | None:
        return self.values.get(key)

    @property
    def original_filing_date(self) -> date:
        """Date du depot annuel d'origine de l'exercice (10-K ou 20-F)."""
        return (self.original or self.sources["revenue"]).filed

    @property
    def original_form(self) -> str:
        return (self.original or self.sources["revenue"]).form

    @property
    def known_at(self) -> date:
        """Date a laquelle TOUTES les valeurs de la ligne etaient deposees (>= 10-K d'origine
        quand un champ n'a ete tague que dans un 10-K posterieur)."""
        dates = [f.filed for f in self.sources.values()]
        for extra in (self.shares, self.debt):
            if extra is not None and extra.value is not None and extra.filed is not None:
                dates.append(extra.filed)
        return max(dates)


def build_financials(
    cf: px.CompanyFacts,
    *,
    years: int = 10,
    as_of: date | None = None,
    policy: px.Policy = "first_filed",
    amendment5: bool = True,
) -> list[FinancialYear]:
    """Les ``years`` derniers exercices connus a ``as_of`` (ancre : le chiffre d'affaires)."""
    if years < 1:
        raise px.XbrlError("years must be >= 1")
    def resolve(name: str) -> dict[date, px.Fact]:
        tags, unit, kind = CONCEPTS[name]
        return px.resolve_chain(cf, tags, unit=unit, kind=kind, policy=policy, as_of=as_of)

    series = {name: resolve(name) for name in CONCEPTS if name != "preferred_stock"}
    preferred_conflict = False
    try:
        series["preferred_stock"] = resolve("preferred_stock")
    except px.XbrlError as exc:
        # A6.2 : conflit de balises sur les preferentielles -> champ inconnu pour tous les exercices
        if not amendment5 or not px.is_conflict(exc):
            raise
        series["preferred_stock"], preferred_conflict = {}, True
    ends = sorted(series["revenue"])[-years:]
    if not ends:
        if any(tax == "ifrs-full" for tax, _ in cf.facts):
            raise px.XbrlError(f"{cf.name!r} files in IFRS (ifrs-full); only us-gaap filers are supported")
        filed_dates = [f.filed for units in cf.facts.values() for fl in units.values() for f in fl]
        when = f"on or before {as_of}" if as_of is not None else "as of today"
        first = (f"; its first XBRL filing is dated {min(filed_dates).isoformat()}" if filed_dates
                 else "; it has no XBRL facts")
        raise px.XbrlError(f"no annual revenue filed {when} for {cf.name!r}{first}.")

    first = px.original_annual_filings(cf, ends, as_of=as_of)
    originals = {e: (first[e].accession, first[e].filed) if e in first
                 else (series["revenue"][e].accession, series["revenue"][e].filed) for e in ends}
    shares = nz.diluted_shares_by_year(cf, as_of=as_of, ends_to_filing=originals)
    debts = nz.debt_by_year(cf, originals, as_of=as_of)
    factors = nz.split_factors_by_filing(cf, as_of=as_of)

    rows = []
    for end in ends:
        sources = {name: s[end] for name, s in series.items() if end in s}
        values: dict[str, float | None] = {name: (s[end].value if end in s else None) for name, s in series.items()}

        ebit_method = "operating_income" if values["ebit"] is not None else None
        if values["ebit"] is None and end in series["pretax_income"]:
            pre = series["pretax_income"][end]
            interest = next(
                (f for t in CONCEPTS["interest_expense"][0]
                 if (f := px.fact_in_filing(cf, t, unit="USD", end=end, accession=pre.accession))),
                None,
            )
            if interest is not None:
                values["ebit"] = pre.value + interest.value
                sources["ebit"] = interest
                ebit_method = "pretax_plus_interest"

        conflicts: list[str] = ["preferred_stock"] if preferred_conflict else []
        net_income_method = "chain" if values["net_income"] is not None else None
        if values["net_income"] is None and amendment5:
            fb = nz.net_income_fallback(cf, end, originals[end][0], conflicts)
            if fb is not None:
                values["net_income"], net_income_method, sources["net_income"] = fb

        liabilities_method = "chain" if values["total_liabilities"] is not None else None
        if values["total_liabilities"] is None and amendment5:
            lb = nz.liabilities_fallback(cf, end, originals[end][0], conflicts)
            if lb is not None:
                values["total_liabilities"], sources["total_liabilities"] = lb
                liabilities_method = "total_minus_equity"

        tax_rate = nz.normalized_tax_rate(values["income_tax"], values["pretax_income"])
        values["tax_rate_normalized"] = tax_rate
        values["nopat"] = nz.nopat(values["ebit"], tax_rate)
        values["excess_cash"] = nz.excess_cash(values["cash"], values["short_term_securities"])
        if values["excess_cash"] is None:
            values["excess_cash"] = values["cash_and_short_term"]
        values["debt"] = debts[end].value
        values["debt_noncurrent"] = debts[end].noncurrent

        sh = shares.get(end)
        factor = None
        if sh is not None and sh.value is not None and factors:
            factor = nz.factor_for(cf, sh.accession, sh.filed, factors)
        eps_src = sources.get("eps_diluted")        # fait qui a fourni le BPA : son depot donne la base
        eps_factor = None
        if eps_src is not None:
            eps_factor = nz.factor_for(cf, eps_src.accession, eps_src.filed, factors)   # factors[acc] d'abord
        values["diluted_shares"] = sh.value if sh else None
        values["diluted_shares_latest_basis"] = (
            sh.value * factor if sh is not None and sh.value is not None and factor is not None else None
        )
        rows.append(FinancialYear(end, values, sources, sh, factor, debts[end], first.get(end), ebit_method,
                                 net_income_method=net_income_method, liabilities_method=liabilities_method,
                                 eps_split_factor=eps_factor, conflicts=tuple(dict.fromkeys(conflicts))))
    return rows
