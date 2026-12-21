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

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date

from value_machine.quant import issuer_profile as ip
from value_machine.quant import normalizer as nz
from value_machine.quant import parser_xbrl as px
from value_machine.quant import revenue as rv
from value_machine.quant import share_scale as ss
from value_machine.quant import sign_rules as sr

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
    # Allocation du capital (REGISTER 0.1.7, point 1) : montants tels que tagues, sans changement
    # de signe. Comme toute chaine, l'ordre ne departage que les faits deposes le meme jour : la
    # balise source peut changer d'un exercice a l'autre (gardee dans ``sources``).
    "dividends_paid": (["PaymentsOfDividendsCommonStock", "PaymentsOfDividends"], "USD", "flow"),
    "buybacks": (["PaymentsForRepurchaseOfCommonStock", "PaymentsForRepurchaseOfEquity"], "USD", "flow"),
    # Scores Piotroski et Altman (REGISTER 0.1.8, point 1). Benefices non distribues : negatif
    # possible (deficit cumule), garde tel quel.
    "total_assets": (["Assets"], "USD", "instant"),
    "retained_earnings": (["RetainedEarningsAccumulatedDeficit"], "USD", "instant"),
    # Marge brute : sans balise, repli CA - cout des ventes lus dans le MEME depot que le CA retenu.
    "gross_profit": (["GrossProfit"], "USD", "flow"),
    "cost_of_revenue": (["CostOfRevenue", "CostOfGoodsAndServicesSold"], "USD", "flow"),
    # M-score de Beneish (REGISTER 0.1.9, point 1). Immobilisations : la balise qui inclut les
    # droits d'usage des locations-financement n'est pas dans la chaine (autre definition).
    "receivables": (["AccountsReceivableNetCurrent", "ReceivablesNetCurrent"], "USD", "instant"),
    "ppe_net": (["PropertyPlantAndEquipmentNet",
                 # S32.9 (0.1.24) : META, GOOGL 2025+, AMZN : immobilisations PLUS droits d'usage des locations-financement
                 "PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetAfterAccumulatedDepreciationAndAmortization"],
                "USD", "instant"),
    "depreciation": (["Depreciation"], "USD", "flow"),
    "sga": (["SellingGeneralAndAdministrativeExpense"], "USD", "flow"),
    # Champs de service des replis, jamais rendus : D&A (si la depreciation n'est pas taguee),
    # frais commerciaux + frais administratifs lus dans le depot du CA (si le SG&A ne l'est pas).
    "depreciation_and_amortization": (["DepreciationDepletionAndAmortization", "DepreciationAndAmortization"],
                                      "USD", "flow"),
    "selling_marketing": (["SellingAndMarketingExpense"], "USD", "flow"),
    "general_admin": (["GeneralAndAdministrativeExpense"], "USD", "flow"),
}

# Champs d'allocation du capital : absents -> None (jamais 0 derive de l'instance) ; un conflit de
# balises (A6.2) les rend inconnus pour tous les exercices, comme ``preferred_stock``.
CAPITAL_FIELDS: tuple[str, ...] = ("dividends_paid", "buybacks")

# Entrees des scores (REGISTER 0.1.8, point 1) : meme regle d'absence et de conflit.
SCORE_FIELDS: tuple[str, ...] = ("total_assets", "retained_earnings", "gross_profit", "cost_of_revenue")

# Entrees du M-score de Beneish (REGISTER 0.1.9, point 1) : meme regle d'absence et de conflit.
BENEISH_FIELDS: tuple[str, ...] = ("receivables", "ppe_net", "depreciation", "sga")
# Methode des creances par balise (REGISTER 0.1.9, precision) : creances clients ou toutes
# les creances, deux perimetres que DSRI ne compare jamais entre eux.
_RECEIVABLES_METHODS = {"AccountsReceivableNetCurrent": "accounts_receivable",
                        "ReceivablesNetCurrent": "receivables_total"}

# S32.9 : deux perimetres d'immobilisations nettes que AQI et DEPI ne comparent jamais entre eux.
_PPE_METHODS = {"PropertyPlantAndEquipmentNet": "ppe_net",
                "PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetAfterAccumulatedDepreciationAndAmortization":
                    "ppe_net_incl_finance_lease_rou"}

