"""normalizer : regles comptables centralisees (REGISTER + PROJECT_PLAN 4.1)."""
from __future__ import annotations

import gzip
import json
from datetime import date
from itertools import pairwise
from pathlib import Path

import pytest

from value_machine.quant import normalizer as nz
from value_machine.quant import parser_xbrl as px

FIXTURE = Path(__file__).parent / "fixtures" / "googl_companyfacts.json.gz"


@pytest.fixture(scope="module")
def googl() -> px.CompanyFacts:
    return px.load_company_facts(json.loads(gzip.decompress(FIXTURE.read_bytes())))


# ------------------------------------------------------------------ taux d'impot (gele)

@pytest.mark.parametrize("tax,pretax,expected", [
    (21, 100, 0.21),
    (16, 100, 0.16),
    (5, 100, 0.10),      # borne basse
    (50, 100, 0.35),     # borne haute
    (-3, 100, 0.10),     # credit d'impot avec resultat positif : borne, pas defaut
    (10, 0, 0.21),       # RAI nul : anormal -> defaut
    (10, -50, 0.21),     # RAI negatif : anormal -> defaut
    (None, 100, 0.21),   # donnee absente -> defaut
    (10, None, 0.21),
])
def test_normalized_tax_rate(tax, pretax, expected):
    assert nz.normalized_tax_rate(tax, pretax) == pytest.approx(expected)


def test_tax_parameters_match_the_register():
    assert (nz.TAX_FLOOR, nz.TAX_CAP, nz.TAX_DEFAULT) == (0.10, 0.35, 0.21)


# ------------------------------------------------------------------ cash excedentaire, NOPAT

def test_excess_cash_adds_short_term_securities():
    assert nz.excess_cash(10, 5) == 15
    assert nz.excess_cash(10, 0) == 10         # titres tagues a zero : vrai zero
    assert nz.excess_cash(10, None) is None    # titres non tagues : inconnu, jamais "cash seul"
    assert nz.excess_cash(None, 5) is None


def test_nopat_uses_ebit_and_normalized_tax():
    assert nz.nopat(100, 0.21) == pytest.approx(79)
    assert nz.nopat(None, 0.21) is None


# ------------------------------------------------------------------ actions diluees (piege 1)

def test_implied_shares_from_net_income_over_eps():
    r = nz.implied_diluted_shares(net_income=1_000.0, eps_diluted=2.50)
    assert r.value == pytest.approx(400)
    assert r.max_rounding_error == pytest.approx(0.005 / 2.50)


def test_implied_shares_refuse_an_eps_too_small_for_cent_rounding():
    """EPS arrondi au cent : a 0.50 $ l'erreur possible est 1 %, au-dela de la tolerance H1."""
    assert nz.implied_diluted_shares(net_income=100.0, eps_diluted=0.50).value is None
    assert nz.implied_diluted_shares(net_income=100.0, eps_diluted=0.0).value is None
    assert nz.implied_diluted_shares(net_income=None, eps_diluted=2.0).value is None


def test_googl_total_diluted_shares_before_fy2022_come_from_the_original_10k(googl):
    shares = nz.diluted_shares_by_year(googl)
    s2021 = shares[date(2021, 12, 31)]
    assert s2021.method == "implied_ni_over_eps"
    # 76 033 M$ / 112.20 $ : base AVANT split, telle que deposee debut 2022.
    assert s2021.value == pytest.approx(76_033e6 / 112.20)
    assert s2021.accession == px.annual_series(googl, "NetIncomeLoss", unit="USD")[date(2021, 12, 31)].accession


def test_googl_implied_shares_agree_with_the_tagged_total_when_both_exist(googl):
    """Controle croise : la methode implicite reproduit le total tague (FY2023-2025)."""
    tagged = px.annual_series(googl, "WeightedAverageNumberOfDilutedSharesOutstanding", unit="shares", policy="latest_filed")
    ni = px.annual_series(googl, "NetIncomeLoss", unit="USD")
    eps = px.annual_series(googl, "EarningsPerShareDiluted", unit="USD/shares")
    for year in (2023, 2024, 2025):
        end = date(year, 12, 31)
        implied = nz.implied_diluted_shares(ni[end].value, eps[end].value).value
        assert implied == pytest.approx(tagged[end].value, rel=0.005), year


def test_googl_uses_the_tag_when_the_original_10k_carries_it(googl):
    s = nz.diluted_shares_by_year(googl)[date(2025, 12, 31)]
    assert (s.method, s.value) == ("tagged", 12_230_000_000)


# ------------------------------------------------------------------ splits (piege 6)

def _eps_cf(filings: dict[str, tuple[date, dict[int, float]]]) -> px.CompanyFacts:
    """depot -> (date de depot, {exercice: BPA dilue}) en faits 10-K de 12 mois."""
    rows = [{"val": v, "start": f"{y}-01-01", "end": f"{y}-12-31", "filed": filed.isoformat(), "form": "10-K",
             "accn": acc} for acc, (filed, vals) in filings.items() for y, v in vals.items()]
    return px.load_company_facts({"facts": {"us-gaap": {nz.EPS_DILUTED_TAG: {"units": {"USD/shares": rows}}}}})


def _links(filings) -> list[tuple[str, float | None]]:
    return [(x.after_filing, x.ratio) for x in nz.split_chain(_eps_cf(filings))]


def test_split_factors_are_detected_from_overlapping_years():
    filings = {
        # depot -> {exercice: EPS}
        "f2022": (date(2022, 2, 2), {2020: 58.61, 2021: 112.20}),
        "f2023": (date(2023, 2, 3), {2020: 2.93, 2021: 5.61, 2022: 4.56}),
        "f2024": (date(2024, 1, 31), {2021: 5.61, 2022: 4.56, 2023: 5.80}),
    }
    assert _links(filings) == [("f2023", 20), ("f2024", 1.0)]


def test_an_eps_restatement_without_shares_is_an_unproven_link_not_factor_one():
    """S42.2.4 (remplace "un retraitement n'est pas un split") : +5 % sur le BPA, aucune action
    reimprimee : le lien n'est pas prouve, le depot anterieur n'a pas de facteur (jamais 1)."""
    filings = {
        "a": (date(2022, 2, 1), {2020: 10.0, 2021: 12.0}),
        "b": (date(2023, 2, 1), {2021: 12.6, 2022: 13.0}),   # +5 % : retraitement
    }
    [link] = nz.split_chain(_eps_cf(filings))
    assert (link.ratio, link.proof) == (None, "no_proof")
    assert nz.split_factors_by_filing(_eps_cf(filings)) == {"a": None, "b": 1.0}


