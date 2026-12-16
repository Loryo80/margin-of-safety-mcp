"""financials_10y : historique annuel Point-in-Time d'Alphabet (extrait reel)."""
from __future__ import annotations

import gzip
import json
from datetime import date, timedelta
from itertools import pairwise
from pathlib import Path

import pytest

from value_machine.quant import financials_10y as f10
from value_machine.quant import normalizer as nz
from value_machine.quant import parser_xbrl as px

FIXTURE = Path(__file__).parent / "fixtures" / "googl_companyfacts.json.gz"


@pytest.fixture(scope="module")
def googl() -> px.CompanyFacts:
    return px.load_company_facts(json.loads(gzip.decompress(FIXTURE.read_bytes())))


@pytest.fixture(scope="module")
def rows(googl):
    return f10.build_financials(googl)


def test_ten_years_ending_with_the_latest_10k(rows):
    assert [r.fiscal_year_end.year for r in rows] == list(range(2016, 2026))


def test_every_value_keeps_its_source(rows):
    r = rows[-1]
    assert r.sources["revenue"].tag == "Revenues"
    assert r.sources["revenue"].filed == date(2026, 2, 5)


def test_known_at_is_the_latest_filing_used(rows):
    by_year = {r.fiscal_year_end.year: r for r in rows}
    assert by_year[2025].known_at == date(2026, 2, 5)
    # FY2016 : actions connues seulement via le 10-K FY2018.
    assert by_year[2016].known_at == date(2019, 2, 5)


def test_googl_2016_securities_come_from_the_pre_2017_tag(rows):
    r = {x.fiscal_year_end.year: x for x in rows}[2016]
    assert r.sources["short_term_securities"].tag == "AvailableForSaleSecuritiesCurrent"
    assert r["short_term_securities"] == 73_415_000_000
    assert r["excess_cash"] == pytest.approx(r["cash"] + 73_415_000_000)


def test_known_at_vs_original_filing_date(rows):
    """FY2016 : actions connues seulement via le 10-K de 2019 ; FY2023 : tout dans l'original."""
    by = {x.fiscal_year_end.year: x for x in rows}
    assert by[2016].original_filing_date == date(2017, 2, 3)
    assert by[2016].known_at == date(2019, 2, 5)
    # 0.1.7 : les dividendes (0 tague en comparatif par le 10-K de 2025) entrent dans known_at (FY2022 et FY2023) ; original_filing_date inchangee
    assert by[2023].original_filing_date == date(2024, 1, 31)
    assert by[2023].known_at == date(2025, 2, 5)


def test_debt_is_read_from_the_original_filing_point_in_time(googl):
    """FY2023 vu a mi-2024 : meme dette que plus tard, lue dans le 10-K d'origine."""
    [r] = f10.build_financials(googl, years=1, as_of=date(2024, 6, 30))
    assert r.fiscal_year_end == date(2023, 12, 31)
    assert r.debt.accession == "0001652044-24-000022"
    assert r["debt"] == 14_616e6
    assert r.debt_method == "incl_finance_leases"


def test_as_of_cuts_the_history_point_in_time(googl):
    rows = f10.build_financials(googl, as_of=date(2024, 6, 30))
    assert rows[-1].fiscal_year_end == date(2023, 12, 31)
    assert all(r.known_at <= date(2024, 6, 30) for r in rows)


def test_as_of_before_the_split_keeps_pre_split_basis(googl):
    rows = f10.build_financials(googl, years=1, as_of=date(2022, 6, 30))
    [r] = rows
    assert r.fiscal_year_end == date(2021, 12, 31)
    assert r.split_factor == 1
    assert r["diluted_shares_latest_basis"] == pytest.approx(76_033e6 / 112.20)


def test_split_adjusted_shares_are_continuous(rows):
    s = [r["diluted_shares_latest_basis"] for r in rows]
    assert all(v is not None for v in s)
    for a, b in pairwise(s):
        assert 0.9 < b / a < 1.1


def test_derived_values(rows):
    r = rows[-1]
    assert r["tax_rate_normalized"] == pytest.approx(
        min(0.35, max(0.10, r["income_tax"] / r["pretax_income"])))
    assert r["nopat"] == pytest.approx(r["ebit"] * (1 - r["tax_rate_normalized"]))
    assert r["excess_cash"] == pytest.approx(r["cash"] + r["short_term_securities"])


def test_operating_leases_are_kept_out_of_debt(rows):
    """FY2025 : 46 547 + 1 996 (notes) + 2 500 (location-financement) + 0 (CP) ; les
    15 954 M$ de baux operationnels n'y sont pas."""
    r = rows[-1]
    assert r["operating_lease_liabilities"] == 15_954e6
    assert r["debt"] == (46_547 + 1_996 + 2_500) * 1e6
    assert r.debt_method == "excl_finance_leases"
    assert r.debt.assumed_zero == ()


def test_googl_tags_commercial_paper_at_zero_which_is_not_absent(rows):
    """CommercialPaper = 0 est tague : ce n'est pas une composante supposee nulle."""
    assert all("ShortTermBorrowings|CommercialPaper" not in r.debt.assumed_zero
               for r in rows if r.fiscal_year_end.year >= 2021)


