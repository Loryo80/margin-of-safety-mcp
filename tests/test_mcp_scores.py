"""Scores Piotroski F, Altman Z'' et Altman Z (REGISTER "Serveur MCP 0.1.8") de bout en bout, hors reseau.

Emetteurs reels charges par la fabrique issuer_offline : msft_companyfacts.json.gz,
msft_filings.json, nvda_companyfacts.json.gz, nvda_filings.json, keys_companyfacts.json.gz,
keys_filings.json, jpm_companyfacts.json.gz, jpm_filings.json (SIC 6021 lu dans ce fichier :
emetteur financier). Les valeurs MSFT epinglees sont recalculees a la main depuis les faits
annuels us-gaap bruts de msft_companyfacts.json.gz (premier depot 10-K de chaque exercice),
sans passer par le module des scores.
"""
import json
from datetime import date

import pytest
from mcp_helpers import call

from value_machine import pipeline
from value_machine.mcp.serialize import MAX_RESPONSE_CHARS, json_text
from value_machine.mcp.tools_numbers import BLOCKS
from value_machine.providers.fred import service as fred
from value_machine.providers.prices import alpaca

SCORES_KEYS = {"piotroski_reference_low_max", "piotroski_reference_high_min",
               "altman_z2_reference_lower", "altman_z2_reference_upper", "reason", "years",
               # 0.1.9 : repere Beneish, ajout seul
               "beneish_reference",
               "detail"}                          # 0.1.14 : "summary" ou "full"
YEAR_KEYS = {"fiscal_year_end", "piotroski", "altman_z2", "beneish"}  # beneish : 0.1.9
PIOTROSKI_KEYS = {"score", "reason", "components_known", "criteria"}
CRITERIA = ("roa_positive", "cfo_positive", "roa_up", "accrual", "leverage_down",
            "current_ratio_up", "no_dilution", "gross_margin_up", "asset_turnover_up")
CRITERION_KEYS = {"point", "reason", "value", "prior_value"}
Z2_KEYS = {"score", "reason", "x1", "x2", "x3", "x4"}
ALTMAN_Z_KEYS = {"fiscal_year_end", "basis", "score", "reason", "x1", "x2", "x3", "x4", "x5",
                 "reference_lower", "reference_upper"}
# Mots de classement interdits dans les blocs nouveaux (REGISTER 0.1.8, point 9)
JUDGEMENT_WORDS = ("zone", "safe", "grey", "gray", "distress", "strong", "weak", "good", "bad",
                   "buy", "sell", "healthy", "risky", "bankrupt", "pass", "fail")

# Cles des lignes concises avant 0.1.8 (0.1.7 compris) et ajouts du 0.1.8
OLD_CONCISE_ROW_KEYS = {"fiscal_year_end", "original_filing_date", "debt_components", "debt_method",
                        "revenue", "ebit", "tax_rate_normalized", "nopat", "net_income", "ocf",
                        "capex", "sbc", "equity", "debt", "excess_cash",
                        "diluted_shares_latest_basis", "dividends_paid", "dividends_paid_reason",
                        "buybacks", "buybacks_reason"}
SCORE_ROW_KEYS = {"total_assets", "total_assets_reason", "retained_earnings",
                  "retained_earnings_reason", "gross_profit", "gross_profit_reason"}