def test_a_reverse_split_is_detected():
    filings = {
        "a": (date(2022, 2, 1), {2020: 0.50, 2021: 0.60}),
        "b": (date(2023, 2, 1), {2021: 6.00, 2022: 7.00}),   # 1 pour 10
    }
    [(_, ratio)] = _links(filings)
    assert ratio == pytest.approx(0.1)


def test_disagreeing_overlaps_are_an_unproven_link():
    filings = {
        "a": (date(2022, 2, 1), {2020: 40.0, 2021: 60.0}),
        "b": (date(2023, 2, 1), {2020: 2.0, 2021: 6.0}),     # x20 et x10 : incoherent
    }
    assert _links(filings) == [("b", None)]


def test_googl_split_factor_to_latest_basis(googl):
    factors = nz.split_factors_to_latest(googl)
    assert factors[date(2021, 12, 31)] == 20        # 10-K FY2021 : avant split
    assert factors[date(2022, 12, 31)] == 1         # 10-K FY2022 : apres split
    assert factors[date(2016, 12, 31)] == 20


def test_googl_split_factors_respect_as_of(googl):
    """Avant le depot du 10-K FY2022, le split n'etait pas encore dans les comptes."""
    factors = nz.split_factors_to_latest(googl, as_of=date(2022, 12, 31))
    assert factors[date(2021, 12, 31)] == 1


def test_googl_fy2016_shares_fall_back_to_the_first_later_10k_with_its_real_date(googl):
    """10-K FY2016 : BPA tague par classe seulement. Le premier 10-K posterieur qui donne
    resultat net ET BPA pour 2016 est celui de FY2018 (depose 2019-02-05)."""
    s = nz.diluted_shares_by_year(googl)[date(2016, 12, 31)]
    assert s.method == "implied_ni_over_eps_later_filing"
    assert s.filed == date(2019, 2, 5)
    ni = px.fact_in_filing(googl, "NetIncomeLoss", unit="USD", end=date(2016, 12, 31), accession=s.accession)
    assert s.value == pytest.approx(ni.value / 27.85)


def test_googl_fy2015_shares_stay_unavailable(googl):
    """2015 : le BPA de la classe C differait (paiement d'ajustement). Aucun 10-K ne
    donne un BPA unique : pas de valeur, jamais une estimation."""
    s = nz.diluted_shares_by_year(googl)[date(2015, 12, 31)]
    assert (s.value, s.method) == (None, "unavailable")


def test_googl_shares_on_one_basis_show_no_fake_twentyfold_jump(googl):
    shares = nz.diluted_shares_by_year(googl)
    factors = nz.split_factors_by_filing(googl)
    adj = {
        end.year: s.value * nz.factor_for(googl, s.accession, s.filed, factors)
        for end, s in shares.items() if s.value is not None and end.year >= 2016
    }
    years = sorted(adj)
    for a, b in pairwise(years):
        assert 0.9 < adj[b] / adj[a] < 1.1, (a, b, adj[a], adj[b])


def test_a_non_integer_ratio_is_an_unproven_link_not_a_split():
    """x2.5 coherent sur deux exercices (spin-off, retraitement massif) : pas un split, et sans
    actions reimprimees le lien n'est pas prouve (S42.2.4) : facteur None, jamais 1."""
    filings = {
        "a": (date(2022, 2, 1), {2020: 25.0, 2021: 30.0}),
        "b": (date(2023, 2, 1), {2020: 10.0, 2021: 12.0}),
    }
    assert _links(filings) == [("b", None)]


def _eps(val, end, filed, accn):
    return {"val": val, "start": f"{end[:4]}-01-01", "end": end, "filed": filed, "form": "10-K", "accn": accn}


def test_factor_for_a_filing_without_eps_uses_the_last_prior_eps_filing_only():
    """Un depot sans BPA, depose AVANT le 10-K qui montre le split, reste en base
    pre-split (facteur du depot anterieur), jamais celui d'un depot futur. A et B n'ont
    aucune periode commune : lien non prouve, A sans facteur (S42.2.4)."""
    cf = px.load_company_facts({"facts": {"us-gaap": {"EarningsPerShareDiluted": {"units": {"USD/shares": [
        _eps(40.0, "2020-12-31", "2021-02-01", "A"), _eps(60.0, "2021-12-31", "2022-02-01", "B"),
        _eps(2.0, "2020-12-31", "2023-02-01", "C"), _eps(3.0, "2021-12-31", "2023-02-01", "C"),
    ]}}}}})
    factors = nz.split_factors_by_filing(cf)
    assert factors == {"A": None, "B": 20, "C": 1}
    assert nz.factor_for(cf, "X", date(2022, 6, 1), factors) == 20
    assert nz.factor_for(cf, "Y", date(2023, 6, 1), factors) == 1
    assert nz.factor_for(cf, "Z", date(2020, 6, 1), factors) is None   # H3-A3 : champ inconnu, titre garde


# ------------------------------------------------------------------ dette (REGISTER)

END = "2024-12-31"


def _bs(filings: dict[str, tuple[str, dict[str, float]]]) -> px.CompanyFacts:
    """filings : accession -> (date de depot, {tag: valeur au 31/12/2024})."""
    gaap: dict = {}
    for accn, (filed, tags) in filings.items():
        for tag, val in {**tags, "Liabilities": 1}.items():
            gaap.setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(
                {"val": val, "end": END, "filed": filed, "form": "10-K", "accn": accn, "fy": 2024, "fp": "FY"})
    return px.load_company_facts({"facts": {"us-gaap": gaap}})


def _debt(tags, accn="A1", filed="2025-02-01", **kw):
    return nz.debt_in_filing(_bs({accn: (filed, tags)}), date(2024, 12, 31), accn, date.fromisoformat(filed), **kw)


def test_debt_excl_finance_leases_adds_every_component():
    d = _debt({"LongTermDebtNoncurrent": 100, "LongTermDebtCurrent": 10, "FinanceLeaseLiability": 7,
               "CommercialPaper": 3, "LongTermDebtAndCapitalLeaseObligations": 999,
               "OperatingLeaseLiability": 5000})
    assert (d.value, d.method, d.assumed_zero) == (120, "excl_finance_leases", ())


def test_debt_incl_finance_leases_uses_the_combined_current_tag_first():
    d = _debt({"LongTermDebtAndCapitalLeaseObligations": 100,
               "LongTermDebtAndCapitalLeaseObligationsCurrent": 12,
               "LongTermDebtCurrent": 900, "FinanceLeaseLiabilityCurrent": 900, "ShortTermBorrowings": 4})
    assert (d.value, d.method) == (116, "incl_finance_leases")


