"""Scorecard (REGISTER "Scorecard vm analyze") : 4 cadrans, aucun score, fiche mgmt seulement
si toutes ses parties sont au contrat, moat absent."""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from value_machine.qual import facts_sheet as fs
from value_machine.quant.red_flags import Flag, RedFlagReport
from value_machine.score import scorecard as sc

NAMES = ("auditor_change", "non_reliance", "rd_intensive", "ebit_discontinuity", "capex_surge",
         "debt_payback", "low_current_ratio", "debt_exceeds_ncav", "operating_lease_commitments", "net_dilution")


class _Row(SimpleNamespace):
    def __getitem__(self, key):
        return self.values.get(key)


def _row(year, split_factor=1.0, **values):
    return _Row(fiscal_year_end=date(year, 12, 31), original_filing_date=date(year + 1, 2, 1),
                debt_method="1", split_factor=None, eps_split_factor=split_factor, values=values)


def _vr(raised=(), cap=1e9, ig=0.1, ig_reason=None, last_eps=3.0, raw_close=20.0, split=2.0):
    flags = RedFlagReport(date(2025, 12, 31), tuple(
        Flag(n, "raised" if n in raised else "clear", 1.0, 2.0, "") for n in NAMES))
    rows = [_row(2023, 2.0, eps_diluted=2.0), _row(2024, 1.0, eps_diluted=4.0),
            _row(2025, 1.0, eps_diluted=last_eps, equity=5e8, current_assets=6e8, current_liabilities=2e8,
                 total_liabilities=4e8, preferred_stock=0.0, excess_cash=3e8, debt=1e8)]
    row = rows[-1]
    summ = SimpleNamespace(median=0.2, n=10, n_missing=0)
    co = SimpleNamespace(ticker="ACME", name="Acme", rows=rows, flags=flags,
                         buffett=SimpleNamespace(roic_total=summ, roic_ex_cash=summ,
                                                 dilution=SimpleNamespace(cagr=0.01)))
    return SimpleNamespace(company=co, t=date(2026, 12, 7), market_cap=cap, market_cap_reason=None, rf=0.045,
                           raw_close=raw_close, split_factor=split,
                           epv=SimpleNamespace(operations=2e9, equity=2.5e9, reason=None),
                           oe0=SimpleNamespace(value=1e8, reason=None),
                           oe_yield=SimpleNamespace(value=0.1, spread_vs_rf=0.055),
                           implied_growth=SimpleNamespace(value=ig, reason=ig_reason))


def _facts(ok=True):
    parts = (fs.Part("ACME-1A-1", "1A", fs.OK if ok else fs.FAILED, None, "a", None, 1),)
    facts = (fs.Fact("ACME-1A-1", "regulatory_legal", "1A", "Regulators sued us over our conduct in many markets"),
             fs.Fact("ACME-1A-1", "leverage_liquidity", "1A", "We carry substantial debt maturing within the next two years"))
    return fs.FactsSheet("ACME", "k", "p", parts, facts, {}, {})


def test_quadrants_and_no_score():
    card = sc.build(_vr(), _facts(), None)
    assert set(card["quadrants"]) == {1, 2, 3, 4}
    q = card["quadrants"]
    assert [f["category"] for f in q[1]["mgmt_facts"]] == ["regulatory_legal"]
    assert [f["category"] for f in q[3]["mgmt_facts"]] == ["leverage_liquidity"]
    assert [f["name"] for f in q[1]["flags"]] == list(sc.FLAGS_BY_QUADRANT[1])
    assert "moat" in q[2] and "absent" in q[2]["moat"]
    md = sc.render_md(card)
    assert md.isascii() and "Regulators sued us" in md
    for word in ("score =", "note :", "total :", "wide", "narrow"):
        assert word not in md.lower().replace("sans score", "").replace("aucune note", "").replace("aucun total", "")
    def keys(o):
        if isinstance(o, dict):
            return [str(k) for k in o] + [k for v in o.values() for k in keys(v)]
        if isinstance(o, list):
            return [k for v in o for k in keys(v)]
        return []
    assert not [k for k in keys(card) if any(w in k.lower() for w in ("score", "rank", "grade", "class"))]


def test_all_flags_assigned_once():
    flat = [n for v in sc.FLAGS_BY_QUADRANT.values() for n in v]
    assert sorted(flat) == sorted(NAMES)


