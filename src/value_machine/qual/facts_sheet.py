"""Fiche de faits management / risques verifies, sans note ni agregat
(REGISTER "Decision fiche mgmt" et H2.8-M).

Le seat ``vm-mgmt-risk-scorer`` (fige, sha256 ``SEAT_SHA``) lit UNE partie d'UNE section
(10-K Item 1A, Item 7 ou DEF 14A) et rend des faits tagues par categorie, avec citation.
Python verifie chaque fait (``mgmt_verifier.verify_mgmt`` : citation presente dans la partie,
section declaree = section du batch et autorisee pour la categorie). La fiche n'affiche que
les faits VERIFIES, groupes par cadran de la scorecard (REGISTER H2.8-M.4), sans compte par
categorie ni note.

Partage des roles (le code ne peut pas lancer un seat) :
1. ``prepare`` : un batch par partie (<= 150 000 car., amendement H2-A3), dans
   ``<as_of>/<TICKER>/``, avec ``manifest.json`` ; jamais ecrase.
2. L'orchestrateur lance un seat neuf par partie : description ``VM facts <case_id>``
   (``... relance`` une fois), prompt = chemin absolu du batch.
3. ``sheet`` : le CODE lit les transcripts, verifie le contrat, parse, verifie et rend.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from value_machine import disk_cache
from value_machine.qual import batcher, quotes, reply
from value_machine.qual import eval_runner as ev
from value_machine.qual.evidence_sheet import _ASCII
from value_machine.qual.mgmt_verifier import VERIFIED, verify_mgmt

SEAT = "vm-mgmt-risk-scorer"
SEAT_FILE = Path(".claude") / "agents" / f"{SEAT}.md"
# Seat de l'Etape 5 (REGISTER), inchange depuis ; H2.8-M.2 : refuse s'il differe.
SEAT_SHA = "fffb9dc82435b783b92bbf0621dbba8fe92b60f84bffbec6e1b518c190b9f11b"
SECTIONS = ("1A", "7", "DEF14A")
_T = r"[A-Z][A-Z0-9.\-]{0,9}"
CASE_RE = re.compile(rf"^({_T})-(1A|7|DEF14A)-(\d+)$")
DESC_RE = re.compile(rf"^VM facts ({_T}-(?:1A|7|DEF14A)-\d+)( relance)?$")

# REGISTER H2.8-M.4 : cadrans de la scorecard.
QUADRANTS: dict[int, tuple[str, ...]] = {
    1: ("regulatory_legal", "technology_disruption", "concentration", "accounting_auditor",
        "governance_control"),
    3: ("capital_intensity", "leverage_liquidity", "compensation_alignment", "related_party"),
}

OK, FAILED, NOT_RUN = "ok", "failed", "not_run"


class FactsError(RuntimeError):
    """Erreur d'outil (exit 2)."""


class FactsMissing(RuntimeError):
    """Donnee manquante ou config invalide (exit 3)."""


def case_dir(root_dir: Path, as_of: str, ticker: str) -> Path:
    return Path(root_dir) / as_of / ticker


# --- 1. Preparation ---------------------------------------------------------------------

def build_parts(rs) -> tuple[list[tuple[dict, batcher.ManifestEntry]], dict[str, str]]:
    """(batchs, sections absentes -> raison). Toutes les parties sont transmises (H2-A3)."""
    items, missing = [], {}
    for sec in SECTIONS:
        cut = rs.cuts.get(sec)
        doc = rs.proxy if sec == "DEF14A" else rs.ten_k
        if cut is None or cut.text is None or doc is None:
            missing[sec] = (cut.reason if cut is not None and cut.text is None else None) \
                or (rs.proxy_reason if sec == "DEF14A" else None) or "absent"
            continue
        for k, (off, part) in enumerate(batcher.split_parts(cut.text), start=1):
            cid = f"{rs.ticker}-{sec}-{k}"
            items.append(batcher.batch_and_manifest(
                cid, rs.ticker, part, accession=doc.accession, section=sec, cik=rs.cik,
                form=doc.form, filed=doc.filed.isoformat(), url=doc.url,
                start=(cut.start or 0) + off, end=(cut.start or 0) + off + len(part)))
    return items, missing


