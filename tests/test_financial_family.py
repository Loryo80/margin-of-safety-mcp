"""REGISTER 0.1.23, S31 : famille d'une financiere et avertissement propre a la famille."""
from __future__ import annotations

from datetime import date

import pytest

from value_machine.quant import financial_family as ff
from value_machine.quant import parser_xbrl as px

END, FILED, ACC = "2025-12-31", "2026-02-13", "0000000001-26-000001"


def cf_with(*tags: str, filed: str = FILED, accession: str = ACC, extra=()):
    """companyfacts synthetique : ``Assets`` (instant, 10-K) et chaque tag donne, tous dans le meme depot."""
    def entry(val, f=filed, a=accession):
        return {"val": val, "end": END, "filed": f, "form": "10-K", "accn": a, "fy": 2025, "fp": "FY"}
    facts = {"Assets": {"units": {"USD": [entry(1.0)]}}}
    for t in tags:
        facts[t] = {"units": {"USD": [entry(5.0)]}}
    for t, f, a in extra:
        facts[t] = {"units": {"USD": [entry(5.0, f, a)]}}
    return px.load_company_facts({"cik": 1, "entityName": "X", "facts": {"us-gaap": facts}})


@pytest.mark.parametrize("sic, tags, expected", [
    (None, ("NetAssetValuePerShare",), "bdc"),                       # SIC vide (ARCC)
    ("6798", (), "reit"),
    ("6022", ("Deposits",), "bank"),
    ("6211", ("InterestIncomeExpenseNet",), "bank"),                 # courtier-banque (GS, SCHW)
    ("6331", ("PremiumsEarnedNet",), "insurer"),
    ("6411", (), "financial_other"),                                 # RYAN
    ("6331", (), "financial_other"),                                 # BRK-B : aucune prime balisee
    ("3571", (), None),
    ("6798", ("NetAssetValuePerShare",), "bdc"),                     # l'ordre : bdc avant reit
    ("6021", ("Deposits", "PremiumsEarnedNet"), "bank"),             # l'ordre : bank avant insurer
    ("3571", ("NetAssetValuePerShare",), "bdc"),                     # une BDC n'a pas besoin d'un SIC financier
    ("3571", ("Deposits",), None),                                   # un tag de banque hors SIC financier ne suffit pas
])
def test_detect_family(sic, tags, expected):
    assert ff.detect_family(cf_with(*tags), sic, as_of=None) == expected


def test_detection_reads_the_latest_annual_filing_only():
    old = cf_with(extra=[("Deposits", "2024-02-13", "0000000001-25-000001")])
    # le depot le plus recent (ACC) ne porte pas Deposits : une banque d'un depot ancien ne compte pas
    assert ff.detect_family(old, "6021", as_of=None) == "financial_other"


def test_detection_ignores_filings_after_as_of():
    cf = cf_with("Deposits")
    assert ff.detect_family(cf, "6021", as_of=date(2026, 2, 13)) == "bank"
    # avant le depot, aucun 10-K connu : pas de lecture des tags, le SIC financier seul donne `financial_other`
    assert ff.detect_family(cf, "6021", as_of=date(2026, 2, 12)) == "financial_other"


def test_unreadable_sic_without_nav_is_not_a_family():
    assert ff.detect_family(cf_with(), "n/a", as_of=None) is None
    assert ff.detect_family(cf_with(), None, as_of=None) is None


@pytest.mark.parametrize("family, expected", [
    ("bank", ["financial_bank"]), ("insurer", ["financial_insurer"]), ("reit", ["financial_reit"]),
    ("bdc", ["financial_bdc"]), ("financial_other", ["financial_other"]), (None, []),
])
def test_family_warning(family, expected):
    assert ff.family_warning(family) == expected