def test_mgmt_hidden_when_part_failed_or_absent():
    card = sc.build(_vr(), _facts(ok=False), None)
    assert card["quadrants"][1]["mgmt_facts"] is None and not card["mgmt_sheet"]["shown"]
    assert "hors contrat" in card["mgmt_sheet"]["reason"]
    card = sc.build(_vr(), None, "batchs absents")
    assert card["mgmt_sheet"]["reason"] == "batchs absents"
    assert "fiche mgmt non affichee : batchs absents" in sc.render_md(card)


def test_exit_codes():
    assert sc.exit_code(sc.build(_vr(), None, "x")) == 0
    assert sc.exit_code(sc.build(_vr(raised=("capex_surge",)), None, "x")) == 1
    assert sc.exit_code(sc.build(_vr(cap=None), None, "x")) == 3
    assert sc.exit_code(sc.build(_vr(ig=None, ig_reason="above_bracket"), None, "x")) == 0
    assert sc.exit_code(sc.build(_vr(ig=None, ig_reason="non_positive_base"), None, "x")) == 3


def test_graham_measures_shown_without_verdict():
    card = sc.build(_vr(), None, "x")
    g3, g4 = card["quadrants"][3]["graham"], card["quadrants"][4]["graham"]
    assert (g3["net_cash"], g3["ncav"]) == (2e8, 2e8)
    assert g3["current_ratio"] == 3.0
    assert g4["ncav_to_cap"] == 0.2 and g4["net_cash_to_cap"] == 0.2
    # prix 20 x 2 = 40 ; BPA ajustes 1, 4, 3 -> moyenne 8/3 ; P/E 15 ; P/B 1e9 / 5e8 = 2 ; produit 30
    assert g4["pe"] == pytest.approx(15.0) and g4["pb"] == 2.0 and g4["pe_x_pb"] == pytest.approx(30.0)
    assert (g4["ncav_to_cap_reference"], g4["pe_x_pb_reference"]) == (1.5, 22.5)
    assert g4["rd_intensive"] == "clear"
    md = sc.render_md(card)
    assert md.isascii()
    assert "P/E Graham (BPA dilue moyen 3 ans) 15.00 x P/B 2.00 = 30.00 (repere publie 22.5" in md
    assert "NCAV / capitalisation 0.20 (repere publie 1.5" in md
    assert "cash net 200 M$" in md and "NCAV 200 M$" in md and "current ratio 3.00" in md
    # aucun booleen ni verdict sur ces mesures
    for blk in (g3, g4):
        assert not [k for k, v in blk.items() if isinstance(v, bool)]


def test_pe_split_after_last_10k():
    # cours brut 20, split de 2 apres le dernier 10-K : prix 40 -> P/E 15 ; sans split, brut 40 -> meme P/E
    for raw, split in ((20.0, 2.0), (40.0, 1.0)):
        g4 = sc.graham_blocks(_vr(raw_close=raw, split=split))[1]
        assert g4["pe"] == pytest.approx(15.0)
    assert sc.graham_blocks(_vr(raw_close=None))[1]["pe_reason"] == "missing_price"
    assert sc.graham_blocks(_vr(split=None))[1]["pe_reason"] == "missing_price"


def test_vm_value_shows_same_graham_lines():
    from value_machine import cli
    vr = _vr()
    vr.company.cik_padded = "0000000001"
    for k, v in dict(price_day=date(2026, 12, 4), raw_close=10.0, shares=1e8, shares_filed=date(2026, 2, 1),
                     split_factor=1.0, dgs10=(4.2, date(2026, 12, 3))).items():
        setattr(vr, k, v)
    out = cli.render_value(vr)
    assert out.isascii()
    assert "Graham : NCAV / capitalisation 0.20 (repere publie 1.5" in out
    assert "Graham : cash net 200 M$ ; current ratio 3.00 ; NCAV 200 M$" in out


def test_graham_never_changes_exit_code():
    # BPA dilue moyen <= 0 : P/E absent, raison affichee, code de sortie inchange
    card = sc.build(_vr(last_eps=-20.0), None, "x")
    g4 = card["quadrants"][4]["graham"]
    assert g4["pe"] is None and g4["pe_reason"] == "non_positive_earnings" and g4["pe_x_pb"] is None
    assert g4["pe_x_pb_reason"] == "non_positive_earnings" and g4["pb"] is not None
    assert sc.exit_code(card) == 0
    assert "(non_positive_earnings)" in sc.render_md(card)
    raised = sc.build(_vr(raised=("rd_intensive",), last_eps=-20.0), None, "x")
    assert raised["quadrants"][4]["graham"]["rd_intensive"] == "raised"
    assert "rd_intensive raised" in sc.render_md(raised)
    assert sc.exit_code(raised) == 1