def test_an_untagged_field_is_none_not_zero():
    cf = px.load_company_facts({"facts": {"us-gaap": {"Revenues": {"units": {"USD": [
        {"val": 100, "start": "2024-01-01", "end": "2024-12-31", "filed": "2025-02-01",
         "form": "10-K", "accn": "a1"}]}}}}})
    [r] = f10.build_financials(cf)
    assert r["revenue"] == 100
    assert r["ebit"] is None and r["debt"] is None and r["nopat"] is None
    assert r["excess_cash"] is None and r["diluted_shares"] is None
    assert r["tax_rate_normalized"] == 0.21          # donnee absente -> defaut gele


def test_years_must_be_positive(googl):
    with pytest.raises(px.XbrlError):
        f10.build_financials(googl, years=0)


def test_no_revenue_is_an_error():
    cf = px.load_company_facts({"facts": {"us-gaap": {}}})
    with pytest.raises(px.XbrlError):
        f10.build_financials(cf)


def test_no_revenue_before_first_filing_names_the_first_filing_date(googl):
    first = min(f.filed for units in googl.facts.values() for fl in units.values() for f in fl)
    with pytest.raises(px.XbrlError) as exc:
        f10.build_financials(googl, as_of=first.replace(year=first.year - 1))
    msg = str(exc.value)
    assert "no annual revenue filed on or before" in msg
    assert f"its first XBRL filing is dated {first.isoformat()}" in msg


MOVED_SENTENCE = ("If this ticker recently moved to a new SEC registrant (for example a holding-company "
                  "reorganization), its history is filed under the former CIK, which this server does not follow.")


def _facts_first_filed(filed: str):
    return px.load_company_facts({"cik": 1, "entityName": "N", "facts": {"us-gaap": {"Assets": {"units": {
        "USD": [{"val": 1, "end": "2024-12-31", "filed": filed, "form": "10-K", "accn": "a"}]}}}}})


def test_no_revenue_is_coded_and_a_recent_first_filing_adds_the_registrant_sentence():
    with pytest.raises(px.XbrlError) as exc:
        f10.build_financials(_facts_first_filed("2025-03-01"), as_of=date(2026, 1, 1))
    assert exc.value.code == px.NO_ANNUAL_FINANCIALS == "NO_ANNUAL_FINANCIALS"
    assert str(exc.value).endswith(MOVED_SENTENCE)


def test_no_revenue_with_an_old_first_filing_has_no_registrant_sentence():
    with pytest.raises(px.XbrlError) as exc:
        f10.build_financials(_facts_first_filed("2015-03-01"), as_of=date(2026, 1, 1))
    assert exc.value.code == px.NO_ANNUAL_FINANCIALS and "registrant" not in str(exc.value)


def test_registrant_sentence_boundary_is_730_days():
    as_of = date(2026, 1, 1)
    with pytest.raises(px.XbrlError) as inside:      # 729 jours : phrase
        f10.build_financials(_facts_first_filed((as_of - timedelta(days=729)).isoformat()), as_of=as_of)
    with pytest.raises(px.XbrlError) as edge:        # 730 jours : pas de phrase
        f10.build_financials(_facts_first_filed((as_of - timedelta(days=730)).isoformat()), as_of=as_of)
    assert MOVED_SENTENCE in str(inside.value) and MOVED_SENTENCE not in str(edge.value)


def test_registrant_sentence_needs_as_of_on_or_after_the_first_filing():
    first = date(2025, 3, 1)
    with pytest.raises(px.XbrlError) as before:      # as_of avant le premier depot : pas de phrase
        f10.build_financials(_facts_first_filed(first.isoformat()), as_of=first - timedelta(days=1))
    with pytest.raises(px.XbrlError) as same_day:    # le meme jour (0) : phrase
        f10.build_financials(_facts_first_filed(first.isoformat()), as_of=first)
    assert MOVED_SENTENCE not in str(before.value) and MOVED_SENTENCE in str(same_day.value)


def test_no_facts_at_all_is_coded_without_registrant_sentence():
    with pytest.raises(px.XbrlError) as exc:
        f10.build_financials(px.load_company_facts({"facts": {"us-gaap": {}}}))
    assert exc.value.code == px.NO_ANNUAL_FINANCIALS and "registrant" not in str(exc.value)


def test_years_error_has_no_scope_code(googl):
    with pytest.raises(px.XbrlError) as exc:
        f10.build_financials(googl, years=0)
    assert exc.value.code is None


def test_no_revenue_without_as_of_keeps_a_sensible_message():
    cf = px.load_company_facts({"facts": {"us-gaap": {}}})
    with pytest.raises(px.XbrlError, match="no annual revenue"):
        f10.build_financials(cf)


# ------------------------------------------------------------------ cas synthetiques (panel portefeuille)

def _cf(tags: dict[str, list[tuple]]) -> px.CompanyFacts:
    """tags -> [(val, end, filed, start|None, accn, form)]"""
    def o(val, end, filed, start, accn, form="10-K"):
        d = {"val": val, "end": end, "filed": filed, "form": form, "accn": accn, "fy": None, "fp": "FY"}
        if start:
            d["start"] = start
        return d
    facts: dict = {}
    for t, entries in tags.items():
        tag, _, unit = t.partition("@")                   # "Tag@USD/shares" : unite explicite
        facts.setdefault(tag, {"units": {}})["units"][unit or "USD"] = [o(*e) for e in entries]
    return px.load_company_facts({"cik": 1, "entityName": "X", "facts": {"us-gaap": facts}})