@pytest.mark.parametrize("sector, family, expected", [
    (["financial_sector_out_of_model"], "bank", ["financial_bank"]),
    (["sector_unknown"], "bdc", ["financial_bdc"]),                  # une BDC reconnue ne leve plus sector_unknown
    ([], "bdc", ["financial_bdc"]),                                  # BDC avec un SIC non financier
    (["sector_unknown"], None, ["sector_unknown"]),                  # sans famille, rien ne change
    ([], None, []),
    (["financial_sector_out_of_model"], None, ["financial_sector_out_of_model"]),
])
def test_family_sector_warnings(sector, family, expected):
    assert ff.family_sector_warnings(sector, family) == expected


def test_detection_uses_the_current_year_of_the_latest_filing_not_its_comparative():
    """Un 10-K porte aussi l'exercice precedent en comparatif : la famille se lit a la fin d'exercice la plus recente."""
    def e(val, end):
        return {"val": val, "end": end, "filed": FILED, "form": "10-K", "accn": ACC, "fy": 2025, "fp": "FY"}
    facts = {"Assets": {"units": {"USD": [e(1.0, "2024-12-31"), e(1.0, END)]}},      # le comparatif d'abord
             "Deposits": {"units": {"USD": [e(5.0, END)]}}}
    cf = px.load_company_facts({"cik": 1, "entityName": "X", "facts": {"us-gaap": facts}})
    assert ff.detect_family(cf, "6021", as_of=None) == "bank"


# ------------------------------------------------------------------ tache 3 : chiffres d'une banque (S31.5, S31.12)

E0, E1 = date(2025, 12, 31), date(2024, 12, 31)


def mk(*items):
    """companyfacts de test : items (tag, valeur, fin[, debut[, unite]]) tous dans le depot ACC (10-K)."""
    facts: dict = {}
    for it in items:
        tag, val, end, *rest = it
        start = rest[0] if rest else None
        unit = rest[1] if len(rest) > 1 else "USD"
        e = {"val": val, "end": end, "filed": FILED, "form": "10-K", "accn": ACC, "fy": 2025, "fp": "FY"}
        if start:
            e["start"] = start
        facts.setdefault(tag, {"units": {}})["units"].setdefault(unit, []).append(e)
    return px.load_company_facts({"cik": 1, "entityName": "X", "facts": {"us-gaap": facts}})


YEAR = "2025-01-01"
ASSETS = [("Assets", 1.0, "2025-12-31"), ("Assets", 1.0, "2024-12-31")]
BASE_BANK = [("StockholdersEquity", 100.0, "2025-12-31"), ("PreferredStockValue", 10.0, "2025-12-31"),
             ("Goodwill", 20.0, "2025-12-31"), ("IntangibleAssetsNetExcludingGoodwill", 5.0, "2025-12-31"),
             ("AccumulatedOtherComprehensiveIncomeLossNetOfTax", -15.0, "2025-12-31"),
             ("CommonStockSharesOutstanding", 10.0, "2025-12-31", None, "shares")]
PRIOR_BANK = [("StockholdersEquity", 90.0, "2024-12-31"), ("PreferredStockValue", 10.0, "2024-12-31"),
              ("Goodwill", 20.0, "2024-12-31"), ("IntangibleAssetsNetExcludingGoodwill", 5.0, "2024-12-31")]
INCOME = [("NetIncomeLossAvailableToCommonStockholdersBasic", 12.0, "2025-12-31", YEAR),
          ("InterestIncomeExpenseNet", 70.0, "2025-12-31", YEAR), ("NoninterestIncome", 30.0, "2025-12-31", YEAR),
          ("NoninterestExpense", 60.0, "2025-12-31", YEAR), ("ProvisionForLoanLeaseAndOtherLosses", 4.0, "2025-12-31", YEAR)]


def bank(items, absent=None, prior=E1):
    return ff.bank_figures(mk(*items), E0, ACC, prior, absent or {})


def test_tce_subtracts_preferred_goodwill_and_intangibles():
    f = bank(BASE_BANK)
    assert (f["tce"].value, f["tce"].reason) == (65.0, None)
    assert f["preferred"].tags == ("PreferredStockValue",)


def test_the_preferred_chain_reads_the_jpm_style_tag():
    items = [i for i in BASE_BANK if i[0] != "PreferredStockValue"] + \
        [("PreferredStockIncludingAdditionalPaidInCapitalNetOfDiscount", 10.0, "2025-12-31")]
    assert bank(items)["tce"].value == 65.0