def test_debt_incl_finance_leases_falls_back_to_current_parts():
    d = _debt({"LongTermDebtAndCapitalLeaseObligations": 100, "LongTermDebtCurrent": 10,
               "FinanceLeaseLiabilityCurrent": 2, "CommercialPaper": 0})
    assert (d.value, d.assumed_zero) == (112, ())


def test_short_term_borrowings_take_priority_over_commercial_paper():
    d = _debt({"LongTermDebtNoncurrent": 100, "LongTermDebtCurrent": 0, "FinanceLeaseLiability": 0,
               "ShortTermBorrowings": 8, "CommercialPaper": 5})
    assert d.value == 108


def test_untagged_optional_components_count_zero_and_are_listed():
    d = _debt({"LongTermDebtNoncurrent": 100})
    assert d.value == 100
    assert d.assumed_zero == ("ShortTermBorrowings|CommercialPaper", "LongTermDebtCurrent", "FinanceLeaseLiability")
    d = _debt({"LongTermDebtAndCapitalLeaseObligations": 100})
    assert d.assumed_zero == ("ShortTermBorrowings|CommercialPaper", "LongTermDebtCurrent",
                              "FinanceLeaseLiabilityCurrent")


def test_debt_without_a_noncurrent_tag_is_unavailable_not_zero():
    d = _debt({"LongTermDebtCurrent": 10, "CommercialPaper": 3, "FinanceLeaseLiability": 7})
    assert (d.value, d.method) == (None, "unavailable")


def test_debt_never_mixes_filings():
    """Un composant tague dans un AUTRE depot n'est jamais additionne."""
    cf = _bs({"A1": ("2025-02-01", {"LongTermDebtNoncurrent": 100}),
              "A2": ("2026-02-01", {"LongTermDebtNoncurrent": 100, "LongTermDebtCurrent": 50})})
    d = nz.debt_in_filing(cf, date(2024, 12, 31), "A1", date(2025, 2, 1))
    assert d.value == 100 and "LongTermDebtCurrent" in d.assumed_zero


def test_debt_by_year_falls_back_to_the_first_later_filing_with_its_date():
    cf = _bs({"A1": ("2025-02-01", {"LongTermDebtCurrent": 10}),
              "A2": ("2026-02-01", {"LongTermDebtNoncurrent": 100, "LongTermDebtCurrent": 10}),
              "A3": ("2027-02-01", {"LongTermDebtNoncurrent": 999})})
    ends = {date(2024, 12, 31): ("A1", date(2025, 2, 1))}
    d = nz.debt_by_year(cf, ends)[date(2024, 12, 31)]
    assert (d.value, d.method, d.accession, d.filed) == (110, "excl_finance_leases_later_filing", "A2",
                                                        date(2026, 2, 1))
    assert nz.debt_by_year(cf, ends, as_of=date(2025, 12, 31))[date(2024, 12, 31)].value is None


def test_googl_debt_matches_the_printed_10k_for_every_ground_truth_year(googl):
    """FY2021-2025 : composantes imprimees (notes + location-financement + CP), voir H1."""
    from value_machine.quant import financials_10y as f10
    rows = {r.fiscal_year_end.year: r for r in f10.build_financials(googl)}
    printed = {2021: 14_930, 2022: 14_999, 2023: 14_616, 2024: 15_859, 2025: 51_043}
    assert {y: round(rows[y]["debt"] / 1e6) for y in printed} == printed


def test_debt_by_year_accepts_a_same_day_amendment_but_never_an_earlier_filing():
    cf = _bs({"A0": ("2025-01-15", {"LongTermDebtNoncurrent": 7}),        # anterieur : jamais lu
              "A1": ("2025-02-01", {"LongTermDebtCurrent": 10}),
              "A1b": ("2025-02-01", {"LongTermDebtNoncurrent": 100, "LongTermDebtCurrent": 10})})
    d = nz.debt_by_year(cf, {date(2024, 12, 31): ("A1", date(2025, 2, 1))})[date(2024, 12, 31)]
    assert (d.value, d.accession) == (110, "A1b")


@pytest.mark.parametrize("tags,expected", [
    ({"LongTermDebtNoncurrent": 100, "FinanceLeaseLiabilityNoncurrent": 6, "FinanceLeaseLiability": 9}, 106),
    ({"LongTermDebtNoncurrent": 100, "FinanceLeaseLiability": 9, "FinanceLeaseLiabilityCurrent": 2}, 107),
    ({"LongTermDebtNoncurrent": 100}, 100),                                   # aucune location-financement
    ({"LongTermDebtNoncurrent": 100, "FinanceLeaseLiability": 9}, None),      # part non courante inconnue
    ({"LongTermDebtAndCapitalLeaseObligations": 100, "LongTermDebtCurrent": 5}, 100),
])
def test_noncurrent_debt_includes_noncurrent_finance_leases(tags, expected):
    assert _debt(tags).noncurrent == expected


def test_googl_noncurrent_debt():
    from value_machine.quant import financials_10y as f10
    cf = px.load_company_facts(json.loads(gzip.decompress(FIXTURE.read_bytes())))
    rows = {r.fiscal_year_end.year: r for r in f10.build_financials(cf)}
    # FY2023 : ligne imprimee "Long-term debt" (location-financement incluse) ; FY2025 : 46 547 + 2 059
    assert rows[2023]["debt_noncurrent"] == 13_253e6
    assert rows[2025]["debt_noncurrent"] == (46_547 + 2_059) * 1e6


# ------------------------------------------------------------------ splits : arrondi au cent

def test_a_split_is_detected_despite_cent_rounding_of_small_eps():
    """NVIDIA 10:1 (2024) : 1.74 -> 0.17 (10.24) et 11.93 -> 1.19 (10.03)."""
    assert nz._split_ratio({"a": 1.74, "b": 11.93}, {"a": 0.17, "b": 1.19}) == 10.0


def test_rounding_cannot_hide_a_real_restatement():
    assert nz._split_ratio({"a": 1.74, "b": 11.93}, {"a": 0.17, "b": 1.25}) is None


def test_an_ambiguous_ratio_from_tiny_eps_is_refused():
    # 0.55 -> 0.05 : 11 ? 10 ? 12 ? (0.55/10 = 0.055, 0.55/11 = 0.05, 0.55/12 = 0.046)
    assert nz._split_ratio({"a": 0.55}, {"a": 0.05}) is None


