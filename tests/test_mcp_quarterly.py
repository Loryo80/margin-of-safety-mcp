"""Bloc ``quarterly`` de vm_financials (4 trimestres et TTM) de bout en bout, hors reseau.

Emetteurs reels charges par la fabrique issuer_offline : msft_companyfacts.json.gz,
msft_filings.json, nvda_companyfacts.json.gz, nvda_filings.json, jpm_companyfacts.json.gz,
jpm_filings.json, chkp_companyfacts.json.gz, chkp_filings.json ; GOOGL par googl_offline
(googl_companyfacts.json.gz). Valeurs epinglees lues dans ces fixtures (extraits non modifies
des companyfacts SEC) et relues une fois contre les companyfacts bruts de la SEC.
"""
import json
import logging
from datetime import date

import pytest
from mcp_helpers import call

from value_machine import pipeline
from value_machine.mcp import tools_numbers
from value_machine.mcp.serialize import MAX_RESPONSE_CHARS
from value_machine.quant import financials_10y as f10
from value_machine.quant import quarterly

FIELDS = (*quarterly.FLOW_FIELDS, quarterly.FCF_FIELD, quarterly.SHARES_FIELD)
BASIS = ("unaudited 10-Q figures and audited 10-K figures; quarters derived as stated in "
         "method")


async def _fin(args):
    r = await call("vm_financials", args)
    assert not r.is_error, r.content
    return r.structured_content


def _null_has_reason(block):
    """Toute valeur nulle porte une raison non nulle (aucun 0 invente)."""
    for part in [*block["quarters"], *([block["ttm"]] if block["ttm"] else [])]:
        for f in FIELDS:
            if part[f] is None:
                assert part[f"{f}_reason"], (part["period_end"], f)
            else:
                assert part[f"{f}_reason"] is None and part[f"{f}_method"], (part["period_end"], f)


# ------------------------------------------------------------------ forme et cablage

def test_share_jump_ratio_is_the_frozen_split_guard():
    assert quarterly.SHARE_JUMP_RATIO == pipeline.SPLIT_GUARD_RATIO


def test_payload_of_missing_block_is_not_computed():
    assert tools_numbers.quarterly_payload(None) == {
        "basis": BASIS, "quarters": [], "ttm": None, "reason": "not_computed", "warnings": []}


def test_payload_shape_and_fiscal_year_end():
    q = quarterly.QValue
    vals = {f: q(None, "not_reported", None, ()) for f in FIELDS}
    vals["revenue"] = q(10.0, None, "ytd_difference", ("a-1", "a-2"))
    done = quarterly.Quarter(date(2024, 1, 1), 4, date(2024, 10, 1), date(2024, 12, 31), dict(vals), None)
    open_ = quarterly.Quarter(date(2025, 1, 1), 1, date(2025, 1, 1), date(2025, 3, 31), dict(vals), 5.0)
    ttm = quarterly.Ttm(date(2024, 10, 1), date(2025, 3, 31),
                        {f: q(None, "incomplete_quarters", None, ()) for f in FIELDS})
    block = quarterly.QuarterlyBlock((done, open_), ttm, None, ("share_count_jump",))
    p = tools_numbers.quarterly_payload(block, [(date(2024, 1, 1), date(2024, 12, 31))])
    assert list(p) == ["basis", "quarters", "ttm", "reason", "warnings"]
    assert p["basis"] == BASIS and p["reason"] is None and p["warnings"] == ["share_count_jump"]
    first = p["quarters"][0]
    assert list(first)[:5] == ["fiscal_year_start", "fiscal_year_end", "fiscal_quarter",
                               "period_start", "period_end"]
    assert list(first)[-2:] == ["diluted_shares_latest_basis", "diluted_shares_latest_basis_reason"]
    assert list(first)[-4:-2] == ["non_operating_gap", "non_operating_ratio"]
    assert first["fiscal_year_end"] == "2024-12-31" and first["fiscal_quarter"] == "Q4"
    assert first["revenue"] == 10.0 and first["revenue_method"] == "ytd_difference"
    assert first["revenue_sources"] == ["a-1", "a-2"] and first["revenue_reason"] is None
    assert first["net_income"] is None and first["net_income_reason"] == "not_reported"
    # exercice en cours : fin inconnue
    assert p["quarters"][1]["fiscal_year_end"] is None
    assert p["quarters"][1]["diluted_shares_latest_basis"] == 5.0
    assert p["quarters"][1]["diluted_shares_latest_basis_reason"] is None
    assert list(p["ttm"]) == ["period_start", "period_end",
                              *[f"{f}{s}" for f in FIELDS for s in ("", "_reason", "_method")], "non_operating_gap",
                              "non_operating_ratio"]
    assert json.dumps(p)