def test_a_proven_absent_preferred_counts_as_zero():
    items = [i for i in BASE_BANK if i[0] != "PreferredStockValue"]
    f = bank(items, {"preferred": True})
    assert f["tce"].value == 75.0 and f["preferred"].value == 0.0


@pytest.mark.parametrize("absent, reason", [({}, "preferred_unknown"), ({"preferred": None}, "preferred_unknown"),
                                             ({"preferred": False}, "preferred_unrecognized")])
def test_an_unproven_preferred_is_never_read_as_zero(absent, reason):
    items = [i for i in BASE_BANK if i[0] != "PreferredStockValue"]
    f = bank(items, absent)
    assert f["tce"].value is None and f["tce"].reason == reason
    assert f["rotce"].value is None and f["tbv_per_share"].value is None


def test_tce_ex_aoci_removes_the_accumulated_loss():
    assert bank(BASE_BANK)["tce_ex_aoci"].value == 80.0                       # 65 - (-15)


def test_a_missing_aoci_leaves_only_the_ex_aoci_figure_null():
    f = bank([i for i in BASE_BANK if "AccumulatedOther" not in i[0]])
    assert f["tce"].value == 65.0 and f["tce_ex_aoci"].reason == "aoci_not_reported"


def test_a_conflict_on_a_component_nulls_the_tce_with_that_reason():
    f = bank(BASE_BANK + [("Goodwill", 21.0, "2025-12-31")])
    assert f["tce"].value is None and f["tce"].reason == "tag_conflict"


def test_a_missing_equity_is_not_reported():
    f = bank([i for i in BASE_BANK if i[0] != "StockholdersEquity"])
    assert f["tce"].value is None and f["tce"].reason == "not_reported"


def test_rotce_uses_the_average_of_opening_and_closing_tce():
    f = bank(BASE_BANK + PRIOR_BANK + INCOME)                                    # tce 65 et 55, resultat 12
    assert f["rotce"].value == pytest.approx(12.0 / 60.0)
    assert f["rotce_ex_aoci"].reason == "aoci_not_reported"                      # pas d'AOCI d'ouverture dans ce jeu


def test_rotce_ex_aoci_needs_the_opening_aoci_too():
    prior = PRIOR_BANK + [("AccumulatedOtherComprehensiveIncomeLossNetOfTax", -5.0, "2024-12-31")]
    f = bank(BASE_BANK + prior + INCOME)
    assert f["rotce_ex_aoci"].value == pytest.approx(12.0 / ((80.0 + 60.0) / 2))


def test_rotce_without_an_opening_year_is_missing_prior_year():
    f = bank(BASE_BANK + INCOME, prior=None)
    assert f["tce"].value == 65.0 and f["rotce"].reason == "missing_prior_year"


def test_rotce_without_opening_balance_facts_takes_the_reason_of_the_missing_term():
    f = bank(BASE_BANK + INCOME)                       # prior_end donne, aucun fait a cette date : l'equite d'ouverture manque (S31.12.3)
    assert f["tce"].value == 65.0 and f["rotce"].value is None and f["rotce"].reason == "not_reported"


def test_a_non_positive_tce_gives_no_ratio():
    items = [("StockholdersEquity", 10.0, "2025-12-31"), ("PreferredStockValue", 0.0, "2025-12-31"),
             ("Goodwill", 20.0, "2025-12-31"), ("IntangibleAssetsNetExcludingGoodwill", 0.0, "2025-12-31"),
             ("CommonStockSharesOutstanding", 10.0, "2025-12-31", None, "shares")]
    f = bank(items + PRIOR_BANK + INCOME)
    assert f["tce"].value == -10.0
    assert f["rotce"].reason == "non_positive_tce" and f["tbv_per_share"].reason == "non_positive_tce"


