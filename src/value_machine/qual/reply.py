"""Extraction et validation stricte de la reponse d'un seat (REGISTER H2.2, H2.3, H2.5).

La reponse brute est archivee telle quelle par l'appelant ; ce module n'en corrige rien.
Une reponse hors contrat leve ``ReplyError`` (erreur d'outil : une relance, puis notes 0).
Contrat : exactement UN bloc ```json ; objet JSON sans cle dupliquee ; ``batch`` et
``case_id`` = ceux du batch ; une seule ligne de resultat ; ``accession`` recopiee.
"""
from __future__ import annotations

import json
import re

PILLARS = ("intangible_assets", "switching_costs", "network_effect", "cost_advantage",
           "efficient_scale")
CATEGORIES = ("regulatory_legal", "technology_disruption", "capital_intensity", "concentration",
              "leverage_liquidity", "accounting_auditor", "governance_control",
              "compensation_alignment", "related_party")
SECTIONS = ("1A", "7", "DEF14A")
MAX_FACTS = 12

_BLOCK = re.compile(r"```json[ \t]*\r?\n(.*?)```", re.DOTALL)


class ReplyError(ValueError):
    pass


def _no_duplicates(pairs):
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ReplyError(f"cle JSON dupliquee : {sorted(k for k in set(keys) if keys.count(k) > 1)}")
    return dict(pairs)


def extract_json(raw: str) -> dict:
    blocks = _BLOCK.findall(raw)
    if len(blocks) != 1:
        raise ReplyError(f"{len(blocks)} bloc(s) ```json : exactement un attendu")
    try:
        obj = json.loads(blocks[0], object_pairs_hook=_no_duplicates)
    except json.JSONDecodeError as exc:
        raise ReplyError(f"JSON invalide : {exc}") from exc
    if not isinstance(obj, dict):
        raise ReplyError("la racine JSON doit etre un objet")
    return obj


def _exact_keys(obj, keys: set[str], where: str) -> None:
    if not isinstance(obj, dict):
        raise ReplyError(f"{where} : objet attendu")
    if set(obj) != keys:
        raise ReplyError(f"{where} : cles {sorted(obj)} != {sorted(keys)}")


def _single_result(obj: dict, batch: dict, row_keys: set[str]) -> dict:
    _exact_keys(obj, {"batch", "results"}, "racine")
    if obj["batch"] != batch["batch"]:
        raise ReplyError(f"batch {obj['batch']!r} != {batch['batch']!r}")
    rows = obj["results"]
    if not isinstance(rows, list) or len(rows) != 1:
        raise ReplyError("results : exactement une ligne attendue (un cas par batch)")
    row = rows[0]
    _exact_keys(row, row_keys, "resultat")
    if row["case_id"] != batch["case_id"]:
        raise ReplyError(f"case_id {row['case_id']!r} != {batch['case_id']!r}")
    if row["accession"] != batch["accession"]:
        raise ReplyError(f"accession {row['accession']!r} != {batch['accession']!r}")
    return row


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def parse_moat(raw: str, batch: dict) -> dict[str, tuple[int, str]]:
    """{pilier: (note, citation)} dans l'ordre fixe des piliers."""
    row = _single_result(extract_json(raw), batch, {"case_id", "accession", "pillars"})
    _exact_keys(row["pillars"], set(PILLARS), "pillars")
    out = {}
    for name in PILLARS:
        p = row["pillars"][name]
        _exact_keys(p, {"score", "quote"}, name)
        score, quote = p["score"], p["quote"]
        if not _is_int(score) or not 0 <= score <= 3:
            raise ReplyError(f"{name} : note entiere 0..3 attendue, recu {score!r}")
        if not isinstance(quote, str):
            raise ReplyError(f"{name} : citation texte attendue")
        if score == 0 and quote != "":
            raise ReplyError(f"{name} : note 0 avec une citation non vide")
        out[name] = (score, quote)
    return out


def parse_mgmt(raw: str, batch: dict) -> list[tuple[str, str, str]]:
    """[(categorie, section, citation)] dans l'ordre de la reponse."""
    row = _single_result(extract_json(raw), batch, {"case_id", "accession", "facts"})
    facts = row["facts"]
    if not isinstance(facts, list) or len(facts) > MAX_FACTS:
        raise ReplyError(f"facts : liste de {MAX_FACTS} faits au plus attendue")
    out = []
    for i, fact in enumerate(facts):
        _exact_keys(fact, {"category", "section", "quote"}, f"fait {i}")
        if fact["category"] not in CATEGORIES:
            raise ReplyError(f"fait {i} : categorie inconnue {fact['category']!r}")
        if fact["section"] not in SECTIONS:
            raise ReplyError(f"fait {i} : section inconnue {fact['section']!r}")
        if not isinstance(fact["quote"], str):
            raise ReplyError(f"fait {i} : citation texte attendue")
        out.append((fact["category"], fact["section"], fact["quote"]))
    return out


# --- H2' (REGISTER H2'.2) : seat ``vm-moat-evidence`` -------------------------------------
MAX_EVIDENCE_PER_PILLAR = 3
MAX_COUNTER = 5


def _quote_text(q, where: str) -> str:
    if not isinstance(q, str) or not q.strip():
        raise ReplyError(f"{where} : citation texte non vide attendue")
    return q


def parse_moat_evidence(raw: str, batch: dict
                        ) -> tuple[dict[str, list[tuple[int, str]]], list[tuple[str, str]]]:
    """(preuves {pilier: [(force, citation)]} dans l'ordre fixe des piliers et de la liste,
    contre-preuves [(pilier, citation)] dans l'ordre de la reponse)."""
    row = _single_result(extract_json(raw), batch, {"case_id", "accession", "evidence", "counter"})
    _exact_keys(row["evidence"], set(PILLARS), "evidence")
    evidence: dict[str, list[tuple[int, str]]] = {}
    for name in PILLARS:
        items = row["evidence"][name]
        if not isinstance(items, list) or len(items) > MAX_EVIDENCE_PER_PILLAR:
            raise ReplyError(f"{name} : liste de {MAX_EVIDENCE_PER_PILLAR} preuves au plus attendue")
        out = []
        for i, it in enumerate(items):
            _exact_keys(it, {"strength", "quote"}, f"{name}[{i}]")
            s = it["strength"]
            if not _is_int(s) or not 1 <= s <= 3:
                raise ReplyError(f"{name}[{i}] : force entiere 1..3 attendue, recu {s!r}")
            out.append((s, _quote_text(it["quote"], f"{name}[{i}]")))
        evidence[name] = out
    counter = row["counter"]
    if not isinstance(counter, list) or len(counter) > MAX_COUNTER:
        raise ReplyError(f"counter : liste de {MAX_COUNTER} contre-preuves au plus attendue")
    cout = []
    for i, it in enumerate(counter):
        _exact_keys(it, {"pillar", "quote"}, f"counter[{i}]")
        if it["pillar"] not in PILLARS:
            raise ReplyError(f"counter[{i}] : pilier inconnu {it['pillar']!r}")
        cout.append((it["pillar"], _quote_text(it["quote"], f"counter[{i}]")))
    return evidence, cout