# Champs de service des replis Beneish : lus, jamais rendus par aucune sortie.
SERVICE_FIELDS: tuple[str, ...] = ("depreciation_and_amortization", "selling_marketing", "general_admin")

# Champs dont un conflit de balises (A6.2) est isole au lieu de faire echouer le build.
_ISOLATED_CONFLICT_FIELDS: tuple[str, ...] = ("preferred_stock", *CAPITAL_FIELDS, *SCORE_FIELDS,
                                              *BENEISH_FIELDS, *SERVICE_FIELDS)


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
    gross_profit_method: str | None = None  # "tagged" | "revenue_minus_cost" (REGISTER 0.1.8)
    depreciation_method: str | None = None  # "depreciation" | "depreciation_and_amortization" (0.1.9)
    sga_method: str | None = None           # "tagged" | "selling_plus_ga" (REGISTER 0.1.9)
    ppe_method: str | None = None           # "ppe_net" | "ppe_net_incl_finance_lease_rou" (S32.9)
    receivables_method: str | None = None   # "accounts_receivable" | "receivables_total" (0.1.9 precision)
    # "chain" | "proven_total" | "goods_net_proven" (0.1.13) | "statement_total" (0.1.38 R1); None = 0.1.13 rules off
    revenue_method: str | None = None
    cash_method: str | None = None          # "tagged" | "total_minus_restricted" (0.1.13) ; None = unknown or rules off
    # None if excess_cash is known; "unclassified_securities" (cash known, a securities fact blocks the proof of
    # absence); "balance_sheet_not_in_filing" (0.1.38 D1: no balance sheet of that date in the instance);
    # otherwise "not_reported" (0.1.13)
    excess_cash_reason: str | None = None
    # voie des titres courants (0.1.15, S7) : "tagged" | "cash_and_short_term" | "none_reported_instance" |
    # "balance_structure" | "balance_structure_zero" ; None = inconnus
    securities_method: str | None = None
    securities_lines: tuple[tuple[str, float], ...] = ()   # lignes du bilan lues (nom qualifie, valeur)
    securities_note: str | None = None      # "possibly_in_other_lines" sur un zero de la structure (0.1.16, S18)
    structure_unknown: str | None = None    # cause d'un echec de la structure (mesure S8 ; non affichee)
    # capex (0.1.18, S22) : "tagged" | "cash_flow_structure" | "cash_flow_structure_total" ; S44.2 :
    # "tagged_plus_cash_flow_lines" | "cash_flow_lines" (depot de ``sources["capex"]``) ; None = inconnu
    capex_method: str | None = None
    capex_zero_proven: bool = False         # 0.1.19, S26.3 : zero garde malgre un libelle refuse, non confirme
    capex_note: str | None = None           # "includes_investments", "unconfirmed_line" ou None
    capex_lines: tuple[tuple[str, float], ...] = ()        # lignes du tableau de flux comptees
    capex_unknown: str | None = None        # cause d'un echec de la structure (affichee si "unclassified_lines")
    no_balance_sheet_in_filing: bool = False   # 0.1.38 D1: the filing instance prints no balance sheet at that date
    borrowings_unclassified: bool = False   # dette inconnue, mais l'instance porte des emprunts non nuls (S22.5)
    # SBC (S43.2) : "tagged" | "cash_flow_structure" (elements du tableau des flux, instance du depot) ; None = inconnue
    sbc_method: str | None = None
    sbc_lines: tuple[tuple[str, float], ...] = ()          # elements du tableau des flux comptes (S43.2)
    # S44.3 : champs rendus null par leur signe ("sbc", "capex", "interest_expense", et "ebit" quand les interets du
    # repli resultat avant impot + interets le sont)
    negative: tuple[str, ...] = ()
    # CA de contrats garde sans preuve alors que le meme depot publie un autre total (0.1.13)
    revenue_doubtful: bool = False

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
        # les champs de service (replis Beneish) sont lus, jamais rendus : hors known_at
        dates = [f.filed for n, f in self.sources.items() if n not in SERVICE_FIELDS]
        for extra in (self.shares, self.debt):
            if extra is not None and extra.value is not None and extra.filed is not None:
                dates.append(extra.filed)
        return max(dates)