def test_tbv_per_share_divides_by_common_shares_outstanding():
    assert bank(BASE_BANK)["tbv_per_share"].value == 6.5
    f = bank([i for i in BASE_BANK if i[0] != "CommonStockSharesOutstanding"])
    assert f["tbv_per_share"].value is None and f["tbv_per_share"].reason == "not_reported"


def test_efficiency_ratio_and_provision():
    f = bank(BASE_BANK + INCOME)
    assert f["efficiency_ratio"].value == pytest.approx(0.6)                     # 60 / (70 + 30)
    assert f["provision_for_credit_losses"].value == 4.0
    assert f["net_interest_income"].value == 70.0


def test_efficiency_needs_every_term_and_a_positive_denominator():
    f = bank(BASE_BANK + [i for i in INCOME if i[0] != "NoninterestIncome"])
    assert f["efficiency_ratio"].value is None and f["efficiency_ratio"].reason == "not_reported"
    neg = [("InterestIncomeExpenseNet", -50.0, "2025-12-31", YEAR), ("NoninterestIncome", 30.0, "2025-12-31", YEAR),
           ("NoninterestExpense", 60.0, "2025-12-31", YEAR)]
    assert bank(BASE_BANK + neg)["efficiency_ratio"].reason == "non_positive_denominator"


def test_the_provision_chain_falls_back_to_the_second_tag_and_may_be_absent():
    other = [("ProvisionForLoanLossesExpensed", 7.0, "2025-12-31", YEAR)]
    assert bank(BASE_BANK + other)["provision_for_credit_losses"].value == 7.0
    assert bank(BASE_BANK)["provision_for_credit_losses"].reason == "not_reported"


def test_cet1_is_never_computed():
    f = bank(BASE_BANK + INCOME)["cet1_ratio"]
    assert f.value is None and f.reason == "not_in_xbrl_facts"


# --- preuve d'absence dans le document XBRL (S31.4, S31.12.1)

def inst(name, value, end=E0, *, start=None, unit="USD", dims=(), taxonomy="us-gaap"):
    from value_machine.providers.sec_edgar.instance import InstanceFact
    return InstanceFact(name, taxonomy, value, unit, start, end, dims)


@pytest.mark.parametrize("facts, expected", [
    ([], True),
    ([inst("PreferredStockSharesIssued", 5.0, unit="shares")], True),                   # nombre d'actions : pas une valeur
    ([inst("PreferredStockValue", 0.0)], True),                                          # zero : rien
    ([inst("PreferredStockValue", 9.0)], False),
    ([inst("PreferredStockValue", 9.0, E1)], False),                                     # l'ouverture compte aussi
    ([inst("PreferredStockValue", 9.0, date(2023, 12, 31))], True),                      # une autre date : non
    ([inst("PreferredStockValue", 9.0, dims=(("us-gaap:StatementClassOfStockAxis", "x:AMember"),))], True),
    ([inst("PreferredStockDividendsAndOtherAdjustments", 9.0, start=date(2025, 1, 1))], True),   # flux : pas un poste du bilan
    ([inst("Goodwill", 9.0)], True),                                                     # un autre prefixe
    ([inst("PreferredStockCarryingValue", 9.0, taxonomy="krny")], False),                # concept d'extension : compte (S31.4, revue finale)
])
def test_absent_in_instance_for_a_balance_sheet_item(facts, expected):
    assert ff.absent_in_instance(facts, "PreferredStock", (E0, E1), flow=False) is expected


@pytest.mark.parametrize("facts, expected", [
    ([inst("GainLossOnSaleOfProperties", 9.0, start=date(2025, 1, 1))], False),
    ([inst("GainLossOnSaleOfProperties", 9.0)], True),                                   # un fait instantane n'est pas un flux
    ([inst("GainLossOnSaleOfProperties", 9.0, start=date(2025, 10, 1))], True),          # trimestre : pas annuel
    ([inst("GainLossOnSaleOfProperties", 0.0, start=date(2025, 1, 1))], True),
])
def test_absent_in_instance_for_an_income_statement_item(facts, expected):
    assert ff.absent_in_instance(facts, "GainLoss", (E0, E1), flow=True) is expected


