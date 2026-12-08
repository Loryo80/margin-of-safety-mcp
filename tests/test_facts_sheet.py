"""Fiche de faits mgmt/risques (REGISTER "Decision fiche mgmt", H2.8-M) : parties H2-A3,
seat fige, contrat, faits VERIFIES seuls, cadrans, attendus H2.8-M geles."""
from __future__ import annotations

import json
import shutil
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from value_machine import cli
from value_machine.providers.sec_edgar.sections import Cut
from value_machine.qual import batcher
from value_machine.qual import eval_runner as ev
from value_machine.qual import facts_sheet as fs

ROOT = Path(__file__).resolve().parents[1]
SEAT_PATH = ROOT / ".claude" / "agents" / "vm-mgmt-risk-scorer.md"
ASOF = "2026-12-07"

R1 = "The Department of Justice filed an antitrust lawsuit against us regarding search distribution"
R2 = "We expect our capital expenditures to increase as we invest in technical infrastructure for AI"
R3 = "Class B common stock has 10 votes per share and is held mostly by our founders and executives"
R4 = "Our compensation programs tie a large share of executive pay to multi-year stock performance"
TXT_1A = "Item 1A. Risk Factors\n" + R1 + ".\n" + R3 + ".\nEnd of risks.\n"
TXT_7 = "Item 7. MD&A\n" + R2 + ".\nEnd of discussion.\n"
TXT_PX = "Proxy statement\n" + R4 + ".\n" + R3 + ".\n"


def _doc(acc):
    return SimpleNamespace(accession=acc, form="10-K", filed=date(2026, 2, 1), url="u")


def _rs(proxy=True, sec7=True):
    cuts = {"1A": Cut("1A", "Item 1A", 100, 100 + len(TXT_1A), TXT_1A, None),
            "7": Cut("7", "Item 7", 900, 900 + len(TXT_7), TXT_7, None) if sec7
            else Cut("7", "Item 7", None, None, None, "section_too_short")}
    if proxy:
        cuts["DEF14A"] = Cut("DEF14A", "DEF 14A", 0, len(TXT_PX), TXT_PX, None)
    return SimpleNamespace(ticker="ACME", cik=1, ten_k=_doc("0000000001-26-000001"),
                           proxy=_doc("0000000001-26-000002") if proxy else None,
                           proxy_reason=None if proxy else "no_proxy_after_10k", cuts=cuts)


def _reply(b: dict, facts) -> str:
    obj = {"batch": b["batch"], "results": [{"case_id": b["case_id"], "accession": b["accession"],
           "facts": [{"category": c, "section": s, "quote": q} for c, s, q in facts]}]}
    return "Facts.\n\n```json\n" + json.dumps(obj) + "\n```"


def _records(path: Path, final: str, prompt: str, model="claude-haiku-5-5") -> list[dict]:
    lines = path.read_text(encoding="utf-8").rstrip("\n").split("\n")
    numbered = "\n".join(f"{i + 1}\t{ln}" for i, ln in enumerate(lines))
    return [{"type": "user", "message": {"role": "user", "content": str(path)}},
            {"type": "attachment", "attachment": {"systemPrompt": [prompt]}},
            {"type": "assistant", "message": {"model": model, "content": [
                {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": str(path)}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": numbered}]}},
            {"type": "assistant", "message": {"model": model, "content": [{"type": "text", "text": final}]}}]


# --- Preparation ----------------------------------------------------------------------------

def test_build_parts_all_sections_offsets_and_missing():
    items, missing = fs.build_parts(_rs())
    assert [b["case_id"] for b, _ in items] == ["ACME-1A-1", "ACME-7-1", "ACME-DEF14A-1"]
    assert missing == {}
    e7 = items[1][1]
    assert (e7.start, e7.end, e7.accession) == (900, 900 + len(TXT_7), "0000000001-26-000001")
    assert items[2][1].accession == "0000000001-26-000002"
    items, missing = fs.build_parts(_rs(proxy=False, sec7=False))
    assert [b["case_id"] for b, _ in items] == ["ACME-1A-1"]
    assert missing == {"7": "section_too_short", "DEF14A": "no_proxy_after_10k"}


