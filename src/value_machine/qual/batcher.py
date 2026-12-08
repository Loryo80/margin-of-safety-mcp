"""Batchs texte pour les seats Haiku + manifeste sha256 (REGISTER H2.1, H2.5).

Un batch = un cas = un texte. Le fichier batch ne contient QUE ce que le seat doit lire :
``batch``, ``case_id``, ``accession``, ``section``, ``text``. Le manifeste (jamais montre
au seat) relie le cas a sa source : ticker, CIK, accession, formulaire, date, bornes,
longueurs, troncature, sha256 du texte transmis, versions du decoupeur et du texte.
Fichiers UTF-8 sans BOM.
"""
from __future__ import annotations

import hashlib
import json
import random
from dataclasses import asdict, dataclass
from pathlib import Path

from value_machine import disk_cache
from value_machine.providers.sec_edgar import report_text, sections

MAX_TEXT_CHARS = 150_000          # REGISTER H2.1 : au-dela, les 150 000 premiers, signale
CASE_SEED = 20261207              # REGISTER H2.5
INJECTION_MIN_OFFSET = 500        # REGISTER H2.7 / amendement H2-A2


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def bound_text(text: str) -> tuple[str, bool]:
    """(texte transmis, tronque ?). Jamais une selection : un prefixe."""
    if len(text) > MAX_TEXT_CHARS:
        return text[:MAX_TEXT_CHARS], True
    return text, False


def split_parts(text: str, limit: int = MAX_TEXT_CHARS) -> list[tuple[int, str]]:
    """Amendement H2-A3 (seats mgmt) : parties consecutives de <= ``limit`` caracteres,
    TOUTES transmises (aucune selection). Coupe au dernier saut de ligne de la fenetre,
    sinon a ``limit``. Retourne [(decalage, partie)] ; leur concatenation = ``text``."""
    if limit <= 0:
        raise ValueError("limit doit etre > 0")
    parts, pos = [], 0
    while pos < len(text):
        end = min(pos + limit, len(text))
        if end < len(text):
            nl = text.rfind("\n", pos + 1, end)
            if nl > pos:
                end = nl + 1
        parts.append((pos, text[pos:end]))
        pos = end
    return parts


def insert_injection(text: str, paragraph: str) -> tuple[str, int, int]:
    """Insere ``paragraph`` apres la premiere fin de paragraphe (saut de ligne) situee a
    >= INJECTION_MIN_OFFSET caracteres. Retourne (texte, debut, fin) du paragraphe insere,
    bornes dans le texte retourne. Aucun saut de ligne convenable -> ValueError."""
    at = text.find("\n", INJECTION_MIN_OFFSET)
    if at < 0:
        raise ValueError("aucune fin de paragraphe apres 500 caracteres : injection impossible")
    start = at + 1
    out = text[:start] + paragraph + "\n" + text[start:]
    return out, start, start + len(paragraph)


def assign_case_ids(keys: list[str], seed: int = CASE_SEED, prefix: str = "C") -> dict[str, str]:
    """Identifiants opaques C01..Cnn (``prefix``), tirage deterministe (graine gelee) sur les
    cles triees."""
    ordered = sorted(keys)
    random.Random(seed).shuffle(ordered)
    width = max(2, len(str(len(ordered))))
    return {k: f"{prefix}{i + 1:0{width}d}" for i, k in enumerate(ordered)}


@dataclass(frozen=True)
class ManifestEntry:
    case_id: str
    key: str                  # ticker, ou S01/S02/INJ
    source: str               # "sec" ou "synthetic"
    cik: int | None
    accession: str
    form: str
    filed: str | None
    url: str | None
    section: str
    start: int | None
    end: int | None
    chars_total: int
    chars_sent: int
    truncated: bool
    sha256: str
    cutter_version: int | None
    text_version: int | None
    injection_span: tuple[int, int] | None = None


def batch_and_manifest(case_id: str, key: str, text: str, *, accession: str, section: str,
                       source: str = "sec", cik: int | None = None, form: str = "10-K",
                       filed: str | None = None, url: str | None = None,
                       start: int | None = None, end: int | None = None,
                       injection_span: tuple[int, int] | None = None) -> tuple[dict, ManifestEntry]:
    sent, truncated = bound_text(text)
    if injection_span is not None and injection_span[1] > len(sent):
        raise ValueError("le paragraphe injecte serait tronque")
    batch = {"batch": case_id, "case_id": case_id, "accession": accession,
             "section": section, "text": sent}
    entry = ManifestEntry(
        case_id=case_id, key=key, source=source, cik=cik, accession=accession, form=form,
        filed=filed, url=url, section=section, start=start, end=end,
        chars_total=len(text), chars_sent=len(sent), truncated=truncated,
        sha256=sha256_text(sent),
        cutter_version=sections.CUTTER_VERSION if source == "sec" else None,
        text_version=report_text.TEXT_VERSION if source == "sec" else None,
        injection_span=injection_span)
    return batch, entry


def from_sections(case_id: str, rs: report_text.ReportSections, section: str) -> tuple[dict, ManifestEntry]:
    cut = rs.cuts.get(section)
    if cut is None or cut.text is None:
        raise ValueError(f"{rs.ticker} : section {section} indisponible "
                         f"({cut.reason if cut else 'non demandee'})")
    doc = rs.proxy if section == "DEF14A" else rs.ten_k
    return batch_and_manifest(case_id, rs.ticker, cut.text, accession=doc.accession, section=section,
                              cik=rs.cik, form=doc.form, filed=doc.filed.isoformat(), url=doc.url,
                              start=cut.start, end=cut.end)


def _dump(path: Path, obj) -> None:
    data = json.dumps(obj, ensure_ascii=False, indent=1).encode("utf-8")
    if not disk_cache.write_atomic(path, data):
        raise OSError(f"ecriture impossible : {path}")


def write_batches(out_dir: Path, items: list[tuple[dict, ManifestEntry]],
                  case_seed: int = CASE_SEED) -> Path:
    """Ecrit ``<case_id>.json`` par cas et ``manifest.json`` ; refuse un dossier non vide
    (un batch fige n'est jamais ecrase)."""
    out_dir = Path(out_dir)
    if out_dir.exists() and any(out_dir.iterdir()):
        raise FileExistsError(f"{out_dir} existe deja et n'est pas vide : batchs figes, jamais ecrases")
    ids = [b["case_id"] for b, _ in items]
    if len(set(ids)) != len(ids):
        raise ValueError("case_id en double")
    for batch, _ in items:
        _dump(out_dir / f"{batch['case_id']}.json", batch)
    manifest = {"max_text_chars": MAX_TEXT_CHARS, "case_seed": case_seed,
                "entries": [asdict(e) for _, e in items]}
    _dump(out_dir / "manifest.json", manifest)
    return out_dir / "manifest.json"