def test_ebit_falls_back_to_pretax_plus_interest_from_the_same_filing():
    """ADP : pas de OperatingIncomeLoss ; RAI 5 310.1 + interets 455.9 (10-K FY2025)."""
    s, e = "2024-07-01", "2025-06-30"
    cf = _cf({
        "Revenues": [(20560.9, e, "2025-08-06", s, "k25")],
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest":
            [(5310.1, e, "2025-08-06", s, "k25")],
        "InterestExpense": [(455.9, e, "2025-08-06", s, "k25"), (999.0, e, "2026-08-05", s, "k26")],
    })
    r = f10.build_financials(cf, years=1)[0]
    assert r["ebit"] == pytest.approx(5766.0) and r.ebit_method == "pretax_plus_interest"


def test_ebit_fallback_needs_interest_in_the_same_filing_and_never_overrides_operating_income():
    s, e = "2024-07-01", "2025-06-30"
    pre = "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"
    cf = _cf({"Revenues": [(100, e, "2025-08-06", s, "k25")], pre: [(50, e, "2025-08-06", s, "k25")],
              "InterestExpense": [(5, e, "2026-08-05", s, "k26")]})
    r = f10.build_financials(cf, years=1)[0]
    assert (r["ebit"], r.ebit_method) == (None, None)
    cf = _cf({"Revenues": [(100, e, "2025-08-06", s, "k25")], pre: [(50, e, "2025-08-06", s, "k25")],
              "OperatingIncomeLoss": [(60, e, "2025-08-06", s, "k25")],
              "InterestExpense": [(5, e, "2025-08-06", s, "k25")]})
    r = f10.build_financials(cf, years=1)[0]
    assert (r["ebit"], r.ebit_method) == (60, "operating_income")


def test_rows_are_anchored_on_the_original_filing_not_the_revenue_tag():
    """Amphenol FY2016 : dette lue dans le 10-K de 2017 meme si le CA tague vient de 2019."""
    cf = _cf({
        "RevenueFromContractWithCustomerExcludingAssessedTax": [(7000, "2016-12-31", "2019-02-13", "2016-01-01", "k19")],
        "NetIncomeLoss": [(800, "2016-12-31", "2017-02-17", "2016-01-01", "k17")],
        "LongTermDebtNoncurrent": [(2635.5, "2016-12-31", "2017-02-17", None, "k17")],
        "LongTermDebtCurrent": [(375.2, "2016-12-31", "2017-02-17", None, "k17")],
    })
    r = f10.build_financials(cf, years=1)[0]
    assert r.original.accession == "k17" and r.original_filing_date == date(2017, 2, 17)
    assert r["debt"] == pytest.approx(3010.7) and r.debt.accession == "k17"


def test_ifrs_filer_gets_an_explicit_error():
    cf = px.load_company_facts({"cik": 1, "entityName": "T", "facts": {"ifrs-full": {"Revenue": {"units": {
        "TWD": [{"val": 1, "end": "2024-12-31", "start": "2024-01-01", "filed": "2025-04-17",
                 "form": "20-F", "accn": "a"}]}}}}})
    with pytest.raises(px.XbrlError, match="IFRS") as exc:
        f10.build_financials(cf)
    assert str(exc.value) == "'T' files in IFRS (ifrs-full); only us-gaap filers are supported"
    assert exc.value.code == px.OUT_OF_SCOPE == "OUT_OF_SCOPE"


def test_non_usd_us_gaap_filer_is_named():
    """REGISTER S47.3 : ASML depose en us-gaap et en euros ; "no annual revenue" serait faux."""
    cf = _cf({"Revenues@EUR": [(1, "2024-12-31", "2025-02-25", "2024-01-01", "a", "20-F")]})
    with pytest.raises(px.XbrlError) as exc:
        f10.build_financials(cf)
    assert exc.value.code == px.UNSUPPORTED_FILER == "UNSUPPORTED_FILER"
    assert str(exc.value) == "'X' reports in EUR (us-gaap); only annual figures in USD are read"


def test_usd_40f_filer_is_named():
    cf = _cf({"Revenues": [(1, "2024-12-31", "2025-02-25", "2024-01-01", "a", "40-F")]})
    with pytest.raises(px.XbrlError) as exc:
        f10.build_financials(cf)
    assert exc.value.code == px.UNSUPPORTED_FILER
    assert str(exc.value) == "'X' files its annual report on Form 40-F; only 10-K and 20-F annual reports are read"