async def test_pipeline_error_leaves_report_and_logs(issuer_offline, monkeypatch, caplog):
    issuer_offline("MSFT")

    def boom(*a, **k):
        raise RuntimeError("broken quarter")
    monkeypatch.setattr(quarterly, "quarterly_block", boom)
    with caplog.at_level(logging.WARNING):
        rep = await pipeline.company_report("MSFT", as_of=date(2026, 2, 15))
    assert rep.quarterly is None and rep.rows
    assert any("quarterly" in r.getMessage() and "RuntimeError" in r.getMessage()
               for r in caplog.records)
    f = await _fin({"ticker": "MSFT", "as_of": "2026-02-15"})
    assert f["quarterly"] == {"basis": BASIS, "quarters": [], "ttm": None,
                              "reason": "not_computed", "warnings": []}
    assert f["rows"]


async def test_pipeline_fiscal_years_are_point_in_time(issuer_offline, monkeypatch):
    issuer_offline("MSFT")
    seen = {}
    real = quarterly.quarterly_block

    def spy(cf, **kw):
        seen.update(kw)
        return real(cf, **kw)
    monkeypatch.setattr(quarterly, "quarterly_block", spy)
    await pipeline.company_report("MSFT", as_of=date(2026, 2, 15))
    assert seen["t"] == date(2026, 2, 15)
    assert seen["fiscal_years"][-1] == (date(2024, 7, 1), date(2025, 6, 30))
    assert seen["last_annual_form"] == "10-K"
    assert seen["annual_shares_latest_basis"][date(2025, 6, 30)] is not None


# ------------------------------------------------------------------ emetteurs reels

async def test_msft_four_quarters_to_december(issuer_offline):
    issuer_offline("MSFT")
    # 10-Q du trimestre clos le 2025-12-31 depose le 2026-01-28
    b = (await _fin({"ticker": "MSFT", "as_of": "2026-02-15"}))["quarterly"]
    # S32.2 : le T2 de l'exercice 2026 a un resultat net (38,458 Md$) juste au-dessus de l'operationnel (38,275) : 1,005x, pas un ecart
    assert b["reason"] is None and b["warnings"] == [] and b["basis"] == BASIS
    qs = b["quarters"]
    assert [x["non_operating_gap"] for x in qs] == [False, False, False, False] and b["ttm"]["non_operating_gap"] is False
    assert qs[3]["non_operating_ratio"] == pytest.approx(38.458 / 38.275, abs=1e-3)
    assert [(x["fiscal_quarter"], x["period_start"], x["period_end"]) for x in qs] == [
        ("Q3", "2025-01-01", "2025-03-31"), ("Q4", "2025-04-01", "2025-06-30"),
        ("Q1", "2025-07-01", "2025-09-30"), ("Q2", "2025-10-01", "2025-12-31")]
    assert [x["fiscal_year_end"] for x in qs] == ["2025-06-30", "2025-06-30", None, None]
    assert [x["revenue"] for x in qs] == [70066e6, 76441e6, 77673e6, 81273e6]
    assert [x["revenue_method"] for x in qs] == ["reported_3m", "fy_minus_9m", "reported_3m", "reported_3m"]
    assert qs[-1]["revenue_sources"] == ["0001193125-26-027207"]
    assert qs[1]["revenue_sources"] == ["0000950170-25-100235", "0000950170-25-061046"]
    assert qs[1]["diluted_shares"] is None
    assert qs[1]["diluted_shares_reason"] == "not_derivable_from_cumulative"
    t = b["ttm"]
    assert (t["period_start"], t["period_end"]) == ("2025-01-01", "2025-12-31")
    assert t["revenue"] == pytest.approx(sum(x["revenue"] for x in qs))
    assert t["revenue"] == 305453e6 and t["revenue_method"] == "sum_of_4_quarters"
    assert t["diluted_shares"] == 7460e6 and t["diluted_shares_method"] == "latest_quarter"
    _null_has_reason(b)


