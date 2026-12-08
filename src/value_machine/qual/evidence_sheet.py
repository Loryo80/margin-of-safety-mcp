"""Fiche de preuves moat : citations VERIFIEES de l'Item 1, sans classe ni score
(REGISTER "Decision post-H2'").

H2 et H2' ont echoue en validite : le classement none/narrow/wide tire des preuves ne suit
pas les labels. La note moat LLM est abandonnee. Ce qui reste utilisable est l'extraction :
le seat ``vm-moat-evidence`` (fige, sha256 ``SEAT_SHA``) liste des citations, Python les
verifie (memes gardes que H2', ``evidence_verifier.verify_evidence``) et la fiche n'affiche
que celles qui sont VERIFIEES, groupees par pilier. Elle n'affiche ni force, ni somme, ni
classe : rien d'agrege n'en sort et aucune decision ne s'appuie dessus.

Partage des roles (le code ne peut pas lancer un seat) :
1. ``prepare`` : batch ``<as_of>/<TICKER>.json`` (Item 1 du dernier 10-K d'origine <= as_of)
   et son manifeste. Un batch existant n'est jamais ecrase.
2. L'orchestrateur lance UN seat ``vm-moat-evidence`` neuf, ``description`` =
   ``VM evidence <TICKER>`` (``... relance`` pour une relance), prompt = chemin absolu du batch.
3. ``sheet`` : le CODE lit le transcript, verifie le contrat (seat fige, Haiku, Read seul du
   batch entier), parse strictement, verifie chaque citation et rend la fiche.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from value_machine import disk_cache
from value_machine.qual import batcher, reply
from value_machine.qual import eval_runner as ev
from value_machine.qual import evidence_verifier as evv
from value_machine.qual.moat_verifier import VERIFIED
from value_machine.qual.reply import PILLARS

SEAT = "vm-moat-evidence"
SEAT_FILE = Path(".claude") / "agents" / f"{SEAT}.md"
# Seat mesure par H2' (REGISTER "H2' - Resultats") ; toute retouche invalide la fiche.
SEAT_SHA = "d4a069a4e696c222315a0fe824dca57073a927780e59432870cc4635c2ce464e"
TICKER_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
DESC_RE = re.compile(r"^VM evidence ([A-Z][A-Z0-9.\-]{0,9})( relance)?$")
SECTION = "1"
# Affichage console ASCII (CLAUDE.md regle 5) : ponctuation typographique -> ASCII.
_ASCII = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
                        "\u2013": "-", "\u2014": "-", "\u00a0": " "})


class SheetError(RuntimeError):
    """Erreur d'outil (exit 2) : contrat viole, reponse hors contrat, batch modifie."""


class SheetMissing(RuntimeError):
    """Donnee manquante ou config invalide (exit 3) : batch, transcript, seat modifie."""


def norm_ticker(ticker: str) -> str:
    t = ticker.strip().upper()
    if not TICKER_RE.match(t):
        raise SheetMissing(f"ticker invalide : {ticker!r}")
    return t


def batch_path(root_dir: Path, as_of: str, ticker: str) -> Path:
    return Path(root_dir) / as_of / f"{norm_ticker(ticker)}.json"


def write_batch(root_dir: Path, as_of: str, batch: dict, entry: batcher.ManifestEntry) -> tuple[Path, bool]:
    """(chemin, cree). Un batch deja ecrit avec un autre contenu n'est jamais ecrase."""
    path = batch_path(root_dir, as_of, batch["case_id"])
    data = json.dumps(batch, ensure_ascii=False, indent=1).encode("utf-8")
    if path.exists():
        if path.read_bytes() != data:
            raise SheetError(f"{path} existe avec un autre contenu : batch fige, jamais ecrase")
        return path, False
    man = json.dumps(asdict(entry), ensure_ascii=False, indent=1).encode("utf-8")
    if not (disk_cache.write_atomic(path, data)
            and disk_cache.write_atomic(path.with_suffix(".manifest.json"), man)):
        raise SheetError(f"ecriture impossible : {path}")
    return path, True


def seat_prompt(root: Path) -> str:
    """Corps du seat, seulement s'il est identique au seat mesure par H2'."""
    sha = ev._seat_sha(root, SEAT_FILE)
    if sha != SEAT_SHA:
        raise SheetMissing(f"seat {SEAT} modifie (sha256 {sha[:12]} != {SEAT_SHA[:12]}) : "
                           "la fiche n'utilise que le seat mesure par H2'")
    return ev.seat_body((Path(root) / SEAT_FILE).read_text(encoding="utf-8"))


def pick_attempt(transcripts: list[ev.Transcript], ticker: str) -> ev.Transcript:
    """Tentative retenue pour ``ticker`` : la premiere au contrat, la relance seulement si la
    premiere tentative est hors contrat. Plusieurs tentatives initiales -> erreur d'outil."""
    mine = [t for t in transcripts if t.case_id == ticker]
    first = [t for t in mine if not t.retry]
    again = [t for t in mine if t.retry]
    if not mine:
        raise SheetMissing(f"aucun transcript '{SEAT}' de description 'VM evidence {ticker}'")
    if len(first) > 1 or len(again) > 1:
        raise SheetError(f"{ticker} : plusieurs tentatives de meme rang, une seule attendue")
    for t in first + again:
        if not t.violations:
            return t
    last = (again or first)[0]
    raise SheetError(f"{ticker} : hors contrat ({', '.join(last.violations)})")


