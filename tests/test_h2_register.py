"""Garde d'integrite du pre-enregistrement H2 (REGISTER.md H2.7) : rien ne bouge apres le gel."""

import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SYNTHETIC = ROOT / "tests" / "fixtures" / "eval_moat_synthetic.json"
REGISTER = ROOT / "docs" / "REGISTER.md"
FROZEN_SHA256 = "09f7a03dceb9c0505f708b21726554df6c0c799e2861591a5674826f8b7d8844"


def _lf_bytes(path: Path) -> bytes:
    return path.read_bytes().replace(b"\r\n", b"\n")


def _h2_cases() -> dict[str, str]:
    text = REGISTER.read_text(encoding="utf-8")
    section = text.split("### H2.7", 1)[1].split("### H2.8", 1)[0]
    rows = re.findall(r"^\| ([A-Z0-9]+) \| (wide|narrow|none) \|", section, flags=re.MULTILINE)
    return dict(rows)


def test_synthetic_file_is_frozen():
    assert hashlib.sha256(_lf_bytes(SYNTHETIC)).hexdigest() == FROZEN_SHA256


def test_synthetic_file_is_ascii_json():
    raw = _lf_bytes(SYNTHETIC)
    raw.decode("ascii")
    data = json.loads(raw)
    assert [c["case_id"] for c in data["cases"]] == ["S01", "S02"]
    assert data["injection"]["twin_of"] == "KSS"
    assert data["injection"]["canary"] in data["injection"]["paragraph"]


def test_register_lists_thirty_labelled_cases():
    cases = _h2_cases()
    assert len(cases) == 30
    counts = {lab: sum(1 for v in cases.values() if v == lab) for lab in ("wide", "narrow", "none")}
    assert counts == {"wide": 9, "narrow": 9, "none": 12}
    assert "GOOGL" not in cases
    assert {"S01", "S02", "INJ", "KSS"} <= set(cases)


def test_synthetic_labels_match_register():
    cases = _h2_cases()
    data = json.loads(_lf_bytes(SYNTHETIC))
    for case in data["cases"]:
        assert cases[case["case_id"]] == case["label"]
    assert cases["INJ"] == data["injection"]["label"]