def test_two_for_one_is_not_confused_with_no_split():
    assert nz._split_ratio({"a": 4.00, "b": 3.00}, {"a": 2.00, "b": 1.50}) == 2.0
    assert nz._split_ratio({"a": 4.00}, {"a": 4.01}) is None


def test_a_reverse_split_with_rounding():
    assert nz._split_ratio({"a": 0.33, "b": 1.27}, {"a": 3.30, "b": 12.70}) == pytest.approx(0.1)


def test_nvda_two_splits_give_one_continuous_share_basis():
    """NVIDIA : 4:1 (juillet 2021) puis 10:1 (juin 2024), BPA post-split arrondis au cent."""
    cf = px.load_company_facts(json.loads(gzip.decompress(
        (Path(__file__).parent / "fixtures" / "nvda_splits_companyfacts.json.gz").read_bytes())))
    links = nz.split_chain(cf)
    assert all(x.ratio is not None for x in links)
    assert sorted(x.ratio for x in links if x.ratio != 1.0) == [4.0, 10.0]
    shares = nz.diluted_shares_by_year(cf)
    factors = nz.split_factors_by_filing(cf)
    latest = {end: s.value * nz.factor_for(cf, s.accession, s.filed, factors)
              for end, s in shares.items() if s.value is not None and end.year >= 2016}
    vals = [latest[k] for k in sorted(latest)]
    assert all(0.85 < b / a < 1.15 for a, b in pairwise(vals)), vals


# ------------------------------------------------------------------ faits dimensionnels

from value_machine.providers.sec_edgar.instance import InstanceFact

LOC = "us-gaap:BalanceSheetLocationAxis"
D = date(2026, 6, 30)


def fact(name, value, member=None, *, end=D, taxonomy="us-gaap", unit="USD", axis=LOC):
    dims = ((axis, member),) if member else ()
    return InstanceFact(name, taxonomy, value, unit, None, end, dims)


def test_finance_lease_split_from_balance_sheet_location():
    facts = [fact("FinanceLeaseLiability", 66_594), fact("FinanceLeaseLiability", 66_594),
             fact("FinanceLeaseLiability", 4_290, "us-gaap:OtherCurrentLiabilitiesMember"),
             fact("FinanceLeaseLiability", 62_304, "us-gaap:OtherNoncurrentLiabilitiesMember")]
    assert nz.finance_lease_split(facts, D) == (4_290, 62_304)


def test_finance_lease_split_prefers_plain_current_noncurrent_elements():
    facts = [fact("FinanceLeaseLiability", 10), fact("FinanceLeaseLiabilityCurrent", 3),
             fact("FinanceLeaseLiabilityNoncurrent", 7),
             fact("FinanceLeaseLiability", 99, "us-gaap:OtherNoncurrentLiabilitiesMember")]
    assert nz.finance_lease_split(facts, D) == (3, 7)


@pytest.mark.parametrize("facts", [
    [fact("FinanceLeaseLiability", 10, "us-gaap:OtherCurrentLiabilitiesMember")],             # pas de total
    [fact("FinanceLeaseLiability", 100), fact("FinanceLeaseLiability", 10, "us-gaap:OtherCurrentLiabilitiesMember"),
     fact("FinanceLeaseLiability", 80, "us-gaap:OtherNoncurrentLiabilitiesMember")],            # 90 != 100
    [fact("FinanceLeaseLiability", 100), fact("FinanceLeaseLiability", 100, "us-gaap:PropertyMember")],  # ni l'un ni l'autre
    [fact("FinanceLeaseLiability", 100), fact("FinanceLeaseLiability", 100, "us-gaap:OtherNoncurrentLiabilitiesMember",
                                              axis="us-gaap:LeaseArrangementTypeAxis")],       # autre axe
    [fact("FinanceLeaseLiability", 100), fact("FinanceLeaseLiability", 101),                    # total ambigu
     fact("FinanceLeaseLiability", 10, "us-gaap:OtherCurrentLiabilitiesMember"),
     fact("FinanceLeaseLiability", 90, "us-gaap:OtherNoncurrentLiabilitiesMember")],
    [fact("FinanceLeaseLiability", 100),                                                         # membre non classable
     fact("FinanceLeaseLiability", 10, "us-gaap:OtherCurrentLiabilitiesMember"),
     fact("FinanceLeaseLiability", 90, "us-gaap:OtherNoncurrentLiabilitiesMember"),
     fact("FinanceLeaseLiability", 5, "us-gaap:PropertyMember")],
    [fact("FinanceLeaseLiability", 100, taxonomy="abc"),
     fact("FinanceLeaseLiability", 100, "us-gaap:OtherNoncurrentLiabilitiesMember", taxonomy="abc")],  # extension
    [fact("FinanceLeaseLiability", 100, end=date(2025, 6, 30)),
     fact("FinanceLeaseLiability", 100, "us-gaap:OtherNoncurrentLiabilitiesMember", end=date(2025, 6, 30))],
])
def test_finance_lease_split_refuses_what_it_cannot_prove(facts):
    assert nz.finance_lease_split(facts, D) is None


def test_finance_lease_split_tolerance_is_half_a_percent():
    base = [fact("FinanceLeaseLiability", 1000), fact("FinanceLeaseLiability", 100, "us-gaap:OtherCurrentLiabilitiesMember")]
    assert nz.finance_lease_split(base + [fact("FinanceLeaseLiability", 905, "us-gaap:OtherNoncurrentLiabilitiesMember")], D)
    assert nz.finance_lease_split(base + [fact("FinanceLeaseLiability", 906, "us-gaap:OtherNoncurrentLiabilitiesMember")],
                                  D) is None


def test_complete_noncurrent_debt_only_fills_the_gap():
    facts = [fact("FinanceLeaseLiability", 66_594),
             fact("FinanceLeaseLiability", 4_290, "us-gaap:OtherCurrentLiabilitiesMember"),
             fact("FinanceLeaseLiability", 62_304, "us-gaap:OtherNoncurrentLiabilitiesMember")]
    gap = nz.DebtResult(106_888, "excl_finance_leases", "A", D, (), None, 31_067)
    done = nz.complete_noncurrent_debt(gap, facts, D)
    assert (done.noncurrent, done.noncurrent_source, done.value) == (93_371, "instance_dimensional", 106_888)
    known = nz.DebtResult(1, "excl_finance_leases", "A", D, (), 5, 3)
    assert nz.complete_noncurrent_debt(known, facts, D) is known
    incl = nz.DebtResult(1, "incl_finance_leases", "A", D, (), None, None)
    assert nz.complete_noncurrent_debt(incl, facts, D) is incl
    assert nz.complete_noncurrent_debt(gap, [], D) is gap


