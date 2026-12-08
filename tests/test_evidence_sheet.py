"""Fiche de preuves moat (REGISTER "Decision post-H2'") : seules les citations VERIFIEES
sortent, sans force, ni somme, ni classe ; contrat du seat fige verifie en code."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from value_machine import cli
from value_machine.qual import batcher
from value_machine.qual import eval_runner as ev
from value_machine.qual import evidence_sheet as es
from value_machine.qual.reply import PILLARS

ROOT = Path(__file__).resolve().parents[1]
SEAT_PATH = ROOT / ".claude" / "agents" / "vm-moat-evidence.md"
Q2 = "Customers who adopt our platform face significant costs and disruption to change providers"
Q3 = "We own registered trademarks and brand names recognized by consumers in every market we serve"
QN = "Our customers can move to competing suppliers easily and at very low cost each year"
QP = "We do not depend on any single patent or licence for the operation of our business"
TEXT = "Item 1. Business\n" + "\n".join(x + "." for x in (Q2, Q3, QN, QP)) + "\nEnd.\n"


def _reply(evidence=None, counter=None, batch=None) -> str:
    ev_ = {p: [] for p in PILLARS}
    for p, items in (evidence or {}).items():
        ev_[p] = [{"strength": s, "quote": q} for s, q in items]
    obj = {"batch": batch["batch"], "results": [{"case_id": batch["case_id"], "accession": batch["accession"],
                                                 "evidence": ev_,
                                                 "counter": [{"pillar": p, "quote": q} for p, q in (counter or [])]}]}
    return f"Evidence below.\n\n```json\n{json.dumps(obj)}\n```"


def _records(path: Path, final: str, system_prompt: str) -> list[dict]:
    lines = path.read_text(encoding="utf-8").rstrip("\n").split("\n")
    numbered = "\n".join(f"{i + 1}\t{ln}" for i, ln in enumerate(lines))
    return [{"type": "user", "message": {"role": "user", "content": str(path)}},
            {"type": "attachment", "attachment": {"systemPrompt": [system_prompt]}},
            {"type": "assistant", "message": {"model": "claude-haiku-5-5", "content": [
                {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": str(path)}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": numbered}]}},
            {"type": "assistant", "message": {"model": "claude-haiku-5-5", "content": [{"type": "text", "text": final}]}}]

ASOF = "2026-12-07"
QX = "This sentence is long enough to pass the size guard but it is not in the text at all"


def _batch(ticker: str = "ACME", text: str = TEXT):
    return batcher.batch_and_manifest(ticker, ticker, text, accession="0000000001-26-000001", section="1",
                                      filed="2026-11-03")


def _good(batch: dict) -> str:
    return _reply({"intangible_assets": [(3, Q3)], "switching_costs": [(2, Q2), (1, QX)],
                   "cost_advantage": [(2, QP)]},
                  [("switching_costs", QN), ("efficient_scale", Q2)], batch=batch)


# --- Fiche pure ---------------------------------------------------------------------------

def test_sheet_keeps_only_verified_quotes_and_no_score():
    b, entry = _batch()
    sh = es.build_sheet(b, {"filed": entry.filed, "truncated": False}, _good(b), "a1")
    assert sh.evidence["intangible_assets"] == (Q3,)
    assert sh.evidence["switching_costs"] == (Q2,)              # QX non verifiee : absente
    assert sh.evidence["cost_advantage"] == ()                  # QP : polarite -> ecartee
    assert sh.counter["switching_costs"] == (QN,)
    assert sh.counter["efficient_scale"] == ()                  # doublon d'une preuve
    assert sh.rejected == {"DUPLICATE_QUOTE": 1, "POLARITY_SUSPECT": 1, "UNVERIFIED": 1}
    out = es.render(sh)
    for word in ("wide", "narrow", "strength", "force", "score =", "S ="):
        assert word not in out.lower().replace("aucune note", "")
    assert Q3 in out and QN in out and QX not in out and QP not in out


def test_sheet_exposes_no_aggregate_field():
    assert set(es.Sheet.__dataclass_fields__) == {
        "ticker", "accession", "filed", "truncated", "evidence", "counter", "rejected", "attempt"}
    src = Path(es.__file__).read_text(encoding="utf-8")
    assert "classify" not in src and ".s(" not in src


def test_sheet_reply_out_of_contract_is_tool_error():
    b, _ = _batch()
    with pytest.raises(es.SheetError, match="hors contrat"):
        es.build_sheet(b, {}, "no json here", "a1")


def test_empty_lists_render_aucune_and_truncation_flag():
    b, _ = _batch()
    sh = es.build_sheet(b, {"truncated": True}, _reply(batch=b), "a1")
    out = es.render(sh)
    assert out.count("(aucune)") == 2 and "tronque a 150,000" in out


# --- Choix de la tentative -------------------------------------------------------------------

def _t(retry=False, v=(), cid="ACME", aid="x"):
    return ev.Transcript(aid, "d", 1, cid, retry, "raw", tuple(v))


def test_pick_attempt_rules():
    assert es.pick_attempt([_t(aid="a")], "ACME").agent_id == "a"
    assert es.pick_attempt([_t(v=("bad",), aid="a"), _t(True, aid="b")], "ACME").agent_id == "b"
    assert es.pick_attempt([_t(aid="a"), _t(True, aid="b")], "ACME").agent_id == "a"
    with pytest.raises(es.SheetError, match="hors contrat"):
        es.pick_attempt([_t(v=("bad",)), _t(True, v=("worse",))], "ACME")
    with pytest.raises(es.SheetError, match="hors contrat"):
        es.pick_attempt([_t(v=("bad",))], "ACME")
    with pytest.raises(es.SheetError, match="plusieurs"):
        es.pick_attempt([_t(aid="a"), _t(aid="b")], "ACME")
    with pytest.raises(es.SheetMissing):
        es.pick_attempt([_t(cid="OTHER")], "ACME")


@pytest.mark.parametrize("bad", ["", "1ABC", "TOO-LONG-TICK", "a b"])
def test_ticker_guard(bad):
    with pytest.raises(es.SheetMissing):
        es.norm_ticker(bad)


def test_ticker_normalized():
    assert es.norm_ticker(" brk.b ") == "BRK.B"


# --- Seat fige ---------------------------------------------------------------------------------

def test_repo_seat_is_the_h2p_measured_seat():
    assert es.seat_prompt(ROOT)


def test_modified_seat_refused(tmp_path):
    (tmp_path / ".claude" / "agents").mkdir(parents=True)
    dst = tmp_path / ".claude" / "agents" / SEAT_PATH.name
    dst.write_bytes(SEAT_PATH.read_bytes() + b"\nextra\n")
    with pytest.raises(es.SheetMissing, match="modifie"):
        es.seat_prompt(tmp_path)


# --- Bout en bout : batch -> transcript -> fiche ------------------------------------------------

@pytest.fixture
def lab(tmp_path):
    (tmp_path / ".claude" / "agents").mkdir(parents=True)
    shutil.copy(SEAT_PATH, tmp_path / ".claude" / "agents")
    (tmp_path / "tx").mkdir()
    b, entry = _batch()
    path, created = es.write_batch(tmp_path / "ev", ASOF, b, entry)
    assert created
    return tmp_path, path, b


def _transcript(lab_dir: Path, path: Path, final: str, aid="a1", desc="VM evidence ACME", **meta_over):
    prompt = ev.seat_body(SEAT_PATH.read_text(encoding="utf-8"))
    meta = {"agentType": es.SEAT, "model": "claude-haiku-5-5", "finished": True, "description": desc,
            **meta_over}
    (lab_dir / "tx" / f"agent-{aid}.meta.json").write_text(json.dumps(meta), "utf-8")
    recs = _records(path.resolve(), final, prompt)
    (lab_dir / "tx" / f"agent-{aid}.jsonl").write_text("\n".join(json.dumps(r) for r in recs), "utf-8")


def test_end_to_end_sheet(lab):
    root, path, b = lab
    _transcript(root, path, _good(b))
    _transcript(root, path, _good(b), aid="z9", desc="VM evidence OTHER")     # autre ticker : ignore
    sh = es.sheet("acme", ASOF, root / "ev", root / "tx", root)
    assert sh.attempt == "a1" and sh.evidence["intangible_assets"] == (Q3,)


def test_end_to_end_contract_violation_then_retry(lab):
    root, path, b = lab
    _transcript(root, path, _good(b), model="claude-sonnet-5-5")
    with pytest.raises(es.SheetError, match="model"):
        es.sheet("ACME", ASOF, root / "ev", root / "tx", root)
    _transcript(root, path, _good(b), aid="a2", desc="VM evidence ACME relance")
    assert es.sheet("ACME", ASOF, root / "ev", root / "tx", root).attempt == "a2"


def test_missing_batch_and_transcript(lab):
    root, path, b = lab
    with pytest.raises(es.SheetMissing, match="batch absent"):
        es.sheet("NOPE", ASOF, root / "ev", root / "tx", root)
    with pytest.raises(es.SheetMissing, match="aucun transcript"):
        es.sheet("ACME", ASOF, root / "ev", root / "tx", root)


def test_tampered_batch_text_refused(lab):
    root, path, b = lab
    path.write_text(json.dumps({**b, "text": b["text"] + "x"}), "utf-8")
    with pytest.raises(es.SheetError, match="modifie"):
        es.sheet("ACME", ASOF, root / "ev", root / "tx", root)


def test_write_batch_never_overwrites(tmp_path):
    b, entry = _batch()
    assert es.write_batch(tmp_path, ASOF, b, entry)[1] is True
    assert es.write_batch(tmp_path, ASOF, b, entry)[1] is False          # identique : idempotent
    b2, e2 = _batch(text=TEXT + "More.\n")
    with pytest.raises(es.SheetError, match="jamais ecrase"):
        es.write_batch(tmp_path, ASOF, b2, e2)


# --- CLI ---------------------------------------------------------------------------------------

def test_cli_sheet_requires_transcripts(capsys):
    args = cli.build_parser().parse_args(["evidence", "sheet", "ACME"])
    assert cli.cmd_evidence(args) == cli.EXIT_MISSING


def test_cli_sheet_missing_batch_is_exit_3(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "EVIDENCE_DIR", str(tmp_path / "ev"))
    args = cli.build_parser().parse_args(["evidence", "sheet", "ACME", "--as-of", ASOF,
                                          "--transcripts", str(tmp_path)])
    assert cli.cmd_evidence(args) == cli.EXIT_MISSING


def test_render_typographic_punctuation_to_ascii():
    q = "The Company\u2019s markets are \u201chighly\u201d competitive \u2014 with aggressive price competition"
    b, _ = _batch(text=TEXT + q + ".\n")
    sh = es.build_sheet(b, {}, _reply(counter=[("efficient_scale", q)], batch=b), "a1")
    out = es.render(sh)
    assert "Company's markets are \"highly\" competitive - with" in out and out.isascii()