def test_a_tce_of_exactly_zero_gives_no_ratio():
    items = [("StockholdersEquity", 20.0, "2025-12-31"), ("PreferredStockValue", 0.0, "2025-12-31"),
             ("Goodwill", 20.0, "2025-12-31"), ("IntangibleAssetsNetExcludingGoodwill", 0.0, "2025-12-31"),
             ("CommonStockSharesOutstanding", 10.0, "2025-12-31", None, "shares")]
    f = bank(items + PRIOR_BANK + INCOME)
    assert f["tce"].value == 0.0
    assert f["rotce"].reason == "non_positive_tce" and f["tbv_per_share"].reason == "non_positive_tce"


def test_an_opening_tce_of_exactly_zero_gives_no_rotce():
    prior = [("StockholdersEquity", 20.0, "2024-12-31"), ("PreferredStockValue", 0.0, "2024-12-31"),
             ("Goodwill", 20.0, "2024-12-31"), ("IntangibleAssetsNetExcludingGoodwill", 0.0, "2024-12-31")]
    assert bank(BASE_BANK + prior + INCOME)["rotce"].reason == "non_positive_tce"


def test_efficiency_with_zero_revenue_has_no_ratio():
    zero = [("InterestIncomeExpenseNet", 0.0, "2025-12-31", YEAR), ("NoninterestIncome", 0.0, "2025-12-31", YEAR),
            ("NoninterestExpense", 60.0, "2025-12-31", YEAR)]
    assert bank(BASE_BANK + zero)["efficiency_ratio"].reason == "non_positive_denominator"


# ------------------------------------------------------------------ tache 4 : assureur, REIT, BDC (S31.6 a S31.8)

BASE_INSURER = [("StockholdersEquity", 100.0, "2025-12-31"), ("StockholdersEquity", 90.0, "2024-12-31"),
                ("AccumulatedOtherComprehensiveIncomeLossNetOfTax", -10.0, "2025-12-31"),
                ("AccumulatedOtherComprehensiveIncomeLossNetOfTax", -20.0, "2024-12-31"),
                ("NetIncomeLossAvailableToCommonStockholdersBasic", 12.0, "2025-12-31", YEAR),
                ("PremiumsEarnedNet", 100.0, "2025-12-31", YEAR),
                ("PolicyholderBenefitsAndClaimsIncurredNet", 62.0, "2025-12-31", YEAR)]


def insurer(items, prior=E1):
    return ff.insurer_figures(mk(*items), E0, ACC, prior, {})


def test_insurer_equity_with_and_without_aoci_are_both_rendered():
    f = insurer(BASE_INSURER)
    assert f["equity"].value == 100.0 and f["equity_ex_aoci"].value == 110.0         # 100 - (-10)


def test_insurer_roe_uses_the_average_equity_with_and_without_aoci():
    f = insurer(BASE_INSURER)
    assert f["roe"].value == pytest.approx(12.0 / 95.0)                              # (100 + 90) / 2
    assert f["roe_ex_aoci"].value == pytest.approx(12.0 / ((110.0 + 110.0) / 2))     # ouverture 90 - (-20) = 110


def test_insurer_without_an_opening_year_has_only_the_levels():
    f = insurer(BASE_INSURER, prior=None)
    assert f["equity"].value == 100.0 and f["roe"].reason == "missing_prior_year"


def test_insurer_losses_to_premiums():
    f = insurer(BASE_INSURER)
    assert f["losses_to_premiums"].value == pytest.approx(0.62)
    assert f["premiums_earned"].value == 100.0


def test_insurer_losses_to_premiums_needs_positive_premiums_and_both_terms():
    zero = [i for i in BASE_INSURER if i[0] != "PremiumsEarnedNet"] + [("PremiumsEarnedNet", 0.0, "2025-12-31", YEAR)]
    assert insurer(zero)["losses_to_premiums"].reason == "non_positive_denominator"
    none = [i for i in BASE_INSURER if i[0] != "PolicyholderBenefitsAndClaimsIncurredNet"]
    assert insurer(none)["losses_to_premiums"].reason == "not_reported"