def test_excess_cash_falls_back_to_the_printed_subtotal():
    """Coca-Cola FY2023 : cash 9 366 + titres non tagues ; sous-total imprime 12 363."""
    e = "2023-12-31"
    cf = _cf({"Revenues": [(45754, e, "2024-02-20", "2023-01-01", "k")],
              "CashAndCashEquivalentsAtCarryingValue": [(9366, e, "2024-02-20", None, "k")],
              "CashCashEquivalentsAndShortTermInvestments": [(12363, e, "2024-02-20", None, "k")]})
    assert f10.build_financials(cf, years=1)[0]["excess_cash"] == 12363
    cf = _cf({"Revenues": [(45754, e, "2024-02-20", "2023-01-01", "k")],
              "CashAndCashEquivalentsAtCarryingValue": [(9366, e, "2024-02-20", None, "k")],
              "ShortTermInvestments": [(2997, e, "2024-02-20", None, "k")],
              "CashCashEquivalentsAndShortTermInvestments": [(99999, e, "2024-02-20", None, "k")]})
    assert f10.build_financials(cf, years=1)[0]["excess_cash"] == 9366 + 2997      # composantes d'abord


# ------------------------------------------------------------------ amendement 5 : repli du resultat net

def test_net_income_fallback_basic_then_profitloss_minus_nci():
    s, e = "2025-01-01", "2025-12-31"
    cf = _cf({"Revenues": [(100, e, "2026-02-10", s, "k25")],
              "NetIncomeLossAvailableToCommonStockholdersBasic": [(9, e, "2026-02-10", s, "k25")]})
    r = f10.build_financials(cf, years=1)[0]
    assert (r["net_income"], r.net_income_method) == (9, "basic_available")
    cf = _cf({"Revenues": [(100, e, "2026-02-10", s, "k25")], "ProfitLoss": [(12, e, "2026-02-10", s, "k25")],
              "NetIncomeLossAttributableToNoncontrollingInterest": [(2, e, "2026-02-10", s, "k25")]})
    r = f10.build_financials(cf, years=1)[0]
    assert (r["net_income"], r.net_income_method) == (10, "profitloss_minus_nci")


def test_profitloss_without_nci_in_same_filing_is_unknown():
    s, e = "2025-01-01", "2025-12-31"
    cf = _cf({"Revenues": [(100, e, "2026-02-10", s, "k25")], "ProfitLoss": [(12, e, "2026-02-10", s, "k25")],
              "NetIncomeLossAttributableToNoncontrollingInterest": [(2, e, "2027-02-10", s, "k26")]})
    r = f10.build_financials(cf, years=1)[0]
    assert (r["net_income"], r.net_income_method) == (None, None)


def test_fallback_never_overrides_known_net_income():
    s, e = "2025-01-01", "2025-12-31"
    cf = _cf({"Revenues": [(100, e, "2026-02-10", s, "k25")],
              "NetIncomeLoss": [(7, e, "2027-02-10", s, "k26")],                       # connu (depot posterieur)
              "NetIncomeLossAvailableToCommonStockholdersBasic": [(9, e, "2026-02-10", s, "k25")]})
    r = f10.build_financials(cf, years=1)[0]
    assert (r["net_income"], r.net_income_method) == (7, "chain")


def test_amendment5_off_keeps_old_behaviour():
    s, e = "2025-01-01", "2025-12-31"
    cf = _cf({"Revenues": [(100, e, "2026-02-10", s, "k25")],
              "NetIncomeLossAvailableToCommonStockholdersBasic": [(9, e, "2026-02-10", s, "k25")]})
    assert f10.build_financials(cf, years=1, amendment5=False)[0]["net_income"] is None


def test_liabilities_from_total_minus_equity_incl_nci():
    e = "2025-12-31"
    cf = _cf({"Revenues": [(100, e, "2026-02-10", "2025-01-01", "k25")],
              "LiabilitiesAndStockholdersEquity": [(500, e, "2026-02-10", None, "k25")],
              "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": [(180, e, "2026-02-10", None, "k25")]})
    r = f10.build_financials(cf, years=1)[0]
    assert (r["total_liabilities"], r.liabilities_method) == (320, "total_minus_equity")


def test_temporary_equity_blocks_the_difference():
    e = "2025-12-31"
    cf = _cf({"Revenues": [(100, e, "2026-02-10", "2025-01-01", "k25")],
              "LiabilitiesAndStockholdersEquity": [(500, e, "2026-02-10", None, "k25")],
              "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": [(180, e, "2026-02-10", None, "k25")],
              "RedeemableNoncontrollingInterestEquityCarryingAmount": [(30, e, "2026-02-10", None, "k25")]})
    assert f10.build_financials(cf, years=1)[0]["total_liabilities"] is None


def test_published_liabilities_win():
    e = "2025-12-31"
    cf = _cf({"Revenues": [(100, e, "2026-02-10", "2025-01-01", "k25")], "Liabilities": [(300, e, "2026-02-10", None, "k25")],
              "LiabilitiesAndStockholdersEquity": [(500, e, "2026-02-10", None, "k25")],
              "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": [(180, e, "2026-02-10", None, "k25")]})
    r = f10.build_financials(cf, years=1)[0]
    assert (r["total_liabilities"], r.liabilities_method) == (300, "chain")


def test_preferred_stock_read_when_tagged():
    e = "2025-12-31"
    cf = _cf({"Revenues": [(100, e, "2026-02-10", "2025-01-01", "k25")], "PreferredStockValue": [(25, e, "2026-02-10", None, "k25")]})
    assert f10.build_financials(cf, years=1)[0]["preferred_stock"] == 25