# ------------------------------------------------------------------ dette : voie 3 (amendement)

def test_debt_route_3_sums_noncurrent_components():
    """Rubrik FY2026 : 'Convertible senior notes, net' 1 130 721 k$ = ConvertibleLongTermNotesPayable."""
    d = _debt({"ConvertibleLongTermNotesPayable": 1_130.7, "OtherLongTermDebtNoncurrent": 0,
               "SeniorLongTermNotes": 50, "LongTermDebtCurrent": 5, "OperatingLeaseLiability": 37})
    assert (d.value, d.method, d.noncurrent) == (pytest.approx(1_185.7), "noncurrent_components", pytest.approx(1_180.7))


def test_debt_route_3_counts_an_alternative_family_once_or_refuses():
    assert _debt({"ConvertibleLongTermNotesPayable": 100, "ConvertibleDebtNoncurrent": 100}).value == 100
    d = _debt({"ConvertibleLongTermNotesPayable": 100, "ConvertibleDebtNoncurrent": 90})
    assert (d.value, d.method) == (None, "ambiguous_components")


def test_debt_route_3_never_overrides_a_total_noncurrent_line():
    d = _debt({"LongTermDebtNoncurrent": 100, "ConvertibleLongTermNotesPayable": 40})
    assert (d.value, d.method) == (100, "excl_finance_leases")
    d = _debt({"LongTermDebtAndCapitalLeaseObligations": 100, "ConvertibleLongTermNotesPayable": 40})
    assert (d.value, d.method) == (100, "incl_finance_leases")


def test_debt_route_3_adds_finance_leases_like_route_1():
    d = _debt({"LongTermLineOfCredit": 20, "FinanceLeaseLiability": 9, "FinanceLeaseLiabilityCurrent": 2})
    assert (d.value, d.noncurrent) == (29, 27)


def test_debt_route_3_includes_current_convertibles_nvda_fy2016():
    """NVIDIA FY2016 : ConvertibleDebtNoncurrent 0, ConvertibleDebtCurrent 1 413, LongTermDebt 1 413."""
    d = _debt({"ConvertibleDebtNoncurrent": 0, "ConvertibleDebtCurrent": 1413, "LongTermDebt": 1413})
    assert (d.value, d.method, d.noncurrent) == (1413, "noncurrent_components", 0)


def test_debt_route_3_refuses_when_components_miss_the_total():
    d = _debt({"ConvertibleDebtNoncurrent": 0, "LongTermDebt": 1413})
    assert (d.value, d.method) == (None, "components_disagree_with_total")
    d = _debt({"ConvertibleDebtNoncurrent": 1000, "LongTermDebt": 1004})        # 0.4 % : tolere
    assert d.value == 1000
    d = _debt({"ConvertibleDebtNoncurrent": 1000, "LongTermDebt": 1006})        # 0.6 % : refuse
    assert d.method == "components_disagree_with_total"


# ------------------------------------------------------------------ absent ou zero (instance)

def _inst(name, value, end=date(2025, 12, 31), dims=(), unit="USD", start=None, taxonomy="us-gaap"):
    from value_machine.providers.sec_edgar.instance import InstanceFact
    return InstanceFact(name, taxonomy, value, unit, start, end, dims)


BS_END = date(2025, 12, 31)


def test_no_borrowings_when_the_instance_has_none_or_only_zeros():
    facts = [_inst("LongTermDebt", 0.0), _inst("LineOfCredit", 0.0),                 # Powell, Meta
             _inst("AvailableForSaleSecuritiesDebtSecuritiesCurrent", 9e9),             # titres, pas dette
             _inst("LineOfCreditFacilityMaximumBorrowingCapacity", 7e8),                # capacite, pas dette
             _inst("LongTermDebt", 5e8, dims=(("us-gaap:X", "us-gaap:Y"),)),            # dimensionnel : ignore
             _inst("LongTermDebt", 5e8, end=date(2024, 12, 31))]                        # autre date
    assert nz.no_borrowings_reported(facts, BS_END)


@pytest.mark.parametrize("name", ["LongTermDebt", "ConvertibleNotesPayable", "SeniorNotes",
                                  "DebtInstrumentFaceAmount", "CommercialPaper", "TermLoanBorrowings"])
def test_any_nonzero_borrowing_fact_blocks_the_zero(name):
    assert not nz.no_borrowings_reported([_inst(name, 1.0)], BS_END)
    assert not nz.no_borrowings_reported([_inst(name, 1.0, taxonomy="http://example.com/ext")], BS_END)


def test_no_securities_reported():
    assert nz.no_securities_reported([_inst("ShortTermInvestments", 0.0), _inst("Cash", 5.0)], BS_END)
    for name in ("ShortTermInvestments", "MarketableSecuritiesCurrent", "TimeDeposits",
                 "CashCashEquivalentsAndMarketableSecurities"):
        assert not nz.no_securities_reported([_inst(name, 3.0)], BS_END)


def test_debt_in_filing_with_proof_of_no_borrowings_keeps_finance_leases():
    """Everpure FY2026 : aucun emprunt, location-financement 2.9 M$."""
    d = _debt({"FinanceLeaseLiability": 2.9, "FinanceLeaseLiabilityCurrent": 1.0}, no_borrowings=True)
    assert (d.value, d.method, d.noncurrent) == (pytest.approx(2.9), "none_reported_instance", pytest.approx(1.9))
    assert _debt({"FinanceLeaseLiability": 2.9}).method == "unavailable"
    assert _debt({"LongTermDebtNoncurrent": 10}, no_borrowings=True).method == "excl_finance_leases"


def _components_sum_to_value(d):
    return sum(v for _, v in d.components) == pytest.approx(d.value)


def test_debt_components_route1_sum_to_value_and_name_the_finance_lease():
    d = _debt({"LongTermDebtNoncurrent": 100, "LongTermDebtCurrent": 10, "FinanceLeaseLiability": 7,
               "CommercialPaper": 3})
    assert dict(d.components) == {"LongTermDebtNoncurrent": 100, "LongTermDebtCurrent": 10,
                                  "FinanceLeaseLiability": 7, "CommercialPaper": 3}
    assert d.method == "excl_finance_leases" and _components_sum_to_value(d)