DETAILED_ROW_KEYS = {"interest_expense_reason", "ppe_method", "fiscal_year_end", "values", "sources", "shares", "split_factor", "debt",
                     "original", "ebit_method", "zero_from_instance", "net_income_method",
                     "liabilities_method", "eps_split_factor", "conflicts", "dividends_paid_reason",
                     "buybacks_reason", "gross_profit_method", "total_assets_reason",
                     "retained_earnings_reason", "gross_profit_reason",
                     # 0.1.9 : methodes des replis Beneish (dataclass FinancialYear) et raisons
                     # des entrees Beneish, ajout seul
                     "depreciation_method", "sga_method", "receivables_method", "receivables_reason", "ppe_net_reason",
                     "depreciation_reason", "sga_reason",
                     # 0.1.13 : methodes du CA et de la tresorerie, raison de excess_cash, ajout seul
                     "revenue_method", "cash_method", "excess_cash_reason", "revenue_doubtful",
                     "securities_method", "securities_lines", "securities_note",                 # 0.1.15
                     "capex_method", "capex_note", "capex_lines", "capex_reason", "debt_reason", "debt_note", "debt_leases_inside", "capex_zero_proven",    # 0.1.18, 0.1.19
                     "ebit_reason", "nopat_reason", "net_income_reason", "ocf_reason", "sbc_reason", "equity_reason", "diluted_shares_latest_basis_reason",                       # 0.1.19
                     "eps_split_factor_reason",                                  # 0.1.31 (S42.2.4)
                     "sbc_method", "sbc_lines"}                                  # 0.1.31 (S43.2)
SCORE_REASON_KEYS = ("total_assets_reason", "retained_earnings_reason", "gross_profit_reason")
FINANCIALS_TOP_KEYS = {"ticker", "name", "cik", "buffett", "flags", "rows", "source", "history_note",
                       "latest_10q", "latest_10q_reason", "quarterly", "capital_allocation",
                       "trends", "warnings", "years_requested", "years_returned"}
VALUATION_TOP_KEYS = {"ticker", "name", "cik", "t", "price_day", "price_lag_days", "debt_latest_10q", "oe0_vs_fcf_after_sbc", "raw_close", "shares",
                      "shares_filed", "shares_basis", "cover_shares", "cover_shares_filed", "cover_shares_basis",
                      "split_factor", "listing_basis",                                     # S46.5 (0.1.32)
                      "implied_price", "market_cap", "market_cap_reason", "market_cap_hint",
                      "market_cap_source", "rf", "rf_rule", "rf_floor_applied", "dgs10", "epv",
                      "oe0", "epv_detail", "oe0_detail", "epv_latest_10q_balance", "assumptions", "inputs", "ttm_check", "history_note", "latest_10q", "latest_10q_reason", "graham",
                      "capital_return", "oe_yield", "implied_growth", "margin_of_safety",
                      "margin_of_safety_reason", "warnings", "disclaimer"}