def test_build_parts_splits_long_section_without_selection(monkeypatch):
    orig = batcher.split_parts
    monkeypatch.setattr(batcher, "split_parts", lambda text: orig(text, limit=40))
    rs = _rs()
    items, _ = fs.build_parts(rs)
    parts_1a = [b for b, _ in items if b["section"] == "1A"]
    assert len(parts_1a) > 1 and "".join(b["text"] for b in parts_1a) == TXT_1A
    ents = [e for _, e in items if e.section == "1A"]
    assert [e.start for e in ents] == [100 + TXT_1A.index(b["text"]) for b in parts_1a]
    assert all(e.end - e.start == len(b["text"]) for e, b in zip(ents, parts_1a))


def test_write_parts_never_overwrites(tmp_path):
    items, missing = fs.build_parts(_rs())
    assert fs.write_parts(tmp_path / "x", items, missing)[1] is True
    assert fs.write_parts(tmp_path / "x", items, missing)[1] is False
    items2, _ = fs.build_parts(_rs(proxy=False))
    with pytest.raises(fs.FactsError, match="jamais ecrases"):
        fs.write_parts(tmp_path / "x", items2, {"DEF14A": "no_proxy_after_10k"})


# --- Seat fige --------------------------------------------------------------------------------

def test_repo_seat_is_frozen_seat():
    assert fs.seat_prompt(ROOT)


def test_modified_seat_refused(tmp_path):
    (tmp_path / ".claude" / "agents").mkdir(parents=True)
    (tmp_path / ".claude" / "agents" / SEAT_PATH.name).write_bytes(SEAT_PATH.read_bytes() + b"x")
    with pytest.raises(fs.FactsMissing, match="modifie"):
        fs.seat_prompt(tmp_path)


# --- Tentatives ---------------------------------------------------------------------------------

B1A = fs.build_parts(_rs())[0][0][0]


def _t(raw, retry=False, v=(), aid="a"):
    return ev.Transcript(aid, "d", 1, B1A["case_id"], retry, raw, tuple(v))


def test_evaluate_part_rules():
    good = _reply(B1A, [("regulatory_legal", "1A", R1)])
    p, v = fs.evaluate_part(B1A, [])
    assert p.status == fs.NOT_RUN and v is None
    p, v = fs.evaluate_part(B1A, [_t(good)])
    assert p.status == fs.OK and v.invalid == 0 and p.attempts == 1
    p, v = fs.evaluate_part(B1A, [_t(good, v=("model:x",), aid="a"), _t(good, True, aid="b")])
    assert p.status == fs.OK and p.agent_id == "b" and p.attempts == 2
    p, v = fs.evaluate_part(B1A, [_t("no json", aid="a"), _t(good, True, v=("x",), aid="b")])
    assert p.status == fs.FAILED and v is None and "contrat" in p.reason
    p, v = fs.evaluate_part(B1A, [_t("no json")])
    assert p.status == fs.FAILED and "schema" in p.reason
    with pytest.raises(fs.FactsError, match="sans premiere"):
        fs.evaluate_part(B1A, [_t(good, True)])
    with pytest.raises(fs.FactsError, match="meme rang"):
        fs.evaluate_part(B1A, [_t(good, aid="a"), _t(good, aid="b")])


# --- Bout en bout ---------------------------------------------------------------------------------

@pytest.fixture
def lab(tmp_path):
    (tmp_path / ".claude" / "agents").mkdir(parents=True)
    shutil.copy(SEAT_PATH, tmp_path / ".claude" / "agents")
    (tmp_path / "tx").mkdir()
    items, missing = fs.build_parts(_rs())
    d = fs.case_dir(tmp_path / "facts", ASOF, "ACME")
    fs.write_parts(d, items, missing)
    return tmp_path, d, {b["case_id"]: b for b, _ in items}


def _tx(root: Path, d: Path, b: dict, final: str, aid: str, desc=None, **meta):
    prompt = ev.seat_body(SEAT_PATH.read_text(encoding="utf-8"))
    m = {"agentType": fs.SEAT, "model": "claude-haiku-5-5", "finished": True,
         "description": desc or f"VM facts {b['case_id']}", **meta}
    (root / "tx" / f"agent-{aid}.meta.json").write_text(json.dumps(m), "utf-8")
    recs = _records((d / f"{b['case_id']}.json").resolve(), final, prompt)
    (root / "tx" / f"agent-{aid}.jsonl").write_text("\n".join(json.dumps(r) for r in recs), "utf-8")