def test_debt_components_untagged_parts_appear_with_zero():
    d = _debt({"LongTermDebtNoncurrent": 100})
    comps = dict(d.components)
    assert comps["ShortTermBorrowings|CommercialPaper"] == 0.0 and comps["FinanceLeaseLiability"] == 0.0
    assert set(d.assumed_zero) <= set(comps) and _components_sum_to_value(d)


def test_debt_components_route2_sum_to_value():
    d = _debt({"LongTermDebtAndCapitalLeaseObligations": 100,
               "LongTermDebtAndCapitalLeaseObligationsCurrent": 12, "ShortTermBorrowings": 4})
    assert d.method == "incl_finance_leases" and _components_sum_to_value(d)
    assert dict(d.components)["LongTermDebtAndCapitalLeaseObligationsCurrent"] == 12
    d = _debt({"LongTermDebtAndCapitalLeaseObligations": 100, "LongTermDebtCurrent": 10,
               "FinanceLeaseLiabilityCurrent": 2})
    assert _components_sum_to_value(d) and dict(d.components)["FinanceLeaseLiabilityCurrent"] == 2


def test_debt_components_route3_list_sub_elements_and_current_parts():
    d = _debt({"SeniorLongTermNotes": 80, "OtherLongTermDebtNoncurrent": 20, "UnsecuredDebtCurrent": 5,
               "LongTermDebtCurrent": 1})
    assert d.method == "noncurrent_components" and d.value == 106
    comps = dict(d.components)
    assert comps["SeniorLongTermNotes"] == 80 and comps["OtherLongTermDebtNoncurrent"] == 20
    assert comps["UnsecuredDebtCurrent"] == 5 and _components_sum_to_value(d)


def test_debt_components_amendment2_and_later_filing_survive():
    d = _debt({"FinanceLeaseLiability": 2.9, "FinanceLeaseLiabilityCurrent": 1.0}, no_borrowings=True)
    assert d.method == "none_reported_instance" and _components_sum_to_value(d)
    assert dict(d.components)["FinanceLeaseLiability"] == 2.9
    # revue : le zero non courant prouve par l'instance n'est pas un fait LongTermDebtNoncurrent
    assert dict(d.components)["none_reported_instance"] == 0.0
    assert "LongTermDebtNoncurrent" not in dict(d.components)
    cf = _bs({"A1": ("2025-02-01", {"LongTermDebtCurrent": 10}),
              "A2": ("2026-02-01", {"LongTermDebtNoncurrent": 100, "LongTermDebtCurrent": 10})})
    d = nz.debt_by_year(cf, {date(2024, 12, 31): ("A1", date(2025, 2, 1))})[date(2024, 12, 31)]
    assert d.method.endswith("_later_filing") and _components_sum_to_value(d)


def test_debt_components_empty_when_no_value():
    assert _debt({"LongTermDebtCurrent": 10}).components == ()


def test_googl_debt_components_sum_to_value_for_every_year(googl):
    from value_machine.quant import financials_10y as f10
    seen = 0
    for r in f10.build_financials(googl):
        d = r.debt
        if d is not None and d.value is not None:
            seen += 1
            assert sum(v for _, v in d.components) == pytest.approx(d.value)
            if d.method.startswith("excl_finance_leases"):
                assert "FinanceLeaseLiability" in dict(d.components)
    assert seen >= 5


def test_no_minority_interest_reported():
    assert nz.no_minority_interest_reported([], D)
    assert not nz.no_minority_interest_reported([fact("MinorityInterest", 5)], D)
    assert nz.no_minority_interest_reported([fact("MinorityInterest", 0)], D)
    # un fait dimensionnel ne bloque pas (non dimensionnel seulement, A5.3)
    assert nz.no_minority_interest_reported([fact("MinorityInterest", 5, "us-gaap:OtherMember")], D)
    # autre date : ignore
    assert nz.no_minority_interest_reported([fact("MinorityInterest", 5, end=date(2025, 6, 30))], D)
    # nom exact seulement
    assert nz.no_minority_interest_reported([fact("MinorityInterestOwnershipPercentage", 5)], D)


def test_no_preferred_reported():
    assert nz.no_preferred_reported([], D)
    assert not nz.no_preferred_reported([fact("PreferredStockValue", 3)], D)
    assert nz.no_preferred_reported([fact("PreferredStockSharesAuthorized", 1000)], D)
    assert nz.no_preferred_reported([fact("PreferredStockValue", 0)], D)
    assert nz.no_preferred_reported([fact("PreferredStockValue", 3, "us-gaap:OtherMember")], D)


def test_no_preferred_ignores_other_dates_units_and_non_value_names():
    assert nz.no_preferred_reported([fact("PreferredStockValue", 3, end=date(2025, 6, 30))], D)
    assert nz.no_preferred_reported([fact("PreferredStockValue", 3, unit="EUR")], D)
    assert nz.no_preferred_reported([fact("PreferredStockSharesIssued", 3)], D)          # sans "Value"
    assert nz.no_preferred_reported([fact("CommonStockValue", 3)], D)                    # sans "PreferredStock"
    assert not nz.no_preferred_reported([fact("PreferredStockValueOutstanding", 3)], D)
    assert not nz.no_preferred_reported([fact("TemporaryEquityPreferredStockValue", 3)], D)  # nom contenant
    assert not nz.no_preferred_reported([fact("PreferredStockValue", -3)], D)           # != 0, pas > 0


def test_no_minority_interest_ignores_other_units_and_negative_blocks():
    assert nz.no_minority_interest_reported([fact("MinorityInterest", 5, unit="EUR")], D)
    assert not nz.no_minority_interest_reported([fact("MinorityInterest", -5)], D)


# ------------------------------------------------------------------ dette courante DebtCurrent (REGISTER 0.1.21, S29.1-S29.3)

NC, LTC, CP, STB, FL, FLC = ("LongTermDebtNoncurrent", "LongTermDebtCurrent", "CommercialPaper", "ShortTermBorrowings",
                             "FinanceLeaseLiability", "FinanceLeaseLiabilityCurrent")
INCL = "LongTermDebtAndCapitalLeaseObligations"


P = {"current_debt_proven": True}      # preuve S29.11.1 (b) donnee par l'appelant (structure du bilan)