# ---------------------------------------------------------------- MSFT FY2026, calcul a la main
# Faits bruts (USD, millions), premier 10-K de chaque exercice :
#   FY2024 (10-K 0000950170-24-087843) : Assets 512 163 ; NetIncomeLoss 88 136.
#   FY2025 (10-K 0000950170-25-100235) : Assets 619 003 ; NetIncomeLoss 101 832 ;
#     NetCashProvidedByUsedInOperatingActivities 136 162 ; AssetsCurrent 191 131 ;
#     LiabilitiesCurrent 141 218 ; GrossProfit 193 893 ;
#     RevenueFromContractWithCustomerExcludingAssessedTax 281 724 ;
#     WeightedAverageNumberOfDilutedSharesOutstanding 7 465 (M actions) ;
#     dette = LongTermDebtNoncurrent 40 152 + LongTermDebtCurrent 2 999
#             + FinanceLeaseLiability 46 172 + CommercialPaper 0 = 89 323.
#   FY2026 (10-K 0001193125-26-323660) : Assets 758 376 ; NetIncomeLoss 133 749 ;
#     OCF 182 935 ; AssetsCurrent 207 710 ; LiabilitiesCurrent 168 825 ; GrossProfit 225 465 ;
#     CA 331 839 ; actions diluees 7 453 ; Liabilities 315 989 ; StockholdersEquity 442 387 ;
#     RetainedEarningsAccumulatedDeficit 328 265 ; OperatingIncomeLoss 155 237 ;
#     dette = 31 067 + 9 227 + 66 594 (+ papier commercial non tague : 0) = 106 888.
# Criteres (t = FY2026, actif d'ouverture A(t-1)) :
#   1 ROA(t) = 133 749 / 619 003 = 0.216072 > 0                                  -> 1
#   2 CFO(t) = 182 935 / 619 003 = 0.295532 > 0                                  -> 1
#   3 ROA(t-1) = 101 832 / 512 163 = 0.198827 ; 0.216072 > 0.198827             -> 1
#   4 CFO(t) 0.295532 > ROA(t) 0.216072                                          -> 1
#   5 levier(t) = 106 888 / ((758 376 + 619 003) / 2) = 0.155205 ;
#     levier(t-1) = 89 323 / ((619 003 + 512 163) / 2) = 0.157931 ; baisse       -> 1
#   6 CR(t) = 207 710 / 168 825 = 1.230327 ; CR(t-1) = 191 131 / 141 218 = 1.353446 -> 0
#   7 actions 7 453 <= 7 465                                                     -> 1
#   8 marge brute 225 465 / 331 839 = 0.679441 ; 193 893 / 281 724 = 0.688237   -> 0
#   9 rotation 331 839 / 619 003 = 0.536086 ; 281 724 / 512 163 = 0.550067       -> 0
#   F = 1+1+1+1+1+0+1+0+0 = 6
# Altman Z'' FY2026 : x1 = (207 710 - 168 825) / 758 376 = 0.051274 ;
#   x2 = 328 265 / 758 376 = 0.432853 ; x3 = 155 237 / 758 376 = 0.204697 ;
#   x4 = 442 387 / 315 989 = 1.400008 ;
#   Z'' = 6.56 x1 + 3.26 x2 + 6.72 x3 + 1.05 x4 = 4.593026
MSFT_POINTS_2026 = {"roa_positive": 1, "cfo_positive": 1, "roa_up": 1, "accrual": 1,
                    "leverage_down": 1, "current_ratio_up": 0, "no_dilution": 1,
                    "gross_margin_up": 0, "asset_turnover_up": 0}
MSFT_F_2026 = 6
A24, A25, A26 = 512_163, 619_003, 758_376
X1 = (207_710 - 168_825) / A26
X2 = 328_265 / A26
X3 = 155_237 / A26
X4 = 442_387 / 315_989
MSFT_Z2_2026 = 4.593026
MSFT_LIABILITIES_2026 = 315_989_000_000
MSFT_REVENUE_2026 = 331_839_000_000
MSFT_ASSETS_2026 = 758_376_000_000


@pytest.fixture(autouse=True)
def dgs10(monkeypatch):
    async def obs(series, t):
        return (4.0, date(2026, 1, 2))
    monkeypatch.setattr(fred, "observation_before", obs)


@pytest.fixture
def no_price_keys(monkeypatch):
    for n in ("ALPACA_API_KEY", "ALPACA_SECRET_KEY"):
        monkeypatch.delenv(n, raising=False)

    async def no_keys(*a, **k):
        raise alpaca.PriceAuthError("ALPACA_API_KEY / ALPACA_SECRET_KEY are not set")
    monkeypatch.setattr(alpaca, "fetch_bars", no_keys)


async def _tool(name, args):
    """Ces tests verifient le bloc ``scores`` complet : tous les blocs sont demandes, donc le detail
    (0.1.14 : la reponse par defaut n'en donne qu'un resume, voir test_mcp_sections.py)."""
    if name == "vm_financials":
        args = {**args, "sections": list(BLOCKS)}
    r = await call(name, args)
    assert not r.is_error, r.content[0].text
    s = dict(r.structured_content)
    assert s.pop("sections_omitted", []) == []
    return s


def _year(scores, end):
    return next(y for y in scores["years"] if y["fiscal_year_end"] == end)


# ------------------------------------------------------------------ MSFT