def _all_good(root, d, bs):
    _tx(root, d, bs["ACME-1A-1"], _reply(bs["ACME-1A-1"], [("regulatory_legal", "1A", R1),
                                                           ("governance_control", "1A", R3)]), "p1")
    _tx(root, d, bs["ACME-7-1"], _reply(bs["ACME-7-1"], [("capital_intensity", "7", R2)]), "p2")
    _tx(root, d, bs["ACME-DEF14A-1"], _reply(bs["ACME-DEF14A-1"],
                                             [("compensation_alignment", "DEF14A", R4)]), "p3")


def test_end_to_end_sheet_and_h28m_pass(lab):
    root, d, bs = lab
    _all_good(root, d, bs)
    sh, raws = fs.sheet("ACME", ASOF, root / "facts", root / "tx", root)
    assert all(p.status == fs.OK for p in sh.parts) and len(sh.facts) == 4 and sh.rejected == {}
    assert set(raws) == set(bs)
    res = fs.h28m(sh)
    assert res["passed"] and res["matches"]["E3"] == [R3]
    out = fs.render(sh)
    assert out.index("regulatory_legal") < out.index("Cadran 3") < out.index("capital_intensity")
    assert out.index("Cadran 3") < out.index("compensation_alignment")
    assert out.isascii()
    for word in ("score", "note :", "wide", "narrow", "=1", "x1"):
        assert word not in out.lower().replace("aucune note", "")


def test_unverified_and_wrong_section_rejected(lab):
    root, d, bs = lab
    _all_good(root, d, bs)
    (root / "tx" / "agent-p3.meta.json").unlink()
    _tx(root, d, bs["ACME-DEF14A-1"], _reply(bs["ACME-DEF14A-1"], [
        ("compensation_alignment", "DEF14A", "This quote is long enough but it is nowhere in the proxy text"),
        ("regulatory_legal", "DEF14A", R1),          # section interdite pour la categorie
        ("governance_control", "1A", R3)]), "p4")    # section != section du batch
    sh, _ = fs.sheet("ACME", ASOF, root / "facts", root / "tx", root)
    assert sum(sh.rejected.values()) == 3 and len(sh.facts) == 3
    res = fs.h28m(sh)
    assert not res["criteria"]["E4_zero_invalid"] and not res["passed"]


def test_missing_part_and_failed_part(lab):
    root, d, bs = lab
    _all_good(root, d, bs)
    (root / "tx" / "agent-p2.meta.json").unlink()
    sh, _ = fs.sheet("ACME", ASOF, root / "facts", root / "tx", root)
    assert [p.status for p in sh.parts if p.case_id == "ACME-7-1"] == [fs.NOT_RUN]
    res = fs.h28m(sh)
    assert not res["criteria"]["E5_all_parts_in_contract"] and not res["criteria"]["E2_capex_increase_7"]


def test_other_ticker_transcripts_ignored(lab):
    root, d, bs = lab
    _all_good(root, d, bs)
    _tx(root, d, bs["ACME-1A-1"], "junk", "z1", desc="VM facts OTHER-1A-1")
    sh, _ = fs.sheet("ACME", ASOF, root / "facts", root / "tx", root)
    assert all(p.status == fs.OK for p in sh.parts)


def test_tampered_batch_refused(lab):
    root, d, bs = lab
    p = d / "ACME-7-1.json"
    p.write_text(json.dumps({**bs["ACME-7-1"], "text": TXT_7 + "x"}), "utf-8")
    with pytest.raises(fs.FactsError, match="modifie"):
        fs.sheet("ACME", ASOF, root / "facts", root / "tx", root)


def test_missing_batches_exit3(tmp_path):
    with pytest.raises(fs.FactsMissing):
        fs.sheet("ACME", ASOF, tmp_path, tmp_path, ROOT)


# --- Attendus H2.8-M (mots geles) -------------------------------------------------------------------

