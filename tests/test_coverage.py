"""Hold-out de couverture (REGISTER "Pre-Phase 5" A2) : univers, exclusions, tirage gele."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from value_machine import cli
from value_machine.quant import coverage as cv

ROOT = Path(__file__).resolve().parents[1]


def _private_report(*parts: str) -> Path:
    """Fichier de reports/ ; absent du depot public (donnees de recherche privees) -> skip."""
    path = ROOT.joinpath("reports", *parts)
    if not path.exists():
        pytest.skip("private research data not distributed")
    return path

WIKI = """intro {{NyseSymbol|XXX}} hors tableau
{| class="wikitable" id="constituents"
|-
![[Ticker symbol|Symbol]]
|-
|| {{NyseSymbol|MMM}}
|| [[3M]]
|-
|| {{NasdaqSymbol|AAPL}}
|-
|| {{BZX link|CBOE}}
|-
| {{NyseSymbol|BRK.B}}
|-
|| {{NyseSymbol|MMM}}
|}
{| id="other"
|-
|| {{NyseSymbol|ZZZ}}
|}"""


def test_parse_symbols_first_table_all_row_formats():
    assert cv.parse_symbols(WIKI) == ["MMM", "AAPL", "CBOE", "BRK.B"]


def test_archived_universe_has_503_symbols():
    text = _private_report("preh3", "sp500_wikipedia.txt").read_text(encoding="utf-8")
    assert len(cv.parse_symbols(text)) == 503


def test_seen_symbols_whole_words_and_keys():
    seen = cv.seen_symbols(["KO et CAT ; BRK.B ; pas cocacola ; AAPL."], ["MSFT"])
    assert {"KO", "CAT", "BRK.B", "AAPL", "MSFT"} <= seen and "COCACOLA" not in seen


def test_draw_deterministic_and_excludes_seen():
    syms = [f"S{i:03d}" for i in range(100)] + ["BRK.B"]
    a = cv.draw(syms, {"S001", "BRK-B"}, seed=7, n=20)
    assert a == cv.draw(list(reversed(syms)), {"S001", "BRK-B"}, seed=7, n=20)
    assert "S001" not in a and "BRK.B" not in a and len(set(a)) == 20


def test_frozen_draw_reproduces():
    d = json.loads(_private_report("preh3", "holdout_draw.json").read_text(encoding="utf-8"))
    assert d["seed"] == cv.SEED == 20261210 and len(d["drawn"]) == 20
    assert d["sec_symbols"] == [cv.sec_symbol(s) for s in d["drawn"]]


def _vr(n=10, miss=0, oe=1.0, cap=2.0, epv=3.0, g=0.1, g_reason=None, unknown=()):
    flags = SimpleNamespace(unknown=tuple(unknown), raised=(), flags=(1, 2, 3))
    buffett = SimpleNamespace(roic_total=SimpleNamespace(n=n, n_missing=miss))
    co = SimpleNamespace(ticker="X", rows=[SimpleNamespace(fiscal_year_end=date(2025, 12, 31))],
                         buffett=buffett, flags=flags)
    return SimpleNamespace(company=co, oe0=SimpleNamespace(value=oe, reason=None), market_cap=cap,
                           market_cap_reason=None, epv=SimpleNamespace(equity=epv, reason=None),
                           implied_growth=SimpleNamespace(value=g, reason=g_reason))


def test_complete_definition():
    assert cv.coverage_row(_vr())["complete"]
    assert cv.coverage_row(_vr(g=None, g_reason="above_bracket"))["complete"]
    for bad in (_vr(n=9, miss=1), _vr(oe=None), _vr(cap=None), _vr(epv=None),
                _vr(g=None, g_reason="non_positive_base"), _vr(unknown=("x",))):
        assert not cv.coverage_row(bad)["complete"]


def test_summarize_counts_errors_apart():
    rows = [cv.coverage_row(_vr()), cv.coverage_row(_vr(oe=None)), {"ticker": "E", "error": "x"}]
    s = cv.summarize(rows)
    assert (s["n_drawn"], s["n_processed"], s["n_errors"], s["complete"], s["oe0_known"]) == (3, 2, 1, 1, 1)


def test_cli_holdout_constants():
    assert cli.HOLDOUT_T == date(2026, 12, 7)