async def test_msft_q4_on_day_of_annual_report(issuer_offline):
    issuer_offline("MSFT")
    # 10-K de l'exercice clos le 2026-06-30 depose le 2026-07-29
    b = (await _fin({"ticker": "MSFT", "as_of": "2026-07-29"}))["quarterly"]
    last = b["quarters"][-1]
    assert (last["fiscal_quarter"], last["period_start"], last["period_end"]) == (
        "Q4", "2026-04-01", "2026-06-30")
    assert last["fiscal_year_end"] == "2026-06-30"
    assert last["revenue"] == 90007e6 and last["revenue_method"] == "fy_minus_9m"
    t = b["ttm"]
    assert (t["period_start"], t["period_end"]) == ("2025-07-01", "2026-06-30")
    assert t["revenue"] == 331839e6
    assert t["diluted_shares"] == 7453e6
    assert t["diluted_shares_method"] == "fiscal_year_weighted_average"
    _null_has_reason(b)


async def test_googl_quarter_to_march(googl_offline):
    b = (await _fin({"ticker": "GOOGL", "as_of": "2025-06-30"}))["quarterly"]
    qs = b["quarters"]
    assert len(qs) == 4
    assert (qs[-1]["fiscal_quarter"], qs[-1]["period_end"]) == ("Q1", "2025-03-31")
    assert qs[-1]["revenue"] == 90234e6 and qs[-1]["revenue_method"] == "reported_3m"
    assert b["ttm"]["revenue"] == 359713e6
    _null_has_reason(b)


def _ttm_is_sum_with_derived_q4(b, q4_end):
    qs = b["quarters"]
    assert len(qs) == 4
    q4 = next(x for x in qs if x["period_end"] == q4_end)
    assert q4["fiscal_quarter"] == "Q4" and q4["revenue_method"] == "fy_minus_9m"
    assert b["ttm"]["revenue"] is not None
    assert b["ttm"]["revenue"] == sum(x["revenue"] for x in qs)
    return q4


async def test_googl_q4_same_tag_pair_not_yet_filed(googl_offline):
    # T4 2021 : exercice premier depose sous "Revenues" (10-K du 2022-02-02), 9 mois sous
    # RevenueFromContract... ; l'exercice 2021 sous RevenueFromContract... n'est depose que le
    # 2023-02-03 (10-K suivant, qui sort le T4 2021 de la fenetre). Veille de ce depot : aucune
    # paire d'une meme balise connue -> mixed_tags (Point-in-Time, REGISTER 0.1.11 point 2)
    for as_of in ("2022-06-30", "2023-02-02"):
        b = (await _fin({"ticker": "GOOGL", "as_of": as_of}))["quarterly"]
        q4 = next(x for x in b["quarters"] if x["period_end"] == "2021-12-31")
        assert (q4["revenue"], q4["revenue_reason"]) == (None, "mixed_tags")
        assert (b["ttm"]["revenue"], b["ttm"]["revenue_reason"]) == (None, "incomplete_quarters")
        _null_has_reason(b)


async def test_nvda_q4_from_same_tag_pair(issuer_offline):
    issuer_offline("NVDA")
    # T4 de l'exercice clos le 2022-01-30 : exercice et 9 mois premiers deposes sous deux
    # balises ; une meme balise porte les deux cumuls des le 10-K du 2022-03-18 (REGISTER
    # 0.1.11, amendement 2) -> T4 et TTM connus
    b = (await _fin({"ticker": "NVDA", "as_of": "2022-06-30"}))["quarterly"]
    q4 = _ttm_is_sum_with_derived_q4(b, "2022-01-30")
    assert q4["revenue"] == 7643e6
    assert q4["revenue_sources"] == ["0001045810-22-000036", "0001045810-21-000163"]
    assert b["ttm"]["revenue"] == 29541e6
    _null_has_reason(b)


