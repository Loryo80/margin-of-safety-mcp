"""Grille Buffett v1 (REGISTER "Grille Buffett v1") : gel par sha256 et citations verifiees.

Chaque citation de la grille doit figurer mot a mot (normalisation de `qual.quotes`) dans une
ligne marquee [V] de la recherche sur la methode de Buffett.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from value_machine.qual import quotes

ROOT = Path(__file__).resolve().parents[1]
GRID = ROOT / "reference" / "buffett_grid.md"
RESEARCH = ROOT / "docs" / "research" / "2026-12-08-buffett-methode-donnees.md"
GRID_SHA256 = "faadaf11a5b4a5e1ee92b1933195a6903f2ac6434d0152301816d578939dba0c"
SECTIONS = {"1", "1A", "7", "DEF14A"}
# Recherche gardee privee (citations des lettres) : absente de la copie publique.
needs_research = pytest.mark.skipif(not RESEARCH.exists(), reason="private research notes not distributed")


def _rows(lines: list[str]) -> list[dict]:
    """Lignes d'un tableau Markdown (en-tete, separateur, donnees) -> dicts."""
    cells = [[c.strip() for c in ln.strip().strip("|").split("|")] for ln in lines]
    head = cells[0]
    return [dict(zip(head, c, strict=True)) for c in cells[2:]]


def load_grid(path: Path) -> tuple[list[dict], list[dict]]:
    """(questions, regles) : les deux tableaux du fichier, reperes par leur premiere colonne."""
    tables: list[list[str]] = []
    current: list[str] = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        if ln.lstrip().startswith("|"):
            current.append(ln)
        elif current:
            tables.append(current)
            current = []
    if current:
        tables.append(current)
    by_key = {t[0].strip().strip("|").split("|")[0].strip(): _rows(t) for t in tables}
    return by_key["qid"], by_key["rid"]


def test_grid_is_ascii_and_frozen():
    raw = GRID.read_bytes().replace(b"\r\n", b"\n")
    raw.decode("ascii")
    assert hashlib.sha256(raw).hexdigest() == GRID_SHA256


def test_questions_table():
    questions, _ = load_grid(GRID)
    assert [q["qid"] for q in questions] == [f"g{n:02d}" for n in range(1, 15)]
    for q in questions:
        assert q["question"].endswith("?") or q["qid"] == "g14"
        assert set(q["sections"].split()) <= SECTIONS


def test_every_question_has_a_rule_and_every_rule_a_question():
    questions, rules = load_grid(GRID)
    assert {r["qid"] for r in rules} == {q["qid"] for q in questions}
    assert len({r["rid"] for r in rules}) == len(rules)
    assert all(r["rid"].startswith(r["qid"] + ".") for r in rules)


@needs_research
def test_every_quote_is_verbatim_in_a_verified_line_of_the_research():
    _, rules = load_grid(GRID)
    verified = "\n".join(ln for ln in RESEARCH.read_text(encoding="utf-8").splitlines() if "[V]" in ln)
    hay = quotes.normalize(verified)
    for r in rules:
        assert quotes.check_quote(r["citation"], hay) is None, r["rid"]
        assert 1977 <= int(r["annee"]) <= 2014, r["rid"]


@needs_research
def test_one_changed_word_is_rejected():
    _, rules = load_grid(GRID)
    hay = quotes.normalize(RESEARCH.read_text(encoding="utf-8"))
    altered = rules[0]["citation"].replace("business", "company", 1)
    assert altered != rules[0]["citation"]
    assert quotes.check_quote(altered, hay) is not None