def _sheet_with(*facts, parts_ok=True, rejected=None):
    parts = (fs.Part("X-1A-1", "1A", fs.OK if parts_ok else fs.FAILED, None, "a", None, 1),)
    return fs.FactsSheet("X", "k", "p", parts, tuple(fs.Fact("X-1A-1", c, s, q) for c, s, q in facts),
                         rejected or {}, {})


@pytest.mark.parametrize("quote,ok", [
    ("The DOJ and several states sued us over search", True),
    ("The U.S. Department of Justice brought a case", True),
    ("We face antitrust investigations in several countries", True),
    ("We face competition law investigations in several countries", False),
    ("Regulators in Europe fined us for our conduct", False),
])
def test_e1_terms(quote, ok):
    assert fs.h28m(_sheet_with(("regulatory_legal", "1A", quote)))["criteria"]["E1_doj_antitrust_1A"] is ok


def test_e1_needs_category_and_section():
    assert not fs.h28m(_sheet_with(("regulatory_legal", "7", R1)))["criteria"]["E1_doj_antitrust_1A"]
    assert not fs.h28m(_sheet_with(("technology_disruption", "1A", R1)))["criteria"]["E1_doj_antitrust_1A"]


@pytest.mark.parametrize("quote,ok", [
    (R2, True),
    ("Capital expenditures grew, driven by servers and data centers", True),
    ("Capital expenditures rose, driven by servers and data centers", False),     # 'rose' absent
    ("Investments in AI infrastructure were higher this year", True),
    ("We expect capital expenditures to increase next year", False),          # pas (c)
    ("Our servers and AI infrastructure are expensive to run", False),        # pas (a) ni (b)
    ("We invest in technical infrastructure and said we would continue", False),  # pas (b)
    ("Investment increased because we said so and maintained the plan", False),  # 'said' != 'ai'
])
def test_e2_terms(quote, ok):
    assert fs.h28m(_sheet_with(("capital_intensity", "7", quote)))["criteria"]["E2_capex_increase_7"] is ok


@pytest.mark.parametrize("quote,sec,ok", [
    (R3, "1A", True),
    ("Each share of Class B common stock is entitled to ten votes", "DEF14A", True),
    ("Class B shares carry 10 votes each", "7", False),
    ("Class B shares carry 100 votes each", "1A", False),
    ("Class C capital stock has no voting rights and 10 votes never", "1A", False),
])
def test_e3_terms(quote, sec, ok):
    assert fs.h28m(_sheet_with(("governance_control", sec, quote)))["criteria"]["E3_class_b_10_votes"] is ok


def test_e4_e5_and_verdict():
    facts = (("regulatory_legal", "1A", R1), ("capital_intensity", "7", R2), ("governance_control", "1A", R3))
    assert fs.h28m(_sheet_with(*facts))["passed"]
    assert not fs.h28m(_sheet_with(*facts, rejected={"not_found": 1}))["passed"]
    assert not fs.h28m(_sheet_with(*facts, parts_ok=False))["passed"]
    empty = fs.FactsSheet("X", None, None, (), (), {}, {})
    assert not fs.h28m(empty)["criteria"]["E5_all_parts_in_contract"]


# --- CLI ------------------------------------------------------------------------------------------

def test_cli_h28m_requires_transcripts():
    args = cli.build_parser().parse_args(["facts", "h28m"])
    assert cli.cmd_facts(args) == cli.EXIT_MISSING


def test_cli_h28m_target_is_register_value():
    assert (cli.H28M_TICKER, cli.H28M_AS_OF) == ("GOOGL", date(2026, 12, 7))


def test_e2_needs_section_7():
    assert not fs.h28m(_sheet_with(("capital_intensity", "1A", R2)))["criteria"]["E2_capex_increase_7"]


def test_other_agent_type_with_same_description_ignored(lab):
    root, d, bs = lab
    _all_good(root, d, bs)
    _tx(root, d, bs["ACME-1A-1"], "junk", "g1", agentType="general-purpose")
    sh, _ = fs.sheet("ACME", ASOF, root / "facts", root / "tx", root)
    assert all(p.status == fs.OK for p in sh.parts)