def write_parts(out: Path, items: list[tuple[dict, batcher.ManifestEntry]], missing: dict[str, str]
                ) -> tuple[Path, bool]:
    """(manifeste, cree). Deja prepare a l'identique -> (manifeste, False) ; autre contenu ->
    erreur (batchs figes, jamais ecrases)."""
    files = {f"{b['case_id']}.json": json.dumps(b, ensure_ascii=False, indent=1).encode("utf-8")
             for b, _ in items}
    files["manifest.json"] = json.dumps(
        {"entries": [asdict(e) for _, e in items], "missing": missing},
        ensure_ascii=False, indent=1, sort_keys=True).encode("utf-8")
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        present = {p.name for p in out.iterdir()}
        if present != set(files) or any((out / n).read_bytes() != d for n, d in files.items()):
            raise FactsError(f"{out} existe avec un autre contenu : batchs figes, jamais ecrases")
        return out / "manifest.json", False
    for name, data in files.items():
        if not disk_cache.write_atomic(out / name, data):
            raise FactsError(f"ecriture impossible : {out / name}")
    return out / "manifest.json", True


# --- 2. Seat et transcripts -------------------------------------------------------------

def seat_prompt(root: Path) -> str:
    sha = ev._seat_sha(root, SEAT_FILE)
    if sha != SEAT_SHA:
        raise FactsMissing(f"seat {SEAT} modifie (sha256 {sha[:12]} != {SEAT_SHA[:12]})")
    return ev.seat_body((Path(root) / SEAT_FILE).read_text(encoding="utf-8"))


def load_transcripts(transcripts_dir: Path, parts_dir: Path, prompt: str) -> list[ev.Transcript]:
    out = []
    for meta_path in sorted(Path(transcripts_dir).glob("*.meta.json")):
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        m = DESC_RE.match(str(meta.get("description", "")))
        if not m or meta.get("agentType") != SEAT:
            continue
        path = (Path(parts_dir) / f"{m.group(1)}.json").resolve()
        if not path.is_file():
            continue                                   # autre ticker / autre date
        jsonl = meta_path.with_name(meta_path.name[: -len(".meta.json")] + ".jsonl")
        records = [json.loads(ln) for ln in jsonl.read_text(encoding="utf-8").splitlines() if ln.strip()]
        raw, v = ev.check_transcript(meta, records, path, path.read_bytes(), prompt, SEAT)
        out.append(ev.Transcript(jsonl.stem.removeprefix("agent-"), meta["description"], 1,
                                 m.group(1), bool(m.group(2)), raw, tuple(v)))
    return out


@dataclass(frozen=True)
class Fact:
    case_id: str
    category: str
    section: str
    quote: str


@dataclass(frozen=True)
class Part:
    case_id: str
    section: str
    status: str                  # ok | failed | not_run
    reason: str | None
    agent_id: str | None
    raw_sha256: str | None
    attempts: int


@dataclass(frozen=True)
class FactsSheet:
    ticker: str
    accession_10k: str | None
    accession_proxy: str | None
    parts: tuple[Part, ...]
    facts: tuple[Fact, ...]                  # VERIFIES seulement, dans l'ordre des parties
    rejected: dict[str, int]                 # raison -> nombre (citations invalides)
    missing_sections: dict[str, str]


def _outcome(batch: dict, t: ev.Transcript):
    """(faits parses, None) ou (None, raison)."""
    if t.violations:
        return None, "contrat: " + ", ".join(t.violations)
    try:
        return reply.parse_mgmt(t.raw_reply or "", batch), None
    except reply.ReplyError as exc:
        return None, f"schema: {exc}"


def evaluate_part(batch: dict, attempts: list[ev.Transcript]):
    """(Part, verdict ou None). Premiere tentative au contrat ; sinon la relance unique."""
    first = [t for t in attempts if not t.retry]
    again = [t for t in attempts if t.retry]
    cid, sec = batch["case_id"], batch["section"]
    if len(first) > 1 or len(again) > 1:
        raise FactsError(f"{cid} : plusieurs tentatives de meme rang")
    if not first and again:
        raise FactsError(f"{cid} : relance sans premiere tentative")
    if not first:
        return Part(cid, sec, NOT_RUN, "aucun transcript", None, None, 0), None
    reason = None
    for t in first + again:
        facts, reason = _outcome(batch, t)
        if facts is not None:
            verdict = verify_mgmt(facts, sec, batch["text"])
            return Part(cid, sec, OK, None, t.agent_id,
                        ev.sha256_bytes((t.raw_reply or "").encode("utf-8")), len(first + again)), verdict
    return Part(cid, sec, FAILED, reason, (again or first)[0].agent_id, None, len(first + again)), None