async def test_msft_pinned_piotroski_and_z2(issuer_offline):
    issuer_offline("MSFT")
    f = await _tool("vm_financials", {"ticker": "MSFT"})
    s = f["scores"]
    assert s["reason"] is None
    assert [y["fiscal_year_end"] for y in s["years"]] == [r["fiscal_year_end"] for r in f["rows"]]
    y = _year(s, "2026-06-30")
    p = y["piotroski"]
    assert {k: p["criteria"][k]["point"] for k in CRITERIA} == MSFT_POINTS_2026
    assert all(p["criteria"][k]["reason"] is None for k in CRITERIA)
    assert p["score"] == MSFT_F_2026 and p["reason"] is None and p["components_known"] == 9
    c = p["criteria"]
    assert c["roa_up"]["value"] == pytest.approx(133_749 / A25)
    assert c["roa_up"]["prior_value"] == pytest.approx(101_832 / A24)
    assert c["leverage_down"]["value"] == pytest.approx(106_888 / ((A26 + A25) / 2))
    assert c["leverage_down"]["prior_value"] == pytest.approx(89_323 / ((A25 + A24) / 2))
    assert c["no_dilution"]["value"] == 7_453_000_000
    assert c["no_dilution"]["prior_value"] == 7_465_000_000
    z = y["altman_z2"]
    assert z["reason"] is None
    assert (z["x1"], z["x2"], z["x3"], z["x4"]) == pytest.approx((X1, X2, X3, X4))
    assert z["score"] == pytest.approx(MSFT_Z2_2026, abs=1e-6)


async def test_first_displayed_year_is_scored_from_history(issuer_offline):
    issuer_offline("MSFT")
    s = (await _tool("vm_financials", {"ticker": "MSFT"}))["scores"]
    first = s["years"][0]
    assert first["fiscal_year_end"] == "2017-06-30"
    p = first["piotroski"]
    # t-1 (FY2016) et t-2 (FY2015) viennent de l'historique, hors fenetre affichee
    assert p["criteria"]["roa_up"]["prior_value"] is not None
    assert p["score"] is not None and p["components_known"] == 9


# ------------------------------------------------------------------ NVDA (dette inconnue)

async def test_nvda_unknown_debt_leaves_score_null(issuer_offline):
    issuer_offline("NVDA")
    f = await _tool("vm_financials", {"ticker": "NVDA"})
    rows = {r["fiscal_year_end"]: r for r in f["rows"]}
    end = "2017-01-29"
    # sans instance XBRL, la dette FY2017 n'est pas reconstituable
    assert rows[end]["debt"] is None and rows[end]["debt_method"] == "unavailable"
    p = _year(f["scores"], end)["piotroski"]
    lev = p["criteria"]["leverage_down"]
    assert lev["point"] is None and lev["reason"] == "missing_input"
    assert all(p["criteria"][k]["point"] is not None for k in CRITERIA if k != "leverage_down")
    assert p["score"] is None and p["reason"] == "incomplete_components"
    assert p["components_known"] == 8


# ------------------------------------------------------------------ KEYS (marge brute de repli)

async def test_keys_gross_profit_fallback_feeds_criterion_8(issuer_offline):
    issuer_offline("KEYS")
    end = "2025-10-31"
    d = await _tool("vm_financials", {"ticker": "KEYS", "response_format": "detailed"})
    row = next(r for r in d["rows"] if r["fiscal_year_end"] == end)
    assert row["gross_profit_method"] == "revenue_minus_cost"
    assert row["values"]["cost_of_revenue"] is not None
    assert row["values"]["gross_profit"] == row["values"]["revenue"] - row["values"]["cost_of_revenue"]
    c = await _tool("vm_financials", {"ticker": "KEYS"})
    crow = next(r for r in c["rows"] if r["fiscal_year_end"] == end)
    assert crow["gross_profit"] == row["values"]["gross_profit"] and crow["gross_profit_reason"] is None
    assert "cost_of_revenue" not in crow and "gross_profit_method" not in crow
    g = _year(c["scores"], end)["piotroski"]["criteria"]["gross_margin_up"]
    assert g["point"] in (0, 1) and g["reason"] is None
    assert g["value"] == pytest.approx(crow["gross_profit"] / crow["revenue"])
    assert d["scores"] == c["scores"]