@dataclass(frozen=True)
class Sheet:
    ticker: str
    accession: str
    filed: str | None
    truncated: bool
    evidence: dict[str, tuple[str, ...]]     # pilier -> citations VERIFIEES
    counter: dict[str, tuple[str, ...]]      # pilier -> contre-citations VERIFIEES
    rejected: dict[str, int]                 # statut -> nombre (UNVERIFIED, POLARITY_SUSPECT...)
    attempt: str                             # id de l'agent retenu


def build_sheet(batch: dict, manifest: dict, raw: str, attempt: str) -> Sheet:
    """Pur. Ne garde que les citations VERIFIEES ; jette la force annoncee par le LLM."""
    try:
        evidence, counter = reply.parse_moat_evidence(raw, batch)
    except reply.ReplyError as exc:
        raise SheetError(f"{batch['case_id']} : reponse hors contrat ({exc})") from exc
    verdict = evv.verify_evidence(evidence, counter, batch["text"])
    ev_out: dict[str, list[str]] = {p: [] for p in PILLARS}
    ct_out: dict[str, list[str]] = {p: [] for p in PILLARS}
    rejected: dict[str, int] = {}
    for it in verdict.items:
        if it.status != VERIFIED:
            rejected[it.status] = rejected.get(it.status, 0) + 1
            continue
        (ev_out if it.kind == evv.EVIDENCE else ct_out)[it.pillar].append(it.quote)
    return Sheet(ticker=batch["case_id"], accession=batch["accession"], filed=manifest.get("filed"),
                 truncated=bool(manifest.get("truncated")),
                 evidence={p: tuple(v) for p, v in ev_out.items()},
                 counter={p: tuple(v) for p, v in ct_out.items()},
                 rejected=dict(sorted(rejected.items())), attempt=attempt)


def load_transcripts(transcripts_dir: Path, path: Path, batch_bytes: bytes,
                     prompt: str) -> list[ev.Transcript]:
    """Transcripts du seat dont la description est ``VM evidence <TICKER>[ relance]`` pour
    le ticker de ``path`` ; contrat verifie par ``eval_runner.check_transcript``."""
    ticker = path.stem
    out = []
    for meta_path in sorted(Path(transcripts_dir).glob("*.meta.json")):
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        m = DESC_RE.match(str(meta.get("description", "")))
        if not m or m.group(1) != ticker or meta.get("agentType") != SEAT:
            continue
        jsonl = meta_path.with_name(meta_path.name[: -len(".meta.json")] + ".jsonl")
        records = [json.loads(ln) for ln in jsonl.read_text(encoding="utf-8").splitlines() if ln.strip()]
        raw, v = ev.check_transcript(meta, records, path.resolve(), batch_bytes, prompt, SEAT)
        out.append(ev.Transcript(jsonl.stem.removeprefix("agent-"), meta["description"], 1,
                                 ticker, bool(m.group(2)), raw, tuple(v)))
    return out


def sheet(ticker: str, as_of: str, root_dir: Path, transcripts_dir: Path, root: Path) -> Sheet:
    ticker = norm_ticker(ticker)
    path = batch_path(root_dir, as_of, ticker)
    man_path = path.with_suffix(".manifest.json")
    if not path.is_file() or not man_path.is_file():
        raise SheetMissing(f"batch absent : {path} (lancer d'abord 'vm evidence prepare')")
    batch_bytes = path.read_bytes()
    batch = json.loads(batch_bytes.decode("utf-8"))
    manifest = json.loads(man_path.read_text(encoding="utf-8"))
    if manifest.get("sha256") != batcher.sha256_text(batch["text"]):
        raise SheetError(f"{path} : texte modifie depuis la preparation (sha256)")
    prompt = seat_prompt(root)
    found = load_transcripts(Path(transcripts_dir), path, batch_bytes, prompt)
    chosen = pick_attempt(found, ticker)
    return build_sheet(batch, manifest, chosen.raw_reply or "", chosen.agent_id)


def render(sh: Sheet) -> str:
    lines = [f"{sh.ticker} - preuves moat citees et verifiees (Item 1, 10-K {sh.accession}"
             f"{', depose ' + sh.filed if sh.filed else ''})",
             "Aucune note, aucune classe : la classification moat a echoue (REGISTER H2, H2') ;",
             "rubriques proposees par le LLM, citations verifiees mot pour mot par le code."]
    if sh.truncated:
        lines.append(f"ATTENTION : Item 1 tronque a {batcher.MAX_TEXT_CHARS:,} car.")
    for title, block in (("Preuves", sh.evidence), ("Contre-preuves", sh.counter)):
        lines.append("")
        n = sum(len(v) for v in block.values())
        lines.append(f"{title} ({n})")
        for p in PILLARS:
            for q in block[p]:
                lines.append(f"  [{p}] \"{q.translate(_ASCII)}\"")
        if n == 0:
            lines.append("  (aucune)")
    lines.append("")
    rej = ", ".join(f"{k}={v}" for k, v in sh.rejected.items()) or "aucune"
    lines.append(f"Citations ecartees par le code : {rej}")
    return "\n".join(lines)