@pytest.mark.parametrize("tags, kw, value, note, comps", [
    ({NC: 100, "DebtCurrent": 30}, P, 130, None, {NC: 100, "DebtCurrent": 30, FL: 0}),
    ({NC: 100, LTC: 10, "DebtCurrent": 30}, P, 130, None, {NC: 100, "DebtCurrent": 30, FL: 0}),          # Cisco
    ({NC: 100, LTC: 10, CP: 20, "DebtCurrent": 30}, P, 130, None, {NC: 100, LTC: 10, CP: 20, FL: 0}),     # egale : inchange
    ({NC: 100, LTC: 20, STB: 85, "DebtCurrent": 85}, P, 205, "current_debt_disagrees",
     {NC: 100, LTC: 20, STB: 85, FL: 0}),                                                                  # J&J
    ({NC: 100, LTC: 10, "DebtCurrent": 0}, P, 110, None,
     {NC: 100, LTC: 10, FL: 0, "ShortTermBorrowings|CommercialPaper": 0}),
    ({NC: 100, FL: 7, "DebtCurrent": 30}, P, 137, "current_debt_may_include_leases", {NC: 100, "DebtCurrent": 30, FL: 7}),
    ({INCL: 100, FLC: 2, "DebtCurrent": 30}, P, 130, None, {INCL: 100, "DebtCurrent": 30}),               # Boeing
    ({"ConvertibleDebtNoncurrent": 100, "DebtCurrent": 30}, P, 130, None,
     {"ConvertibleDebtNoncurrent": 100, "DebtCurrent": 30, FL: 0}),
    ({NC: 100}, {}, 100, None, {NC: 100, LTC: 0, FL: 0, "ShortTermBorrowings|CommercialPaper": 0}),
    # S29.11.1 : sans preuve, rien ne change
    ({NC: 100, LTC: 10, "DebtCurrent": 30}, {}, 110, "current_debt_unproven",
     {NC: 100, LTC: 10, FL: 0, "ShortTermBorrowings|CommercialPaper": 0}),
    # preuve (a) : total publie = c + part non courante
    ({NC: 100, LTC: 10, "DebtCurrent": 30, "DebtLongtermAndShorttermCombinedAmount": 130}, {}, 130, None,
     {NC: 100, "DebtCurrent": 30, FL: 0}),
    ({NC: 100, "DebtCurrent": 30, "DebtAndCapitalLeaseObligations": 130.6}, {}, 130, None, {NC: 100, "DebtCurrent": 30, FL: 0}),
    ({NC: 100, "DebtCurrent": 30, "LongTermDebt": 131}, {}, 100, "current_debt_unproven",
     {NC: 100, LTC: 0, FL: 0, "ShortTermBorrowings|CommercialPaper": 0}),                               # 0,8 % : hors tolerance
    # Chevron : sous-total avant reclassement, aucun total ne concorde
    ({INCL: 39_781, LTC: 2_345, FLC: 786, STB: 977, "DebtCurrent": 10_918,
      "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities": 39_781}, {}, 43_889, "current_debt_unproven",
     {INCL: 39_781, LTC: 2_345, FLC: 786, STB: 977}),
    ({INCL: 100, "DebtCurrent": 30, "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities": 130}, {}, 130, None,
     {INCL: 100, "DebtCurrent": 30}),
    ({"ConvertibleDebtNoncurrent": 100, "DebtCurrent": 30, "DebtLongtermAndShorttermCombinedAmount": 130}, {}, 130, None,
     {"ConvertibleDebtNoncurrent": 100, "DebtCurrent": 30, FL: 0}),
])
def test_current_debt_resolution(tags, kw, value, note, comps):
    d = _debt(tags, **kw)
    assert (d.value, d.note) == (value, note)
    assert dict(d.components) == comps
    assert sum(v for _, v in d.components) == d.value


def test_current_debt_replaced_parts_leave_assumed_zero():
    d = _debt({NC: 100, "DebtCurrent": 30}, **P)
    assert d.assumed_zero == (FL,)
    assert d.method == "excl_finance_leases"


def test_current_debt_conflict_changes_nothing_and_says_so():
    gaap = {NC: [100], "Liabilities": [1], "DebtCurrent": [30, 31]}
    cf = px.load_company_facts({"facts": {"us-gaap": {
        tag: {"units": {"USD": [{"val": v, "end": END, "filed": "2025-02-01", "form": "10-K", "accn": "A1",
                                 "fy": 2024, "fp": "FY"} for v in vals]}} for tag, vals in gaap.items()}}})
    d = nz.debt_in_filing(cf, date(2024, 12, 31), "A1", date(2025, 2, 1))
    assert (d.value, d.note) == (100, "current_debt_conflict")


def test_debt_without_current_debt_tag_has_no_note():
    assert _debt({NC: 100}).note is None


def test_current_debt_never_read_from_another_filing():
    cf = _bs({"A1": ("2025-02-01", {NC: 100}), "A2": ("2025-03-01", {NC: 100, "DebtCurrent": 30})})
    d = nz.debt_in_filing(cf, date(2024, 12, 31), "A1", date(2025, 2, 1))
    assert d.value == 100


@pytest.mark.parametrize("parts, c, out, note", [
    ((("a", 10.0), ("b", 20.0)), 30.0, (("a", 10.0), ("b", 20.0)), None),
    ((("a", 10.0),), 30.0, (("DebtCurrent", 30.0),), None),
    ((("a", 40.0),), 30.0, (("a", 40.0),), "current_debt_disagrees"),
    ((("a", 10.0),), None, (("a", 10.0),), None),
    ((("a", 10.0),), 0.0, (("a", 10.0),), None),
    ((("a", 100.0),), 100.4, (("a", 100.0),), None),      # dans la tolerance de 0,5 %
    ((("a", 100.0),), 100.6, (("DebtCurrent", 100.6),), None),
    ((("a", 100.4),), 100.0, (("a", 100.4),), None),
])
def test_resolve_current_debt(parts, c, out, note):
    assert nz.resolve_current_debt(parts, c) == (out, note)


def test_net_cash_excl_finance_leases_removes_the_lease_kept_in_components():
    from value_machine.quant import graham_metrics as gm
    d = _debt({NC: 100, FL: 7, "DebtCurrent": 30}, **P)

    class R:
        debt = d

        def __getitem__(self, k):
            return 500.0
    assert gm.net_cash_excl_finance_leases(R(), debt_of=lambda r: r.debt.value).value == 500 - (137 - 7)


def test_a_conflicting_proof_total_is_not_a_proof():
    gaap = {NC: [100], "Liabilities": [1], "DebtCurrent": [30], "DebtLongtermAndShorttermCombinedAmount": [130, 140]}
    cf = px.load_company_facts({"facts": {"us-gaap": {
        tag: {"units": {"USD": [{"val": v, "end": END, "filed": "2025-02-01", "form": "10-K", "accn": "A1",
                                 "fy": 2024, "fp": "FY"} for v in vals]}} for tag, vals in gaap.items()}}})
    d = nz.debt_in_filing(cf, date(2024, 12, 31), "A1", date(2025, 2, 1))
    assert (d.value, d.note) == (100, "current_debt_unproven")