async def test_nvda_split_after_last_10k_raises_share_count_jump(issuer_offline):
    issuer_offline("NVDA")
    # split 10:1 en juin 2024, apres le 10-K du 2024-02-21 ; 10-Q du T2 (clos le 2024-07-28)
    # depose le 2024-08-28 : T1 avant split, T2 apres, aucun 10-K entre les deux
    b = (await _fin({"ticker": "NVDA", "as_of": "2024-09-15"}))["quarterly"]
    qs = b["quarters"]
    # trimestres de 52/53 semaines : dates publiees, jamais des fins de mois imposees
    assert [(x["fiscal_quarter"], x["period_start"], x["period_end"]) for x in qs] == [
        ("Q3", "2023-07-31", "2023-10-29"), ("Q4", "2023-10-30", "2024-01-28"),
        ("Q1", "2024-01-29", "2024-04-28"), ("Q2", "2024-04-29", "2024-07-28")]
    assert [x["diluted_shares"] for x in qs[2:]] == [2489e6, 24848e6]
    assert [x["diluted_shares_latest_basis"] for x in qs[2:]] == [2489e6, 24848e6]
    assert [x["diluted_shares_latest_basis_reason"] for x in qs] == [None] * 4
    assert b["warnings"] == ["share_count_jump"]
    assert b["ttm"]["revenue"] == 96307e6
    _null_has_reason(b)


async def test_nvda_after_annual_filing_showing_split(issuer_offline):
    issuer_offline("NVDA")
    # 10-K FY2025 (2025-02-26) montre le split de juin 2024 : les 10-Q deposes entre le 10-K
    # du 2024-02-21 et lui n'ont pas de base de split etablie (amendement 1) ; aucun faux saut
    b = (await _fin({"ticker": "NVDA", "as_of": "2025-03-15"}))["quarterly"]
    qs = b["quarters"]
    assert [(x["fiscal_quarter"], x["period_end"]) for x in qs] == [
        ("Q1", "2024-04-28"), ("Q2", "2024-07-28"), ("Q3", "2024-10-27"), ("Q4", "2025-01-26")]
    assert [x["diluted_shares"] for x in qs[:3]] == [2489e6, 24848e6, 24774e6]
    assert [x["diluted_shares_latest_basis"] for x in qs[:3]] == [None] * 3
    assert [x["diluted_shares_latest_basis_reason"] for x in qs[:3]] == ["split_basis_unknown"] * 3
    assert b["warnings"] == []
    t = b["ttm"]
    assert (t["diluted_shares"], t["diluted_shares_method"]) == (24804e6, "fiscal_year_weighted_average")
    _null_has_reason(b)


async def test_nvda_no_jump_before_post_split_10q(issuer_offline):
    issuer_offline("NVDA")
    # veille du 10-Q du T2 : dernier trimestre = T1 (avant split), aucun saut visible
    b = (await _fin({"ticker": "NVDA", "as_of": "2024-08-27"}))["quarterly"]
    assert b["quarters"][-1]["period_end"] == "2024-04-28"
    assert b["warnings"] == []


async def test_jpm_bank_block_present_with_reason(issuer_offline):
    issuer_offline("JPM")
    # JPM ne tague plus de chiffre d'affaires de la chaine revenue dans ses 10-Q depuis 2014 :
    # aucun cumul trimestriel de CA, donc aucun trimestre date
    f = await _fin({"ticker": "JPM", "as_of": "2026-11-20"})
    b = f["quarterly"]
    assert b == {"basis": BASIS, "quarters": [], "ttm": None, "reason": "no_quarterly_data",
                 "warnings": []}
    assert f["latest_10q"] is not None


async def test_chkp_foreign_filer_has_no_quarters(issuer_offline):
    issuer_offline("CHKP")
    b = (await _fin({"ticker": "CHKP", "as_of": "2026-06-30"}))["quarterly"]
    assert b["quarters"] == [] and b["ttm"] is None and b["reason"] == "foreign_annual_filer"


async def test_concise_and_detailed_share_the_block(issuer_offline):
    issuer_offline("MSFT")
    args = {"ticker": "MSFT", "as_of": "2026-02-15"}
    c = await _fin(args)
    d = await _fin({**args, "response_format": "detailed"})
    assert c["quarterly"] == d["quarterly"] and c["quarterly"]["quarters"]
    assert "truncated" not in c and "truncated" not in d
    assert len(json.dumps(c)) < MAX_RESPONSE_CHARS
    # rien du bloc n'entre dans les lignes annuelles
    assert all("quarterly" not in r for r in c["rows"])