# ------------------------------------------------------------------ JPM (emetteur financier)

async def test_jpm_financial_issuer_not_scored(issuer_offline):
    meta = issuer_offline("JPM")
    assert meta["sic"] == "6021"            # SIC lu par l'outil via la fixture jpm_filings.json
    for fmt in ("concise", "detailed"):
        f = await _tool("vm_financials", {"ticker": "JPM", "as_of": "2026-11-20",
                                          "response_format": fmt})
        # S31.2 : extrait de 26 tags sans tag de banque (fixture) -> financial_other
        assert "financial_other" in f["warnings"] and "financial_sector_out_of_model" not in f["warnings"]
        s = f["scores"]
        assert set(s) == SCORES_KEYS
        assert s["reason"] == "financial_issuer" and s["years"] == []
    v = await _tool("vm_valuation", {"ticker": "JPM", "as_of": "2026-11-20", "market_cap": 8.0e11})
    z = v["altman_z"]
    assert set(z) == ALTMAN_Z_KEYS
    assert z["reason"] == "financial_issuer" and z["score"] is None
    assert all(z[f"x{i}"] is None for i in range(1, 6))
    assert z["fiscal_year_end"] == "2025-12-31"


async def test_unresolved_profile_still_scored(issuer_offline, monkeypatch):
    """SIC illisible (profil en echec) : pas d'avertissement de secteur, donc scores calcules
    (jamais financial_issuer par defaut), meme pour un emetteur dont le SIC serait financier."""
    from value_machine.providers.sec_edgar import service

    issuer_offline("JPM")

    async def no_profile(ticker):
        raise RuntimeError("profile unavailable")
    monkeypatch.setattr(service, "company_profile", no_profile)
    f = await _tool("vm_financials", {"ticker": "JPM", "as_of": "2026-11-20"})
    assert "financial_sector_out_of_model" not in f["warnings"]
    s = f["scores"]
    assert s["reason"] is None and len(s["years"]) == len(f["rows"]) > 0
    v = await _tool("vm_valuation", {"ticker": "JPM", "as_of": "2026-11-20", "market_cap": 8.0e11})
    assert v["altman_z"]["reason"] != "financial_issuer"


# ------------------------------------------------------------------ point in time

async def test_as_of_scores_use_only_known_filings(issuer_offline):
    issuer_offline("NVDA")
    as_of = "2020-06-30"
    c = await _tool("vm_financials", {"ticker": "NVDA", "as_of": as_of})
    ends = [y["fiscal_year_end"] for y in c["scores"]["years"]]
    assert ends == [r["fiscal_year_end"] for r in c["rows"]] and max(ends) <= as_of
    d = await _tool("vm_financials", {"ticker": "NVDA", "as_of": as_of, "response_format": "detailed"})
    assert d["scores"] == c["scores"]
    for r in d["rows"]:
        for name in ("total_assets", "retained_earnings", "gross_profit"):
            src = r["sources"].get(name)
            assert src is None or src["filed"] <= as_of, (r["fiscal_year_end"], name)
    # FY2020 : la dette n'est connue que par le 10-K suivant (depose en 2021)
    end = "2020-01-26"
    assert c["rows"][-1]["fiscal_year_end"] == end and c["rows"][-1]["debt"] is None
    lev = _year(c["scores"], end)["piotroski"]["criteria"]["leverage_down"]
    assert lev == {"point": None, "reason": "missing_input", "value": None, "prior_value": None}
    full = await _tool("vm_financials", {"ticker": "NVDA"})
    rows = {r["fiscal_year_end"]: r for r in full["rows"]}
    assert rows[end]["debt"] is not None
    later = _year(full["scores"], end)["piotroski"]["criteria"]["leverage_down"]
    a, a0 = rows[end]["total_assets"], rows["2019-01-27"]["total_assets"]
    assert later["value"] == pytest.approx(rows[end]["debt"] / ((a + a0) / 2))