def test_temporary_equity_zero_does_not_block_and_other_tags_block():
    e = "2025-12-31"
    base = {"Revenues": [(100, e, "2026-02-10", "2025-01-01", "k25")],
            "LiabilitiesAndStockholdersEquity": [(500, e, "2026-02-10", None, "k25")],
            "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": [(180, e, "2026-02-10", None, "k25")]}
    zero = dict(base, TemporaryEquityCarryingAmountAttributableToParent=[(0, e, "2026-02-10", None, "k25")])
    assert f10.build_financials(_cf(zero), years=1)[0]["total_liabilities"] == 320
    for tag in ("TemporaryEquityCarryingAmountAttributableToParent",
                "TemporaryEquityCarryingAmountIncludingPortionAttributableToNoncontrollingInterests",
                "RedeemableNoncontrollingInterestEquityCommonCarryingAmount"):
        cf = _cf(dict(base, **{tag: [(5, e, "2026-02-10", None, "k25")]}))
        assert f10.build_financials(cf, years=1)[0]["total_liabilities"] is None


def test_preferred_zero_counts_as_tagged_and_amendment5_off():
    e = "2025-12-31"
    cf = _cf({"Revenues": [(100, e, "2026-02-10", "2025-01-01", "k25")], "PreferredStockValue": [(0, e, "2026-02-10", None, "k25")],
              "LiabilitiesAndStockholdersEquity": [(500, e, "2026-02-10", None, "k25")],
              "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": [(180, e, "2026-02-10", None, "k25")]})
    r = f10.build_financials(cf, years=1)[0]
    assert r["preferred_stock"] == 0
    r0 = f10.build_financials(cf, years=1, amendment5=False)[0]
    assert r0["total_liabilities"] is None and r0.liabilities_method is None


# ------------------------------------------------------------------ amendement 5 : cas parques (mutants nommes)

def test_basic_wins_over_profitloss_minus_nci_when_both_present():
    s, e = "2025-01-01", "2025-12-31"
    cf = _cf({"Revenues": [(100, e, "2026-02-10", s, "k25")],
              "NetIncomeLossAvailableToCommonStockholdersBasic": [(9, e, "2026-02-10", s, "k25")],
              "ProfitLoss": [(12, e, "2026-02-10", s, "k25")],
              "NetIncomeLossAttributableToNoncontrollingInterest": [(2, e, "2026-02-10", s, "k25")]})
    r = f10.build_financials(cf, years=1)[0]
    assert (r["net_income"], r.net_income_method) == (9, "basic_available")


def test_net_income_fallback_ignores_a_basic_from_another_filing():
    s, e = "2025-01-01", "2025-12-31"
    cf = _cf({"Revenues": [(100, e, "2026-02-10", s, "k25")],
              "NetIncomeLossAvailableToCommonStockholdersBasic": [(9, e, "2027-02-10", s, "k26")]})
    assert f10.build_financials(cf, years=1)[0]["net_income"] is None


def _liab_base(e="2025-12-31"):
    return {"Revenues": [(100, e, "2026-02-10", "2025-01-01", "k25")],
            "LiabilitiesAndStockholdersEquity": [(500, e, "2026-02-10", None, "k25")],
            "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": [(180, e, "2026-02-10", None, "k25")]}


def test_temporary_equity_from_another_filing_or_date_does_not_block():
    e = "2025-12-31"
    other_filing = dict(_liab_base(), RedeemableNoncontrollingInterestEquityCarryingAmount=[(30, e, "2027-02-10", None, "k26")])
    assert f10.build_financials(_cf(other_filing), years=1)[0]["total_liabilities"] == 320
    other_date = dict(_liab_base(), RedeemableNoncontrollingInterestEquityCarryingAmount=[(30, "2024-12-31", "2026-02-10", None, "k25")])
    assert f10.build_financials(_cf(other_date), years=1)[0]["total_liabilities"] == 320


def test_liabilities_fallback_uses_only_the_original_filing():
    e = "2025-12-31"
    late_lse = _liab_base()
    late_lse["LiabilitiesAndStockholdersEquity"] = [(500, e, "2027-02-10", None, "k26")]
    assert f10.build_financials(_cf(late_lse), years=1)[0]["total_liabilities"] is None
    late_eq = _liab_base()
    late_eq["StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"] = [(180, e, "2027-02-10", None, "k26")]
    assert f10.build_financials(_cf(late_eq), years=1)[0]["total_liabilities"] is None
    # un seul des deux manque : inconnu
    only_lse = _liab_base()
    del only_lse["StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"]
    assert f10.build_financials(_cf(only_lse), years=1)[0]["total_liabilities"] is None


def test_liabilities_filed_later_than_lse_still_win():
    e = "2025-12-31"
    cf = _cf(dict(_liab_base(), Liabilities=[(300, e, "2027-02-10", None, "k26")]))
    r = f10.build_financials(cf, years=1)[0]
    assert (r["total_liabilities"], r.liabilities_method) == (300, "chain")