# ------------------------------------------------------------------ SBC et FCF trimestriels (0.1.19, S24)

def test_pipeline_capex_confirmed_only_for_tagged_without_note():
    from datetime import date as d
    mk = lambda **kw: f10.FinancialYear(d(2025, 12, 31), {"capex": kw.pop("capex", 1.0)}, **kw)
    assert pipeline.capex_confirmed(mk(capex_method="tagged")) is True
    assert pipeline.capex_confirmed(mk(capex_method="tagged", capex_note="unconfirmed_line")) is False
    assert pipeline.capex_confirmed(mk(capex_method="tagged", capex_note="includes_investments")) is False
    assert pipeline.capex_confirmed(mk(capex_method="cash_flow_structure")) is False
    assert pipeline.capex_confirmed(mk(capex_method="cash_flow_structure_total")) is False
    assert pipeline.capex_confirmed(mk(capex_method=None, capex=None)) is False


async def test_msft_quarterly_fcf_and_sbc_in_the_payload(issuer_offline):
    issuer_offline("MSFT")
    b = (await _fin({"ticker": "MSFT", "as_of": "2026-02-15"}))["quarterly"]
    for x in b["quarters"] + [b["ttm"]]:
        assert {"sbc", "sbc_reason", "sbc_method", "fcf", "fcf_reason", "fcf_method"} <= set(x)
    ok = [x for x in b["quarters"] if x["fcf"] is not None]
    assert ok and all(x["fcf"] == pytest.approx(x["ocf"] - x["capex"]) and x["fcf_method"] == "ocf_minus_capex" for x in ok)
    assert "fcf_sources" in b["quarters"][0] and "sbc_sources" in b["quarters"][0]


# ------------------------------------------------------------------ signaux 0.1.22 (REGISTER S30.4 et S30.5)

def _gap_block(quarter_gap, ttm_gap, warnings):
    """Bloc a un trimestre ; ``*_gap`` = (resultat net, resultat operationnel)."""
    q = quarterly.QValue

    def vals(ni, oi):
        v = {f: q(None, "not_reported", None, ()) for f in FIELDS}
        v["net_income"], v["operating_income"] = q(ni, None, "reported_3m", ()), q(oi, None, "reported_3m", ())
        return v
    quarter = quarterly.Quarter(date(2025, 1, 1), 1, date(2025, 1, 1), date(2025, 3, 31), vals(*quarter_gap), None)
    return quarterly.QuarterlyBlock((quarter,), quarterly.Ttm(date(2024, 4, 1), date(2025, 3, 31), vals(*ttm_gap)),
                                    None, warnings)


def test_payload_shows_non_operating_gap_per_quarter_and_in_the_ttm():
    p = tools_numbers.quarterly_payload(_gap_block((112.2, 40.8), (30.0, 40.0), ("non_operating_gap",)))
    assert p["quarters"][0]["non_operating_gap"] is True and p["ttm"]["non_operating_gap"] is False
    assert p["warnings"] == ["non_operating_gap"]
    assert list(p["quarters"][0])[-4:] == ["non_operating_gap", "non_operating_ratio", "diluted_shares_latest_basis",
                                           "diluted_shares_latest_basis_reason"]
    assert list(p["ttm"])[-2:] == ["non_operating_gap", "non_operating_ratio"]
    assert p["quarters"][0]["non_operating_ratio"] == pytest.approx(112.2 / 40.8)
    unknown = tools_numbers.quarterly_payload(_gap_block((None, 40.8), (30.0, None), ()))
    assert unknown["quarters"][0]["non_operating_gap"] is None and unknown["ttm"]["non_operating_gap"] is None


def test_payload_of_a_financial_issuer_never_carries_the_gap():
    block = _gap_block((112.2, 40.8), (112.2, 40.8), ("share_count_jump", "non_operating_gap"))
    p = tools_numbers.quarterly_payload(block, financial=True)
    assert p["quarters"][0]["non_operating_gap"] is None and p["ttm"]["non_operating_gap"] is None
    assert p["warnings"] == ["share_count_jump"]