# ------------------------------------------------------------------ vm_valuation : Altman Z

async def test_msft_valuation_altman_z_with_market_cap(issuer_offline):
    issuer_offline("MSFT")
    cap = 3.0e12
    v = await _tool("vm_valuation", {"ticker": "MSFT", "as_of": "2026-07-29", "market_cap": cap})
    z = v["altman_z"]
    assert set(z) == ALTMAN_Z_KEYS
    assert z["fiscal_year_end"] == "2026-06-30" and z["basis"] == "last_fiscal_year"
    assert z["reference_lower"] == 1.81 and z["reference_upper"] == 2.99
    assert z["x4"] == pytest.approx(cap / MSFT_LIABILITIES_2026)
    assert z["x5"] == pytest.approx(MSFT_REVENUE_2026 / MSFT_ASSETS_2026)
    assert (z["x1"], z["x2"], z["x3"]) == pytest.approx((X1, X2, X3))
    expected = 1.2 * X1 + 1.4 * X2 + 3.3 * X3 + 0.6 * (cap / MSFT_LIABILITIES_2026) \
        + 1.0 * (MSFT_REVENUE_2026 / MSFT_ASSETS_2026)
    assert z["reason"] is None and z["score"] == pytest.approx(expected)


async def test_altman_z_without_market_cap_carries_its_reason(issuer_offline, no_price_keys):
    issuer_offline("MSFT")
    v = await _tool("vm_valuation", {"ticker": "MSFT", "as_of": "2026-07-29"})
    assert v["market_cap"] is None
    z = v["altman_z"]
    assert z["reason"] == v["market_cap_reason"] == "missing_price_credentials"
    assert z["score"] is None and z["x4"] is None
    assert z["x5"] == pytest.approx(MSFT_REVENUE_2026 / MSFT_ASSETS_2026)


# ------------------------------------------------------------------ forme et non-regression

async def test_blocks_and_row_keys(issuer_offline):
    issuer_offline("MSFT")
    c = await _tool("vm_financials", {"ticker": "MSFT"})
    d = await _tool("vm_financials", {"ticker": "MSFT", "response_format": "detailed"})
    assert set(c) == FINANCIALS_TOP_KEYS | {"scores", "history_gaps"}          # 0.1.13 : ajout seul
    for s in (c, d):
        assert {"buffett", "flags", "quarterly", "capital_allocation", "trends", "scores"} <= set(s)
    assert c["scores"] == d["scores"]
    for r in c["rows"]:
        assert set(r) == OLD_CONCISE_ROW_KEYS | SCORE_ROW_KEYS | {"interest_expense", "interest_expense_reason", "sbc_method"} | {"revenue_method", "excess_cash_reason",
                                                                         "revenue_doubtful",   # 0.1.13
                                                                         "securities_method", "securities_note", "shares_method", "diluted_shares_latest_basis_reason", "capex_method", "capex_note", "capex_reason", "debt_reason", "debt_note", "debt_leases_inside",
                                                                         "ebit_reason", "nopat_reason", "net_income_reason", "ocf_reason", "sbc_reason", "equity_reason", "interest_expense_reason"}  # 0.1.15, 0.1.19
    for r in d["rows"]:
        assert set(r) == DETAILED_ROW_KEYS
        assert {"total_assets", "retained_earnings", "gross_profit", "cost_of_revenue"} <= set(r["values"])
    # raisons des entrees des scores : memes valeurs en detaillee qu'en concise (comme 0.1.7)
    assert [{k: r[k] for k in SCORE_REASON_KEYS} for r in d["rows"]] == \
        [{k: r[k] for k in SCORE_REASON_KEYS} for r in c["rows"]]
    v = await _tool("vm_valuation", {"ticker": "MSFT", "as_of": "2026-07-29", "market_cap": 3.0e12})
    assert set(v) == VALUATION_TOP_KEYS | {"altman_z"}