def test_insurer_never_invents_the_combined_ratio_or_embedded_value():
    f = insurer(BASE_INSURER)
    assert (f["combined_ratio"].value, f["combined_ratio"].reason) == (None, "not_in_xbrl_facts")
    assert (f["embedded_value"].value, f["embedded_value"].reason) == (None, "not_computable_from_xbrl")


def test_a_non_positive_insurer_equity_gives_no_roe():
    neg = [i for i in BASE_INSURER if not (i[0] == "StockholdersEquity" and i[2] == "2025-12-31")] + \
        [("StockholdersEquity", 0.0, "2025-12-31")]
    assert insurer(neg)["roe"].reason == "non_positive_equity"


BASE_REIT = [("NetIncomeLossAvailableToCommonStockholdersBasic", 50.0, "2025-12-31", YEAR),
             ("DepreciationDepletionAndAmortization", 40.0, "2025-12-31", YEAR),
             ("GainLossOnSaleOfProperties", 10.0, "2025-12-31", YEAR),
             ("ImpairmentOfRealEstate", 5.0, "2025-12-31", YEAR),
             ("WeightedAverageNumberOfDilutedSharesOutstanding", 10.0, "2025-12-31", YEAR, "shares"),
             ("CommonStockDividendsPerShareDeclared", 3.2, "2025-12-31", YEAR, "USD/shares")]


def reit(items, absent=None):
    return ff.reit_figures(mk(*items), E0, ACC, E1, absent or {})


def test_ffo_follows_the_nareit_definition():
    f = reit(BASE_REIT)
    assert f["ffo"].value == 85.0                                                    # 50 + 40 - 10 + 5
    assert f["ffo_per_share"].value == 8.5


def test_the_depreciation_chain_falls_back_to_the_second_tag():
    items = [("DepreciationAndAmortization", 40.0, "2025-12-31", YEAR) if i[0] == "DepreciationDepletionAndAmortization" else i
             for i in BASE_REIT]
    assert reit(items)["ffo"].value == 85.0


def test_ffo_is_null_when_a_component_is_missing_and_not_proven_absent():
    items = [i for i in BASE_REIT if i[0] != "GainLossOnSaleOfProperties"]
    f = reit(items)
    assert f["ffo"].value is None and f["ffo"].reason == "ffo_component_missing"
    assert f["ffo_per_share"].value is None
    assert f["gain_on_sale"].reason == "gain_on_sale_unknown"


def test_ffo_counts_a_proven_absent_gain_as_zero():
    items = [i for i in BASE_REIT if i[0] != "GainLossOnSaleOfProperties"]
    assert reit(items, {"gain_on_sale": True})["ffo"].value == 95.0                  # 50 + 40 - 0 + 5


def test_ffo_with_a_conflict_or_missing_net_income_keeps_that_reason():
    assert reit(BASE_REIT + [("ImpairmentOfRealEstate", 6.0, "2025-12-31", YEAR)])["ffo"].reason == "tag_conflict"
    no_ni = [i for i in BASE_REIT if "NetIncome" not in i[0]]
    assert reit(no_ni)["ffo"].reason == "not_reported"


def test_ffo_per_share_needs_positive_diluted_shares():
    zero = [i for i in BASE_REIT if "Diluted" not in i[0]] + \
        [("WeightedAverageNumberOfDilutedSharesOutstanding", 0.0, "2025-12-31", YEAR, "shares")]
    assert reit(zero)["ffo_per_share"].reason == "non_positive_denominator"


def test_reit_dividend_per_share_prefers_declared_then_paid():
    f = reit(BASE_REIT)["dividends_per_share"]
    assert (f.value, f.method) == (3.2, "declared")
    paid = [("CommonStockDividendsPerShareCashPaid", 3.0, "2025-12-31", YEAR, "USD/shares") if "Declared" in i[0] else i
            for i in BASE_REIT]
    f = reit(paid)["dividends_per_share"]
    assert (f.value, f.method) == (3.0, "paid")