def test_negative_temporary_equity_blocks_and_second_preferred_tag_is_read():
    e = "2025-12-31"
    cf = _cf(dict(_liab_base(), RedeemableNoncontrollingInterestEquityCarryingAmount=[(-30, e, "2026-02-10", None, "k25")]))
    assert f10.build_financials(cf, years=1)[0]["total_liabilities"] is None
    cf = _cf({"Revenues": [(100, e, "2026-02-10", "2025-01-01", "k25")],
              "PreferredStockValueOutstanding": [(25, e, "2026-02-10", None, "k25")]})
    assert f10.build_financials(cf, years=1)[0]["preferred_stock"] == 25


# ------------------------------------------------------------------ amendement 6 : facteur de split du BPA

def _split_cf():
    """FY2023 BPA 8 (10-K k23), FY2024 BPA tague seulement dans k25 (5, base post-split 2:1),
    FY2025 BPA 6 ; les comparatifs de k24 (FY2023 = 8) et de k25 (FY2023 = 4) montrent le split."""
    d = ("2023-12-31", "2024-12-31", "2025-12-31")
    s = ("2023-01-01", "2024-01-01", "2025-01-01")
    filed = ("2024-02-10", "2025-02-10", "2026-02-10")
    acc = ("k23", "k24", "k25")
    sh = "WeightedAverageNumberOfDilutedSharesOutstanding@shares"
    return _cf({
        "Revenues": [(100, d[i], filed[i], s[i], acc[i]) for i in range(3)],
        sh: [(10, d[i], filed[i], s[i], acc[i]) for i in range(3)],
        "EarningsPerShareDiluted@USD/shares": [
            (8.0, d[0], filed[0], s[0], "k23"),
            (8.0, d[0], filed[1], s[0], "k24"),                      # k24 : comparatif seul
            (4.0, d[0], filed[2], s[0], "k25"), (5.0, d[1], filed[2], s[1], "k25"),
            (6.0, d[2], filed[2], s[2], "k25")],
    })


def test_eps_split_factor_follows_the_eps_filing_not_the_shares_filing():
    r23, r24, r25 = f10.build_financials(_split_cf(), years=3)
    # facteurs par depot (calcul a la main) : k23 = 2 (k24->k25 : 8 / 4), k24 = 2, k25 = 1
    assert (r23.eps_split_factor, r23.split_factor) == (2.0, 2.0)
    # FY2024 : BPA du depot k25 (facteur 1) mais actions du 10-K d'origine k24 (facteur 2)
    assert r24["eps_diluted"] == 5.0 and r24.sources["eps_diluted"].accession == "k25"
    assert (r24.eps_split_factor, r24.split_factor) == (1.0, 2.0)
    assert (r25.eps_split_factor, r25.split_factor) == (1.0, 1.0)
    # le facteur des ACTIONS reste celui du depot des actions : 10 actions x (2, 2, 1)
    assert [r["diluted_shares_latest_basis"] for r in (r23, r24, r25)] == [20.0, 20.0, 10.0]


def test_eps_split_factor_none_without_eps_and_independent_of_shares():
    e = "2025-12-31"
    cf = _cf({"Revenues": [(100, e, "2026-02-10", "2025-01-01", "k25")]})
    r = f10.build_financials(cf, years=1)[0]
    assert r["eps_diluted"] is None and r.eps_split_factor is None


def test_eps_split_factor_falls_back_to_the_last_prior_eps_filing(monkeypatch):
    from value_machine.quant import normalizer as nz
    cf = _split_cf()
    # depot k25 absent de la table des facteurs : repli sur le dernier depot a BPA anterieur (k24 = 2)
    monkeypatch.setattr(nz, "split_factors_by_filing", lambda cf_, as_of=None: {"k23": 2.0, "k24": 2.0})
    r24 = f10.build_financials(cf, years=3)[1]
    assert r24.eps_split_factor == 2.0
    monkeypatch.setattr(nz, "split_factors_by_filing", lambda cf_, as_of=None: {})
    assert f10.build_financials(cf, years=3)[1].eps_split_factor is None


def test_unproven_split_link_nulls_older_rows_with_split_factor_unknown():
    """S42.2.4 : k24 ne reimprime rien de k23 (ni BPA ni actions) : lien non prouve. FY2023 :
    actions publiees gardees, base recente et facteur du BPA null `split_factor_unknown` ;
    FY2024 et FY2025 (k24 -> k25 prouve par le BPA, 1) gardent leur facteur."""
    d = ("2023-12-31", "2024-12-31", "2025-12-31")
    s = ("2023-01-01", "2024-01-01", "2025-01-01")
    filed = ("2024-02-10", "2025-02-10", "2026-02-10")
    acc = ("k23", "k24", "k25")
    cf = _cf({
        "Revenues": [(100, d[i], filed[i], s[i], acc[i]) for i in range(3)],
        "WeightedAverageNumberOfDilutedSharesOutstanding@shares": [(10, d[i], filed[i], s[i], acc[i]) for i in range(3)],
        "EarningsPerShareDiluted@USD/shares": [
            (8.0, d[0], filed[0], s[0], "k23"), (5.0, d[1], filed[1], s[1], "k24"),
            (5.0, d[1], filed[2], s[1], "k25"), (6.0, d[2], filed[2], s[2], "k25")],
    })
    r23, r24, r25 = f10.build_financials(cf, years=3)
    assert r23["diluted_shares"] == 10 and r23["diluted_shares_latest_basis"] is None
    assert f10.shares_reason(r23) == "split_factor_unknown"
    assert r23.eps_split_factor is None and f10.eps_split_factor_reason(r23) == "split_factor_unknown"
    assert [r["diluted_shares_latest_basis"] for r in (r24, r25)] == [10.0, 10.0]
    assert (r24.eps_split_factor, r25.eps_split_factor) == (1.0, 1.0)
    assert f10.eps_split_factor_reason(r25) is None


