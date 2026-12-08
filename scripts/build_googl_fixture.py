"""Regenere tests/fixtures/googl_companyfacts.json.gz depuis les companyfacts SEC complets.

Garde TOUS les tags lus par le code (financials_10y, normalizer, chaines du parseur) et
par le test H1 (tests/test_quant_googl.py). Les tags demandes mais absents chez la SEC
sont listes dans `_absent_in_source` : le test de couverture distingue ainsi "absent
d'Alphabet" de "oublie dans l'extrait".

Usage : uv run scripts/build_googl_fixture.py   (lit data/raw/googl_companyfacts.json.gz)
"""
from __future__ import annotations

import gzip
import json
import re
from pathlib import Path

from value_machine.quant import financials_10y as f10
from value_machine.quant import normalizer as nz
from value_machine.quant import parser_xbrl as px

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "data" / "raw" / "googl_companyfacts.json.gz"
OUT = ROOT / "tests" / "fixtures" / "googl_companyfacts.json.gz"
H1_TEST = ROOT / "tests" / "test_quant_googl.py"


def wanted_tags() -> set[str]:
    tags = {t for chain, _, _ in f10.CONCEPTS.values() for t in chain}
    tags |= {t for chain in px.CHAINS.values() for t in chain}
    tags |= set(nz.NET_INCOME_CHAIN) | {nz.DILUTED_SHARES_TAG, nz.EPS_DILUTED_TAG} | set(nz.DEBT_TAGS)
    tags |= {"Liabilities"}  # nz.debt_by_year : liste des depots
    # tags cites en dur dans le test H1 : ["TagName"]
    tags |= set(re.findall(r'\["([A-Z][A-Za-z]+)"\]', H1_TEST.read_text(encoding="utf-8")))
    return tags


def main() -> int:
    if not SRC.exists():
        print(f"ERROR: {SRC.relative_to(ROOT)} absent (telecharger companyfacts CIK0001652044)")
        return 3
    full = json.loads(gzip.decompress(SRC.read_bytes()))
    gaap = full["facts"]["us-gaap"]
    tags = sorted(wanted_tags())
    present = [t for t in tags if t in gaap]
    absent = [t for t in tags if t not in gaap]
    out = {
        "cik": full["cik"], "entityName": full["entityName"],
        "_note": "Extrait des companyfacts SEC CIK0001652044 (2026-12-07), valeurs non modifiees. "
                 "Regenere par scripts/build_googl_fixture.py.",
        "_absent_in_source": absent,
        "facts": {"us-gaap": {t: gaap[t] for t in present}},
    }
    raw = json.dumps(out, separators=(",", ":"), sort_keys=True).encode()
    OUT.write_bytes(gzip.compress(raw, mtime=0))
    print(f"{len(present)} tags gardes, {len(absent)} absents de la source : {', '.join(absent)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