def test_reit_never_invents_affo_or_nav():
    f = reit(BASE_REIT)
    assert f["affo"].reason == "not_standardized" and f["nav"].reason == "not_computable_from_xbrl"


def test_bdc_figures():
    items = [("NetAssetValuePerShare", 19.5, "2025-12-31", None, "USD/shares"),
             ("NetInvestmentIncome", 1200.0, "2025-12-31", YEAR)]
    f = ff.bdc_figures(mk(*items), E0, ACC, E1, {})
    assert f["nav_per_share"].value == 19.5 and f["net_investment_income"].value == 1200.0
    f = ff.bdc_figures(mk(items[0]), E0, ACC, E1, {})
    assert f["net_investment_income"].reason == "not_reported"


def test_family_figures_dispatches_by_family():
    cf = mk(*BASE_BANK)
    assert set(ff.family_figures("bank", cf, E0, ACC, E1, {})) == set(ff.bank_figures(cf, E0, ACC, E1, {}))
    assert "losses_to_premiums" in ff.family_figures("insurer", cf, E0, ACC, E1, {})
    assert "ffo" in ff.family_figures("reit", cf, E0, ACC, E1, {})
    assert "nav_per_share" in ff.family_figures("bdc", cf, E0, ACC, E1, {})
    assert ff.family_figures("financial_other", cf, E0, ACC, E1, {}) is None
    assert ff.family_figures(None, cf, E0, ACC, E1, {}) is None





def test_family_validation_is_frozen_by_the_s3110_measurement():
    """REGISTER S31.10 (2026-12-12) : insurer 15/15 ; bank 18/32, reit 3/6, bdc 3/6 sous 80 % ; ne change pas sans nouvelle mesure."""
    assert ff.FAMILY_VALIDATED == {"bank": False, "insurer": True, "reit": False, "bdc": False}


def test_prior_year_end_is_the_comparative_of_the_same_filing():
    cf = mk(*ASSETS, ("Assets", 1.0, "2023-12-31"))
    assert ff.prior_year_end(cf, ACC, E0) == E1                                      # le plus proche, a un an


def test_prior_year_end_is_none_without_a_comparative_a_year_back():
    assert ff.prior_year_end(mk(("Assets", 1.0, "2025-12-31")), ACC, E0) is None
    assert ff.prior_year_end(mk(("Assets", 1.0, "2025-12-31"), ("Assets", 1.0, "2022-12-31")), ACC, E0) is None   # 3 ans : pas l'ouverture
    assert ff.prior_year_end(mk(*ASSETS), "other-accession", E0) is None


# ------------------------------------------------------------------ S53.5 P5: a bank filed under a non-financial SIC code

BOTH = ("Deposits", "InterestIncomeExpenseNet")


def test_bank_outside_the_financial_sic_codes():
    assert ff.detect_family(cf_with(*BOTH), "7389", as_of=None) == "bank"          # CASS


@pytest.mark.parametrize("tag", BOTH)
def test_one_bank_tag_outside_the_financial_sic_codes_is_not_enough(tag):
    assert ff.detect_family(cf_with(tag), "7389", as_of=None) is None


def test_bank_tags_only_in_an_older_10_k_do_not_count():
    old = cf_with(extra=[(t, "2024-02-13", "0000000001-25-000001") for t in BOTH])
    assert ff.detect_family(old, "7389", as_of=None) is None


def test_bank_tags_without_any_sic():
    assert ff.detect_family(cf_with(*BOTH), None, as_of=None) == "bank"
    assert ff.detect_family(cf_with(*BOTH), "n/a", as_of=None) == "bank"


def test_financial_sic_results_unchanged_by_p5():
    assert ff.detect_family(cf_with("Deposits"), "6022", as_of=None) == "bank"
    assert ff.detect_family(cf_with(*BOTH), "6798", as_of=None) == "reit"
    assert ff.detect_family(cf_with("PremiumsEarnedNet"), "6311", as_of=None) == "insurer"
    assert ff.detect_family(cf_with(), "6311", as_of=None) == "financial_other"