def test_eps_split_factor_reason_without_eps_is_the_eps_reason():
    e = "2025-12-31"
    r = f10.build_financials(_cf({"Revenues": [(100, e, "2026-02-10", "2025-01-01", "k25")]}), years=1)[0]
    assert f10.eps_split_factor_reason(r) == "not_reported"


# ------------------------------------------------------------------ amendement 6 : conflits de balises

E25 = "2025-12-31"
REV = [(100, E25, "2026-02-10", "2025-01-01", "k25")]


def _conf(tag, extra=()):
    """Deux valeurs pour la meme periode dans le meme depot (conflit XBRL)."""
    return {tag: [(1, E25, "2026-02-10", None, "k25"), (2, E25, "2026-02-10", None, "k25"), *extra]}


def _conf_flow(tag):
    return {tag: [(1, E25, "2026-02-10", "2025-01-01", "k25"), (2, E25, "2026-02-10", "2025-01-01", "k25")]}


def test_preferred_conflict_gives_unknown_for_all_years_and_keeps_the_ticker():
    e1, e2 = "2024-12-31", "2025-12-31"
    cf = _cf({"Revenues": [(90, e1, "2025-02-10", "2024-01-01", "k24"), (100, e2, "2026-02-10", "2025-01-01", "k25")],
              "PreferredStockValue": [(5, e1, "2025-02-10", None, "k24"),            # annee saine : ignoree aussi
                                      (1, e2, "2026-02-10", None, "k25"), (2, e2, "2026-02-10", None, "k25")]})
    rows = f10.build_financials(cf, years=2)
    assert [r["preferred_stock"] for r in rows] == [None, None]
    assert [r.conflicts for r in rows] == [("preferred_stock",)] * 2
    assert "preferred_stock" not in rows[0].sources and rows[1]["revenue"] == 100


def test_no_conflict_means_no_recorded_conflicts():
    e = "2025-12-31"
    cf = _cf({"Revenues": REV, "PreferredStockValue": [(25, e, "2026-02-10", None, "k25")]})
    r = f10.build_financials(cf, years=1)[0]
    assert r.conflicts == () and r["preferred_stock"] == 25


def test_other_fields_conflict_still_raises():
    cf = _cf({"Revenues": [(100, E25, "2026-02-10", "2025-01-01", "k25"), (101, E25, "2026-02-10", "2025-01-01", "k25")]})
    with pytest.raises(px.XbrlError, match="^conflict"):
        f10.build_financials(cf, years=1)
    cf = _cf({"Revenues": REV, **_conf_flow("OperatingIncomeLoss")})
    with pytest.raises(px.XbrlError, match="^conflict"):
        f10.build_financials(cf, years=1)
    cf = _cf({"Revenues": REV, **_conf("Liabilities")})                     # chaine publiee : hors A6.2
    with pytest.raises(px.XbrlError, match="^conflict"):
        f10.build_financials(cf, years=1)


def test_non_conflict_xbrl_error_is_not_swallowed(monkeypatch):
    def boom(*a, **k):
        raise px.XbrlError("unknown policy 'x'")
    cf = _cf({"Revenues": REV})
    monkeypatch.setattr(px, "resolve_chain", lambda cf_, tags, **k: boom() if "PreferredStockValue" in tags else {})
    with pytest.raises(px.XbrlError, match="unknown policy"):
        f10.build_financials(cf, years=1)
    assert px.is_conflict(px.XbrlError("conflict: x")) and not px.is_conflict(px.XbrlError("no conflict here"))


def test_net_income_fallback_conflict_is_unknown_and_recorded():
    base = {"Revenues": REV}
    for tag, others in (("NetIncomeLossAvailableToCommonStockholdersBasic", {}),
                        ("ProfitLoss", {"NetIncomeLossAttributableToNoncontrollingInterest": [(2, E25, "2026-02-10", "2025-01-01", "k25")]}),
                        ("NetIncomeLossAttributableToNoncontrollingInterest", {"ProfitLoss": [(12, E25, "2026-02-10", "2025-01-01", "k25")]})):
        r = f10.build_financials(_cf({**base, **others, **_conf_flow(tag)}), years=1)[0]
        assert (r["net_income"], r.net_income_method, r.conflicts) == (None, None, ("net_income",)), tag
    # une base disponible saine ne masque pas un conflit sur ProfitLoss (voie non empruntee : pas de lecture)
    cf = _cf({**base, "NetIncomeLossAvailableToCommonStockholdersBasic": [(9, E25, "2026-02-10", "2025-01-01", "k25")],
              **_conf_flow("ProfitLoss")})
    r = f10.build_financials(cf, years=1)[0]
    assert (r["net_income"], r.conflicts) == (9, ())