def field_reason(row: FinancialYear, name: str) -> str | None:
    """Reason for an unknown field (capital allocation, score and M-score inputs): None if the value is
    known, ``"tag_conflict"`` if the field has a tag conflict, otherwise ``"not_reported"``."""
    if row[name] is not None:
        return None
    if name in row.negative and name in sr.REASONS:            # S44.3
        return sr.REASONS[name]
    return "tag_conflict" if name in row.conflicts else "not_reported"


def shares_reason(row: FinancialYear) -> str | None:
    """Reason ``diluted_shares_latest_basis`` is unknown: doubtful scale (0.1.17, S20), split or nothing published."""
    if row["diluted_shares_latest_basis"] is not None:
        return None
    if row.shares is not None and row.shares.method in (ss.SUSPECT, nz.IMPLAUSIBLE):    # S20 ; S44.4.4
        return row.shares.method
    return "split_factor_unknown" if row["diluted_shares"] is not None else field_reason(row, "diluted_shares")


def eps_split_factor_reason(row: FinancialYear) -> str | None:
    """Raison de ``eps_split_factor`` inconnu : lien de split non prouve (REGISTER S42.2.4) quand le BPA
    est connu, sinon la raison du BPA."""
    if row.eps_split_factor is not None:
        return None
    return "split_factor_unknown" if row["eps_diluted"] is not None else field_reason(row, "eps_diluted")


# causes d'un capex inconnu qui sont affichees ; les autres (somme, structure) : "not_reported"
# S44.2 : capex_line_unclear (ligne douteuse plus grande, ou tableau des flux qui ne boucle pas)
CAPEX_REASONS = ("unclassified_lines", "source_unavailable", "partial_line", "not_capex_line", "capex_line_unclear")


def capex_reason(row: FinancialYear) -> str | None:
    """Raison d'un ``capex`` inconnu (0.1.18, S22.5, S22.8 et S23.4)."""
    if row["capex"] is None and row.capex_unknown in CAPEX_REASONS:
        return row.capex_unknown
    return field_reason(row, "capex")


def ebit_reason(row: FinancialYear) -> str | None:
    """Raison d'un ``ebit`` inconnu (0.1.19) : ``no_interest_expense`` si le resultat avant impot est connu mais aucune charge
    d'interets ne permet le repli (Nike publie un net), sinon ``not_reported``."""
    if row["ebit"] is not None:
        return None
    if "ebit" in row.negative:                                  # S44.3 : interets negatifs du repli
        return sr.EBIT_REASON
    return "no_interest_expense" if row["pretax_income"] is not None else "not_reported"


def nopat_reason(row: FinancialYear) -> str | None:
    """Raison d'un ``nopat`` inconnu (0.1.19) : ``missing_ebit``, ou ``missing_input`` si l'EBIT est connu."""
    if row["nopat"] is not None:
        return None
    return "missing_ebit" if row["ebit"] is None else "missing_input"


def debt_reason(row: FinancialYear) -> str | None:
    """Reason for an unknown ``debt`` (0.1.18, S22.5): conflict, the rule's method, borrowings that cannot be totalled.

    ``balance_sheet_not_in_filing`` (0.1.38 D1, S53.1 point 3): the instance prints no balance sheet of that date, so
    no absence of borrowings could be proven.
    """
    reason = field_reason(row, "debt")
    if reason != "not_reported":
        return reason
    if row["debt"] is None and row.no_balance_sheet_in_filing and row.debt_method == "unavailable":
        return nz.NO_BALANCE_SHEET
    if row.borrowings_unclassified:
        return "unclassified_borrowings"
    return reason if row.debt_method in (None, "unavailable") else row.debt_method


# Nom 0.1.7, garde comme alias.
capital_reason = field_reason


NEW_REGISTRANT_DAYS = 730
NEW_REGISTRANT_NOTE = (" If this ticker recently moved to a new SEC registrant (for example a "
                       "holding-company reorganization), its history is filed under the former CIK, "
                       "which this server does not follow.")