async def test_scores_block_has_exactly_the_descriptive_keys(issuer_offline):
    issuer_offline("MSFT")
    s = (await _tool("vm_financials", {"ticker": "MSFT"}))["scores"]
    assert set(s) == SCORES_KEYS
    assert s["piotroski_reference_low_max"] == 1 and s["piotroski_reference_high_min"] == 8
    assert s["altman_z2_reference_lower"] == 1.1 and s["altman_z2_reference_upper"] == 2.6
    for y in s["years"]:
        assert set(y) == YEAR_KEYS
        assert set(y["piotroski"]) == PIOTROSKI_KEYS
        assert tuple(y["piotroski"]["criteria"]) == CRITERIA
        for cr in y["piotroski"]["criteria"].values():
            assert set(cr) == CRITERION_KEYS
        assert set(y["altman_z2"]) == Z2_KEYS
    text = json.dumps(s).lower()
    assert not [w for w in JUDGEMENT_WORDS if w in text]


@pytest.mark.parametrize("fmt", ["concise", "detailed"])
async def test_fifteen_years_fit_with_scores(fmt, issuer_offline):
    issuer_offline("MSFT")
    s = await _tool("vm_financials", {"ticker": "MSFT", "years": 15, "response_format": fmt})
    assert "truncated" not in s and len(json_text(s)) < MAX_RESPONSE_CHARS      # la mesure de fit
    assert len(s["scores"]["years"]) == len(s["rows"]) == 15


async def test_securities_method_in_both_forms_and_lines_in_the_detailed_one_only(issuer_offline, monkeypatch):
    """0.1.15 (S7) : methode des titres courants partout ; lignes lues en detaille ; la cause d'un echec de la
    structure sert a la mesure et n'est jamais rendue."""
    issuer_offline("MSFT")
    real = pipeline.company_report

    async def with_lines(*a, **kw):
        rep = await real(*a, **kw)
        last = rep.rows[-1]
        last.securities_method, last.structure_unknown = "balance_structure", "x"
        last.securities_lines = (("us-gaap:HeldToMaturitySecurities", 300.0), ("us-gaap:TradingSecurities", 2.0))
        return rep
    monkeypatch.setattr(pipeline, "company_report", with_lines)
    c = await _tool("vm_financials", {"ticker": "MSFT"})
    d = await _tool("vm_financials", {"ticker": "MSFT", "response_format": "detailed"})
    assert [r["securities_method"] for r in c["rows"]][-2:] == ["tagged", "balance_structure"]
    assert [r["securities_method"] for r in d["rows"]] == [r["securities_method"] for r in c["rows"]]
    assert all("securities_lines" not in r for r in c["rows"])
    assert d["rows"][-1]["securities_lines"] == [{"tag": "us-gaap:HeldToMaturitySecurities", "value": 300.0},
                                                 {"tag": "us-gaap:TradingSecurities", "value": 2.0}]
    assert d["rows"][0]["securities_lines"] == []
    assert all("structure_unknown" not in r for r in (*c["rows"], *d["rows"]))


async def test_securities_note_in_both_forms_and_null_by_default(issuer_offline, monkeypatch):
    """0.1.16 (S18) : le zero de la structure peut porter un avertissement, rendu tel quel dans les deux formes."""
    issuer_offline("MSFT")
    real = pipeline.company_report

    async def with_note(*a, **kw):
        rep = await real(*a, **kw)
        rep.rows[-1].securities_method, rep.rows[-1].securities_note = "balance_structure_zero", "possibly_in_other_lines"
        return rep
    monkeypatch.setattr(pipeline, "company_report", with_note)
    c = await _tool("vm_financials", {"ticker": "MSFT"})
    d = await _tool("vm_financials", {"ticker": "MSFT", "response_format": "detailed"})
    assert [r["securities_note"] for r in c["rows"]][-2:] == [None, "possibly_in_other_lines"]
    assert [r["securities_note"] for r in d["rows"]] == [r["securities_note"] for r in c["rows"]]