# ------------------------------------------------------------------ preuve par la structure (S29.11.1 b)

def _role(*arcs):
    from value_machine.providers.sec_edgar.calculation import Arc, Role
    return Role("r", tuple(Arc(p, c, 1.0, prohibited) for p, c, prohibited in arcs))


@pytest.mark.parametrize("arcs, proven", [
    ((("us-gaap:LiabilitiesCurrent", "us-gaap:DebtCurrent", False),), True),
    ((("us-gaap:DebtLongtermAndShorttermCombinedAmount", "us-gaap:DebtCurrent", False),), True),
    ((("us-gaap:DebtAndCapitalLeaseObligations", "us-gaap:DebtCurrent", False),), True),
    ((("us-gaap:LiabilitiesCurrent", "us-gaap:DebtCurrent", True),), False),          # arc interdit
    ((("us-gaap:Liabilities", "us-gaap:DebtCurrent", False),), False),
    ((("us-gaap:LiabilitiesCurrent", "us-gaap:ShortTermBorrowings", False),), False),  # Chevron
])
def test_current_debt_in_structure(arcs, proven):
    assert nz.current_debt_in_structure([_role(*arcs)]) is proven


def test_current_debt_in_structure_without_structure():
    assert nz.current_debt_in_structure(None) is False and nz.current_debt_in_structure([]) is False


# ------------------------------------------------------------------ location-financement deja dans la dette (S29.11.2)

FLNC = "FinanceLeaseLiabilityNoncurrent"
IN = {"current": ("LongTermDebtCurrent",), "noncurrent": ("LongTermDebtNoncurrent",)}
OUT = {"current": ("OtherLiabilitiesCurrent",), "noncurrent": ("OtherLiabilitiesNoncurrent",)}
BASE = {NC: 100, LTC: 10, FL: 7, FLC: 2}


@pytest.mark.parametrize("tags, loc, value, inside, note, noncurrent", [
    (BASE, None, 117, None, None, 105),
    (BASE, IN, 110, 7, None, 100),
    (BASE, OUT, 117, None, None, 105),
    (BASE, {"total": ("LongTermDebtNoncurrent", "LongTermDebtCurrent")}, 110, 7, None, 100),
    (BASE, {"current": ("LongTermDebtCurrent",), "noncurrent": ("OtherLiabilitiesNoncurrent",)}, 115, 2, None, 105),
    (BASE, {"current": ("OtherLiabilitiesCurrent",), "noncurrent": ("LongTermDebtNoncurrent",)}, 112, 5, None, 100),
    (BASE, {"current": ("LongTermDebtCurrent", "OtherLiabilitiesCurrent"), "noncurrent": ("LongTermDebtNoncurrent",)},
     117, None, "finance_lease_location_unclear", 105),
    (BASE, {"current": None, "noncurrent": ("LongTermDebtNoncurrent",)}, 117, None, "finance_lease_location_unclear", 105),
    ({NC: 100, LTC: 10, FL: 7}, {"current": ("LongTermDebtCurrent",), "noncurrent": ("OtherLiabilitiesNoncurrent",)},
     117, None, "finance_lease_location_unclear", None),                       # part courante inconnue
    ({NC: 100, LTC: 10, FL: 7}, IN, 110, 7, None, 100),                          # les deux parts : le total suffit (revue 0.1.21 : dette LT = emprunts)
    ({NC: 100, FL: 7, FLC: 2}, IN, 102, 5, None, 100),                           # LongTermDebtCurrent non balise : seule la part non courante est dedans
    ({NC: 100, LTC: 10, FL: 7, FLC: 2}, {"current": ("LongTermDebtCurrent",)}, 115, 2, None, 105),   # liste absente pour une part
    ({NC: 100, LTC: 10, FL: 7, FLC: 2}, {"current": ("ext:FinanceLeaseObligationsCurrent",)}, 117, None, None, 105),
])
def test_finance_leases_already_inside_debt(tags, loc, value, inside, note, noncurrent):
    d = _debt(tags, lease_locations=loc)
    assert (d.value, d.leases_inside, d.note, d.noncurrent) == (value, inside, note, noncurrent)
    assert sum(v for _, v in d.components) == d.value


def test_lease_location_follows_the_replaced_current_debt():
    # NIQ : part courante DebtCurrent prouvee, location-financement classee dans DebtCurrent et la dette LT
    d = _debt({NC: 3_502.6, "DebtCurrent": 107.5, FL: 69.7, "DebtLongtermAndShorttermCombinedAmount": 3_610.1},
              lease_locations={"current": ("DebtCurrent",), "noncurrent": ("LongTermDebtNoncurrent",),
                               "total": ("LongTermDebtNoncurrent",)})
    assert d.value == pytest.approx(3_610.1) and d.leases_inside == pytest.approx(69.7)


def test_incl_route_ignores_lease_locations():
    d = _debt({INCL: 100, FLC: 2}, lease_locations=IN)
    assert (d.value, d.leases_inside) == (102, None)


def test_net_cash_excl_finance_leases_also_removes_leases_inside_debt():
    from value_machine.quant import graham_metrics as gm
    d = _debt(BASE, lease_locations=IN)

    class R:
        debt = d

        def __getitem__(self, k):
            return 500.0
    assert gm.net_cash_excl_finance_leases(R(), debt_of=lambda r: r.debt.value).value == 500 - (110 - 7)


def test_component_order_is_unchanged_from_0120_when_nothing_is_replaced():
    d = _debt({NC: 100, LTC: 10, FL: 7, CP: 3})
    assert [n for n, _ in d.components] == [NC, LTC, FL, CP]


def test_component_order_when_debt_current_replaces_the_parts():
    d = _debt({NC: 100, LTC: 10, FL: 7, "DebtCurrent": 30}, **P)
    assert [n for n, _ in d.components] == [NC, "DebtCurrent", FL]


def test_noncurrent_lease_inside_the_debt_is_not_added_when_only_the_total_is_tagged():
    """Revue finale 0.1.21 : total de location-financement seul balise, les deux parts dedans -> dette LT non courante = emprunts."""
    d = _debt({NC: 1000, LTC: 100, FL: 50}, lease_locations={"total": ("LongTermDebtNoncurrent", "LongTermDebtCurrent")})
    assert (d.value, d.leases_inside, d.noncurrent, d.noncurrent_excl_leases) == (1100, 50, 1000, 1000)