def test_liabilities_fallback_conflict_is_unknown_and_recorded():
    lse = {"LiabilitiesAndStockholdersEquity": [(500, E25, "2026-02-10", None, "k25")]}
    eq = {"StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": [(180, E25, "2026-02-10", None, "k25")]}
    r = f10.build_financials(_cf({"Revenues": REV, **eq, **_conf("LiabilitiesAndStockholdersEquity")}), years=1)[0]
    assert (r["total_liabilities"], r.liabilities_method, r.conflicts) == (None, None, ("total_liabilities",))
    # conflit sur les fonds propres incl. minoritaires : la chaine `equity` (hors A6.2) leve avant ;
    # la voie de repli, appelee seule, rend None et note le champ
    cf = _cf({"Revenues": REV, **lse, **_conf("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest")})
    with pytest.raises(px.XbrlError, match="^conflict"):
        f10.build_financials(cf, years=1)
    conflicts: list[str] = []
    assert nz.liabilities_fallback(cf, date(2025, 12, 31), "k25", conflicts) is None
    assert conflicts == ["total_liabilities"]


def test_temporary_equity_conflict_counts_as_reported_and_blocks():
    lse = {"LiabilitiesAndStockholdersEquity": [(500, E25, "2026-02-10", None, "k25")],
           "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": [(180, E25, "2026-02-10", None, "k25")]}
    for tag in ("RedeemableNoncontrollingInterestEquityCarryingAmount", "TemporaryEquityCarryingAmountAttributableToParent",
                "TemporaryEquityCarryingAmountIncludingPortionAttributableToNoncontrollingInterests",
                "RedeemableNoncontrollingInterestEquityCommonCarryingAmount"):
        cf = _cf({"Revenues": REV, **lse, **_conf(tag)})
        r = f10.build_financials(cf, years=1)[0]
        assert (r["total_liabilities"], r.conflicts) == (None, ("total_liabilities",)), tag
        conflicts: list[str] = []
        assert nz.temporary_equity_reported(cf, date(2025, 12, 31), "k25", conflicts) is True
        assert conflicts == ["total_liabilities"]
    assert nz.temporary_equity_reported(_cf({"Revenues": REV}), date(2025, 12, 31), "k25") is False


def test_fallbacks_reraise_non_conflict_errors(monkeypatch):
    def boom(*a, **k):
        raise px.XbrlError("other failure")
    monkeypatch.setattr(px, "fact_in_filing", boom)
    for fn in (nz.net_income_fallback, nz.liabilities_fallback, nz.temporary_equity_reported):
        with pytest.raises(px.XbrlError, match="other failure"):
            fn(None, date(2025, 12, 31), "k25")


def test_fallbacks_without_a_sink_still_absorb_conflicts():
    cf = _cf({"Revenues": REV, **_conf_flow("ProfitLoss"),
              "LiabilitiesAndStockholdersEquity": [(500, E25, "2026-02-10", None, "k25"), (501, E25, "2026-02-10", None, "k25")]})
    d = date(2025, 12, 31)
    assert nz.net_income_fallback(cf, d, "k25") is None
    assert nz.liabilities_fallback(cf, d, "k25") is None
    cf = _cf({"Revenues": REV, **_conf("RedeemableNoncontrollingInterestEquityCarryingAmount")})
    assert nz.temporary_equity_reported(cf, d, "k25") is True


def test_amendment5_off_keeps_the_preferred_conflict_error():
    cf = _cf({"Revenues": REV, **_conf("PreferredStockValue")})
    with pytest.raises(px.XbrlError, match="^conflict"):
        f10.build_financials(cf, years=1, amendment5=False)
    assert f10.build_financials(cf, years=1)[0]["preferred_stock"] is None


def test_conflict_in_one_filing_year_is_listed_once_per_row_in_order():
    cf = _cf({"Revenues": REV, **_conf("PreferredStockValue"), **_conf_flow("ProfitLoss"),
              "LiabilitiesAndStockholdersEquity": [(500, E25, "2026-02-10", None, "k25")]})
    r = f10.build_financials(cf, years=1)[0]
    assert r.conflicts == ("preferred_stock", "net_income")


# ------------------------------------------------------------------ raisons des champs inconnus (0.1.19, L2)

def _year(**values):
    return f10.FinancialYear(date(2025, 12, 31), dict(values))


def test_ebit_reason():
    assert f10.ebit_reason(_year(ebit=10.0)) is None
    assert f10.ebit_reason(_year(ebit=None, pretax_income=6.7e9)) == "no_interest_expense"      # Nike : un net, pas de charge
    assert f10.ebit_reason(_year(ebit=None, pretax_income=None)) == "not_reported"
    assert f10.ebit_reason(_year(ebit=0.0)) is None                                              # zero connu n'est pas inconnu


def test_nopat_reason_is_missing_ebit():
    assert f10.nopat_reason(_year(ebit=10.0, nopat=7.9)) is None
    assert f10.nopat_reason(_year(ebit=None, nopat=None)) == "missing_ebit"
    assert f10.nopat_reason(_year(ebit=10.0, nopat=None)) == "missing_input"