def gross_profit_from_cost(revenue: float, cost: px.Fact) -> float:
    """Gross profit fallback (REGISTER 0.1.8): revenue minus the cost of revenue read in the revenue's filing. Also used
    to rebuild it when the revenue is replaced after the build (0.1.38 R1, C3)."""
    return revenue - cost.value


def closed_before_filing(ends: Sequence[date], originals: Mapping[date, tuple[str, date]]) -> list[date]:
    """REGISTER 0.1.17, S19.2 : garde les exercices dont le 10-K d'origine est depose A LA CLOTURE OU APRES ;
    un depot anterieur a la cloture est impossible (Tarena/VSA 2023-12-31 depose le 2023-04-28)."""
    return [e for e in ends if originals[e][1] >= e]


def build_financials(
    cf: px.CompanyFacts,
    *,
    years: int = 10,
    as_of: date | None = None,
    policy: px.Policy = "first_filed",
    amendment5: bool = True,
    proven_tags: bool = True,
) -> list[FinancialYear]:
    """Les ``years`` derniers exercices connus a ``as_of`` (ancre : le chiffre d'affaires)."""
    if years < 1:
        raise px.XbrlError("years must be >= 1")
    def resolve(name: str) -> dict[date, px.Fact]:
        tags, unit, kind = CONCEPTS[name]
        if name == "ppe_net":
            # S32.9 : priorite par BALISE, pas par date de depot : la balise etroite gagne chaque fois qu'elle existe
            # pour l'exercice ; la longue ne comble que les exercices sans balise etroite (pas de bascule de definition)
            merged: dict[date, px.Fact] = {}
            for tag in reversed(tags):
                merged.update(px.resolve_chain(cf, [tag], unit=unit, kind=kind, policy=policy, as_of=as_of))
            return dict(sorted(merged.items()))
        return px.resolve_chain(cf, tags, unit=unit, kind=kind, policy=policy, as_of=as_of)

    series = {name: resolve(name) for name in CONCEPTS if name not in _ISOLATED_CONFLICT_FIELDS}
    isolated_conflicts: list[str] = []
    for name in _ISOLATED_CONFLICT_FIELDS:
        try:
            series[name] = resolve(name)
        except px.XbrlError as exc:
            # A6.2 : conflit de balises -> champ inconnu pour tous les exercices
            if not amendment5 or not px.is_conflict(exc):
                raise
            series[name] = {}
            isolated_conflicts.append(name)
    # CA prouve (REGISTER 0.1.13, B1 a B3) : remplace la chaine, donc ancre, marge brute et SG&A suivent.
    revenue_methods: dict[date, str] = {}
    doubtful: set[date] = set()
    chain_ends = set(series["revenue"])
    if proven_tags:
        series["revenue"], revenue_methods, doubtful = rv.resolve(cf, series["revenue"], as_of=as_of)
    added = set(series["revenue"]) - chain_ends         # exercices ajoutes par B3 (aucun CA de chaine)
    ends = sorted(series["revenue"])[-years:]
    if not ends:
        basis = ip.reporting_basis(cf, as_of=as_of)     # REGISTER S47.3 : dire pourquoi rien n'est lu
        if basis.standard == "ifrs-full" or any(tax == "ifrs-full" for tax, _ in cf.facts):
            raise px.XbrlError(f"{cf.name!r} files in IFRS (ifrs-full); only us-gaap filers are supported",
                               code=px.OUT_OF_SCOPE)
        if basis.currency not in (None, "USD"):
            raise px.XbrlError(f"{cf.name!r} reports in {basis.currency} ({basis.standard}); "
                               "only annual figures in USD are read", code=px.UNSUPPORTED_FILER)
        if basis.form == "40-F":
            raise px.XbrlError(f"{cf.name!r} files its annual report on Form 40-F; only 10-K and 20-F annual "
                               "reports are read", code=px.UNSUPPORTED_FILER)
        filed_dates = [f.filed for units in cf.facts.values() for fl in units.values() for f in fl]
        when = f"on or before {as_of}" if as_of is not None else "as of today"
        first = (f"; its first XBRL filing is dated {min(filed_dates).isoformat()}" if filed_dates
                 else "; it has no XBRL facts")
        message = f"no annual revenue filed {when} for {cf.name!r}{first}."
        # premier depot recent (< 730 jours avant as_of ou aujourd'hui) : changement d'entite probable
        reference = as_of if as_of is not None else date.today()
        if filed_dates and 0 <= (reference - min(filed_dates)).days < NEW_REGISTRANT_DAYS:
            message += NEW_REGISTRANT_NOTE
        raise px.XbrlError(message, code=px.NO_ANNUAL_FINANCIALS)

    first = px.original_annual_filings(cf, ends, as_of=as_of)
    originals = {e: (first[e].accession, first[e].filed) if e in first
                 else (series["revenue"][e].accession, series["revenue"][e].filed) for e in ends}
    # REGISTER 0.1.17, S19.2 : un exercice clos APRES le depot de son 10-K d'origine est impossible.
    ends = closed_before_filing(ends, originals)
    if not ends:
        raise px.XbrlError(f"no usable fiscal year for {cf.name!r}: every filing date precedes its period end.",
                           code=px.NO_ANNUAL_FINANCIALS)
    originals = {e: originals[e] for e in ends}
    chain_originals = {e: o for e, o in originals.items() if e not in added}
    shares = nz.diluted_shares_by_year(cf, as_of=as_of, ends_to_filing=chain_originals)
    debts = nz.debt_by_year(cf, chain_originals, as_of=as_of, proven_tags=proven_tags)
    # Exercice ajoute par B3 : un conflit de balises sur la dette ou les actions les rend inconnues pour
    # cet exercice seul (comme A6.2), jamais une erreur pour l'emetteur. Un exercice de chaine leve comme avant.
    added_conflicts: dict[date, list[str]] = {}
    for end in sorted(added & set(ends)):
        one = {end: originals[end]}
        try:
            shares.update(nz.diluted_shares_by_year(cf, as_of=as_of, ends_to_filing=one))
        except px.XbrlError as exc:
            if not px.is_conflict(exc):
                raise
            shares[end] = nz.SharesResult(None, "unavailable")
            added_conflicts.setdefault(end, []).append("diluted_shares")
        try:
            debts.update(nz.debt_by_year(cf, one, as_of=as_of, proven_tags=proven_tags))
        except px.XbrlError as exc:
            if not px.is_conflict(exc):
                raise
            debts[end] = nz.DebtResult(None, "unavailable")
            added_conflicts.setdefault(end, []).append("debt")
    factors = nz.split_factors_by_filing(cf, as_of=as_of)

    rows = []
    for end in ends:
        sources = {name: s[end] for name, s in series.items() if end in s}
        values: dict[str, float | None] = {name: (s[end].value if end in s else None) for name, s in series.items()}

        # S44.4.1 : BPA BasicAndDiluted d'un depot sans BPA dilue, seulement si aucun BPA dilue n'est servi
        if values["eps_diluted"] is None and "eps_diluted" not in isolated_conflicts:
            bd = nz.eps_basic_and_diluted(cf, end, policy=policy, as_of=as_of)
            if bd is not None:
                values["eps_diluted"], sources["eps_diluted"] = bd.value, bd
        # S44.3 : SBC, CapEx, interets negatifs -> null (interets : oppose exact de la balise suivante, meme depot)
        negative = list(sr.apply(cf, values, sources, end, {n: CONCEPTS[n][0] for n in sr.REASONS}))
        ebit_method = "operating_income" if values["ebit"] is not None else None
        if values["ebit"] is None and end in series["pretax_income"]:
            pre = series["pretax_income"][end]
            interest = next(
                (f for t in CONCEPTS["interest_expense"][0]
                 if (f := px.fact_in_filing(cf, t, unit="USD", end=end, accession=pre.accession))),
                None,
            )
            if interest is not None:
                interest = sr.checked(cf, "interest_expense", interest, CONCEPTS["interest_expense"][0], end)
                if interest is None:
                    negative.append("ebit")                 # S44.3 : EBIT du repli null avec ses interets
            if interest is not None:
                values["ebit"] = pre.value + interest.value
                sources["ebit"] = interest
                ebit_method = "pretax_plus_interest"

        # Repli de la marge brute (REGISTER 0.1.8) : cout des ventes lu dans le depot du CA retenu.
        # Un conflit sur la marge ou sur le cout laisse la marge au seul fait tague.
        gross_profit_method = "tagged" if values["gross_profit"] is not None else None
        if (values["gross_profit"] is None and "gross_profit" not in isolated_conflicts
                and "cost_of_revenue" not in isolated_conflicts):
            rev = series["revenue"][end]
            # Conflit du cout dans ce depot : isole avant par resolve_chain (repli saute), fact_in_filing ne leve pas ici.
            cost = next(
                (f for t in CONCEPTS["cost_of_revenue"][0]
                 if (f := px.fact_in_filing(cf, t, unit="USD", end=end, accession=rev.accession))),
                None,
            )
            if cost is not None:
                values["gross_profit"] = gross_profit_from_cost(rev.value, cost)
                sources["gross_profit"] = cost
                gross_profit_method = "revenue_minus_cost"

        # Repli de la depreciation (REGISTER 0.1.9) : la D&A de l'exercice quand la depreciation
        # seule n'est pas taguee. Un conflit sur la depreciation laisse le champ inconnu.
        depreciation_method = "depreciation" if values["depreciation"] is not None else None
        da = series["depreciation_and_amortization"].get(end)
        if values["depreciation"] is None and "depreciation" not in isolated_conflicts and da is not None:
            values["depreciation"] = da.value
            sources["depreciation"] = da
            depreciation_method = "depreciation_and_amortization"

        # Repli du SG&A (REGISTER 0.1.9) : frais commerciaux + frais administratifs, les DEUX lus
        # dans le depot du CA retenu. Un conflit sur le total ou sur une partie saute le repli.
        sga_method = "tagged" if values["sga"] is not None else None
        if values["sga"] is None and not {"sga", "selling_marketing", "general_admin"} & set(isolated_conflicts):
            rev = series["revenue"][end]
            # Conflit d'une partie dans ce depot : isole avant par resolve_chain, fact_in_filing ne leve pas ici.
            parts = [px.fact_in_filing(cf, CONCEPTS[name][0][0], unit="USD", end=end, accession=rev.accession)
                     for name in ("selling_marketing", "general_admin")]
            if all(p is not None for p in parts):
                values["sga"] = parts[0].value + parts[1].value
                sources["sga"] = parts[1]
                sga_method = "selling_plus_ga"

        # Balise retenue des creances (REGISTER 0.1.9, precision) : deux perimetres differents.
        rec = sources.get("receivables") if values["receivables"] is not None else None
        receivables_method = None if rec is None else _RECEIVABLES_METHODS[rec.tag]
        ppe = sources.get("ppe_net") if values["ppe_net"] is not None else None
        ppe_method = None if ppe is None else _PPE_METHODS.get(ppe.tag)

        conflicts: list[str] = [*isolated_conflicts, *added_conflicts.get(end, ())]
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
        securities_method = "tagged" if values["short_term_securities"] is not None else None
        if values["excess_cash"] is None:
            values["excess_cash"] = values["cash_and_short_term"]
            if securities_method is None and values["excess_cash"] is not None:
                securities_method = "cash_and_short_term"
        cash_method = "tagged" if proven_tags and values["cash"] is not None else None
        excess_cash_reason = None if values["excess_cash"] is not None else "not_reported"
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
                                 eps_split_factor=eps_factor, conflicts=tuple(dict.fromkeys(conflicts)),
                                 gross_profit_method=gross_profit_method,
                                 depreciation_method=depreciation_method, sga_method=sga_method,
                                 receivables_method=receivables_method, ppe_method=ppe_method,
                                 revenue_method=revenue_methods.get(end), cash_method=cash_method,
                                 excess_cash_reason=excess_cash_reason, securities_method=securities_method,
                                 capex_method="tagged" if values["capex"] is not None else None,
                                 sbc_method="tagged" if values["sbc"] is not None else None,
                                 negative=tuple(negative), revenue_doubtful=end in doubtful))
    return rows
