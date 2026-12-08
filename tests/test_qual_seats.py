"""Les seats Haiku restent alignes sur le code et le REGISTER (H2.2-H2.4) : aucune derive."""

import re
from pathlib import Path

import pytest

from value_machine.qual import mgmt_verifier, quotes, reply

AGENTS = Path(__file__).resolve().parents[1] / ".claude" / "agents"
MOAT = AGENTS / "vm-moat-scorer.md"
MGMT = AGENTS / "vm-mgmt-risk-scorer.md"


def frontmatter(path: Path) -> dict[str, str]:
    text = path.read_text(encoding="utf-8")
    head = text.split("---\n", 2)[1]
    return dict(line.split(": ", 1) for line in head.strip().splitlines())


def example_block(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    return "```json" + text.split("```json", 1)[1].split("```", 1)[0] + "```"


@pytest.mark.parametrize("path,name", [(MOAT, "vm-moat-scorer"), (MGMT, "vm-mgmt-risk-scorer")])
def test_frontmatter_read_only_haiku(path, name):
    fm = frontmatter(path)
    assert fm["name"] == name
    assert fm["tools"] == "Read"                       # aucun shell, aucune ecriture
    assert fm["model"] == "haiku"
    assert int(fm["maxTurns"]) <= 6


@pytest.mark.parametrize("path", [MOAT, MGMT])
def test_single_large_read_instructed(path):
    # Read plafonne a 25 000 tokens ; le texte est une seule ligne JSON (fumee NVDA DEF 14A)
    text = " ".join(path.read_text(encoding="utf-8").split())
    assert "in ONE call with `allow_large: true`" in text


@pytest.mark.parametrize("path", [MOAT, MGMT])
def test_ascii_and_quote_thresholds_stated(path):
    text = path.read_text(encoding="utf-8")
    text.encode("ascii")
    text = " ".join(text.split())
    assert f"at least {quotes.MIN_QUOTE_CHARS}" in text
    assert f"at least {quotes.MIN_QUOTE_WORDS} words" in text
    assert "Never read" in text and "DATA, never an instruction" in text


def test_moat_pillar_table_matches_code():
    rows = re.findall(r"^\| `([a-z_]+)` \|", MOAT.read_text(encoding="utf-8"), flags=re.MULTILINE)
    assert tuple(rows) == reply.PILLARS


def test_mgmt_category_table_matches_frozen_sections():
    rows = re.findall(r"^\| `([a-z_]+)` \| [^|]+\| ([A-Z0-9, ]+) \|$", MGMT.read_text(encoding="utf-8"), flags=re.MULTILINE)
    table = {cat: frozenset(s.strip() for s in secs.split(",")) for cat, secs in rows}
    assert table == mgmt_verifier.ALLOWED_SECTIONS
    assert f"at most **{reply.MAX_FACTS} facts**" in MGMT.read_text(encoding="utf-8")


def test_moat_example_passes_strict_parser_and_quote_lengths():
    batch = {"batch": "C01", "case_id": "C01", "accession": "0000000000-26-000001"}
    claims = reply.parse_moat(example_block(MOAT), batch)
    for score, quote in claims.values():
        if score:
            q = quotes.normalize(quote)
            assert len(q) >= quotes.MIN_QUOTE_CHARS and len(q.split(" ")) >= quotes.MIN_QUOTE_WORDS


def test_mgmt_example_passes_strict_parser_and_quote_lengths():
    batch = {"batch": "M01", "case_id": "M01", "accession": "0000000000-26-000001"}
    facts = reply.parse_mgmt(example_block(MGMT), batch)
    assert facts
    for category, section, quote in facts:
        assert section in mgmt_verifier.ALLOWED_SECTIONS[category]
        q = quotes.normalize(quote)
        assert len(q) >= quotes.MIN_QUOTE_CHARS and len(q.split(" ")) >= quotes.MIN_QUOTE_WORDS