def sheet(ticker: str, as_of: str, root_dir: Path, transcripts_dir: Path, root: Path
          ) -> tuple[FactsSheet, dict[str, str]]:
    """(fiche, reponses brutes retenues par partie)."""
    d = case_dir(root_dir, as_of, ticker)
    man_path = d / "manifest.json"
    if not man_path.is_file():
        raise FactsMissing(f"batchs absents : {d} (lancer d'abord 'vm facts prepare')")
    manifest = json.loads(man_path.read_text(encoding="utf-8"))
    batches = {}
    for e in manifest["entries"]:
        b = json.loads((d / f"{e['case_id']}.json").read_text(encoding="utf-8"))
        if batcher.sha256_text(b["text"]) != e["sha256"]:
            raise FactsError(f"{e['case_id']} : texte modifie depuis la preparation (sha256)")
        batches[e["case_id"]] = b
    found = load_transcripts(Path(transcripts_dir), d, seat_prompt(root))
    parts, facts, rejected, raws = [], [], {}, {}
    for cid, b in batches.items():
        part, verdict = evaluate_part(b, [t for t in found if t.case_id == cid])
        parts.append(part)
        if verdict is None:
            continue
        raws[cid] = next(t.raw_reply for t in found if t.agent_id == part.agent_id) or ""
        for f in verdict.facts:
            if f.status == VERIFIED:
                facts.append(Fact(cid, f.category, f.section, f.quote))
            else:
                rejected[f.reason or "unverified"] = rejected.get(f.reason or "unverified", 0) + 1
    ents = manifest["entries"]
    k10 = next((e["accession"] for e in ents if e["section"] != "DEF14A"), None)
    px = next((e["accession"] for e in ents if e["section"] == "DEF14A"), None)
    return FactsSheet(ticker, k10, px, tuple(parts), tuple(facts), dict(sorted(rejected.items())),
                      dict(manifest.get("missing", {}))), raws


# --- 3. Rendu (aucun compte par categorie, aucune note) ------------------------------------

def render(fs: FactsSheet) -> str:
    lines = [f"{fs.ticker} - faits management / risques cites et verifies",
             f"10-K {fs.accession_10k or '-'} (Items 1A, 7) ; DEF 14A {fs.accession_proxy or '-'}",
             "Aucune note, aucun agregat : faits tagues par le LLM, citations verifiees par le code."]
    for sec, why in fs.missing_sections.items():
        lines.append(f"Section {sec} absente : {why}")
    for q, cats in QUADRANTS.items():
        lines.append("")
        lines.append(f"Cadran {q}")
        shown = [f for f in fs.facts if f.category in cats]
        for f in sorted(shown, key=lambda f: cats.index(f.category)):
            lines.append(f"  [{f.category} | {f.section}] \"{f.quote.translate(_ASCII)}\"")
        if not shown:
            lines.append("  (aucun fait verifie)")
    lines.append("")
    bad = [p for p in fs.parts if p.status != OK]
    lines.append(f"Parties : {len(fs.parts) - len(bad)}/{len(fs.parts)} au contrat"
                 + "".join(f" ; {p.case_id} {p.status} ({p.reason})" for p in bad))
    rej = ", ".join(f"{k}={v}" for k, v in fs.rejected.items()) or "aucune"
    lines.append(f"Citations ecartees par le code : {rej}")
    return "\n".join(lines)


# --- 4. Verification H2.8-M (attendus geles, REGISTER H2.8-M.3) ------------------------------

def _any(q: str, pats: tuple[str, ...]) -> bool:
    return any(re.search(rf"\b{p}\b", q) for p in pats)


E1_TERMS = ("doj", "department of justice", "antitrust")
E2_INVEST = ("capital expenditures?", "investments?", "invest", "investing")
E2_UP = ("increase", "increased", "increases", "increasing", "grow", "grew", "growth", "higher")
E2_WHAT = ("technical infrastructure", "infrastructure", "ai", "artificial intelligence",
           "data centers?", "servers")
E3_CLASS = ("class b",)
E3_VOTES = ("10 votes", "ten votes")


def h28m(fs: FactsSheet) -> dict:
    def hits(cat, secs, test):
        return [f for f in fs.facts if f.category == cat and f.section in secs
                and test(quotes.normalize(f.quote))]
    e1 = hits("regulatory_legal", {"1A"}, lambda q: _any(q, E1_TERMS))
    e2 = hits("capital_intensity", {"7"},
              lambda q: _any(q, E2_INVEST) and _any(q, E2_UP) and _any(q, E2_WHAT))
    e3 = hits("governance_control", {"DEF14A", "1A"},
              lambda q: _any(q, E3_CLASS) and _any(q, E3_VOTES))
    crit = {"E1_doj_antitrust_1A": bool(e1), "E2_capex_increase_7": bool(e2),
            "E3_class_b_10_votes": bool(e3), "E4_zero_invalid": sum(fs.rejected.values()) == 0,
            "E5_all_parts_in_contract": bool(fs.parts) and all(p.status == OK for p in fs.parts)}
    return {"criteria": crit, "passed": all(crit.values()),
            "matches": {"E1": [f.quote for f in e1], "E2": [f.quote for f in e2],
                        "E3": [f.quote for f in e3]}}