@pytest.mark.parametrize(("quarters_gap", "ttm_gap", "warns"), [
    ([False, False], False, False), ([None, None], None, False), ([False, True], False, True),
    ([False, False], True, True), ([False, None], None, False),
])
def test_block_warning_when_any_quarter_or_the_ttm_has_a_gap(quarters_gap, ttm_gap, warns):
    assert (quarterly.NON_OPERATING_GAP in quarterly.gap_warnings(quarters_gap, ttm_gap)) is warns


async def test_googl_first_quarter_2025_is_below_the_s32_2_threshold(googl_offline):
    b = (await _fin({"ticker": "GOOGL", "as_of": "2025-06-30"}))["quarterly"]
    # 34,5 contre 30,6 Md$ : 1,13x, sous 1,25x (S32.2) ; le signal de la 0.1.23 (S30.4) etait vrai ici
    assert [q["non_operating_gap"] for q in b["quarters"]] == [False, False, False, False]
    assert b["quarters"][3]["non_operating_ratio"] == pytest.approx(1.13, abs=0.01)
    assert b["ttm"]["non_operating_gap"] is False and b["warnings"] == []


# ttm_check (vm_valuation) : fcf des 12 derniers mois contre ocf - capex de l'exercice

def _ttm_block(fcf, reason=None):
    q = quarterly.QValue
    vals = {f: q(None, "not_reported", None, ()) for f in FIELDS}
    vals["fcf"] = q(fcf, reason, "sum_of_4_quarters" if fcf is not None else None, ())
    return quarterly.QuarterlyBlock((), quarterly.Ttm(date(2025, 4, 1), date(2026, 3, 31), vals), None, ())


def test_ttm_check_amazon_case():
    c = tools_numbers.ttm_check_payload(_ttm_block(-46.9e9), 139.5e9, 131.8e9)
    assert c == {"fcf_ttm": -46.9e9, "fcf_fiscal_year": pytest.approx(7.7e9), "period_end": "2026-03-31",
                 "differs": True, "reason": None, "sbc_ttm": None, "sbc_ttm_method": None, "fcf_after_sbc_ttm": None}
    assert tools_numbers.ttm_warnings(c) == ["ttm_differs_from_fiscal_year"]


def test_ttm_check_close_figures_do_not_warn():
    c = tools_numbers.ttm_check_payload(_ttm_block(90.0), 120.0, 20.0)
    assert (c["fcf_fiscal_year"], c["differs"], c["reason"]) == (100.0, False, None)
    assert tools_numbers.ttm_warnings(c) == []


@pytest.mark.parametrize(("block", "ocf", "capex", "reason"), [
    (None, 100.0, 10.0, "not_computed"),
    (quarterly.QuarterlyBlock((), None, "no_quarterly_data", ()), 100.0, 10.0, "no_quarterly_data"),
    (_ttm_block(None, "capex_not_confirmed"), 100.0, 10.0, "capex_not_confirmed"),
    (_ttm_block(None, None), 100.0, 10.0, "missing_input"),
    (_ttm_block(50.0), None, 10.0, "missing_input"),
    (_ttm_block(50.0), 100.0, None, "missing_input"),
])
def test_ttm_check_unknown_gives_a_reason_and_no_warning(block, ocf, capex, reason):
    c = tools_numbers.ttm_check_payload(block, ocf, capex)
    assert c["differs"] is None and c["reason"] == reason
    assert tools_numbers.ttm_warnings(c) == []


def test_ttm_check_two_null_flows_is_false_not_unknown():
    c = tools_numbers.ttm_check_payload(_ttm_block(0.0), 0.0, 0.0)     # S32.1 : deux flux nuls
    assert (c["differs"], c["reason"]) == (False, None) and tools_numbers.ttm_warnings(c) == []


async def test_financial_issuer_never_warns_on_the_gap_through_vm_financials(googl_offline, monkeypatch):
    async def financial(ticker):
        return ["financial_sector_out_of_model"]
    monkeypatch.setattr(tools_numbers, "_warnings", financial)
    b = (await _fin({"ticker": "GOOGL", "as_of": "2025-06-30"}))["quarterly"]
    assert [q["non_operating_gap"] for q in b["quarters"]] == [None] * 4 and b["ttm"]["non_operating_gap"] is None
    assert b["warnings"] == []
