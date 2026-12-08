"""Verite terrain H1 : chiffres IMPRIMES des 10-K d'origine d'Alphabet (FY2021-2025).

Chemin independant du XBRL : lit le texte rendu de chaque 10-K (etats financiers et
notes), pas les companyfacts. Pour chaque valeur, garde la ligne exacte du document
comme source. Controles : table du bon exercice, unite (milliers/millions) lue dans
l'en-tete, une seule ligne candidate par libelle dans son bloc.

Usage (documents dans data/raw/googl_10k/, telecharges depuis sec.gov) :
    uv run scripts/extract_googl_ground_truth.py            # affiche, n'ecrit rien
    uv run scripts/extract_googl_ground_truth.py --write    # ecrit tests/fixtures/googl_10k_real.json

Sortie console ASCII. Exit 0 ok, 3 document manquant ou ligne introuvable/ambigue.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "data" / "raw" / "googl_10k"
OUT = ROOT / "tests" / "fixtures" / "googl_10k_real.json"
YEARS = range(2021, 2026)

NUM = re.compile(r"\(?\$?\s?-?\d[\d,]*(?:\.\d+)?\)?")


class Missing(Exception):
    pass


def numbers(line: str) -> list[float]:
    out = []
    for tok in NUM.findall(line):
        t = tok.replace("$", "").replace(",", "").strip()
        neg = t.startswith("(") and t.endswith(")")
        t = t.strip("()").strip()
        if t:
            out.append(-float(t) if neg else float(t))
    return out


def load(fy: int) -> tuple[list[str], str, str]:
    files = sorted(DOCS.glob(f"FY{fy}_*.htm.gz"))
    if not files:
        raise Missing(f"FY{fy}: 10-K absent de {DOCS}")
    from value_machine.providers.sec_edgar.parsers import html_to_text
    raw = gzip.decompress(files[0].read_bytes())
    text = html_to_text(raw.decode("utf-8", "replace"))
    accession = files[0].name.split("_", 1)[1].removesuffix(".htm.gz")
    return text.splitlines(), accession, hashlib.sha256(raw).hexdigest()


def block(lines: list[str], header: str, size: int) -> tuple[int, list[str]]:
    """Le bloc qui suit l'en-tete d'etat financier (celui suivi d'une mention d'unite)."""
    for i, line in enumerate(lines):
        if re.fullmatch(header, line.strip()) and any(
            "millions" in x.lower() for x in lines[i + 1:i + 4]
        ):
            chunk = lines[i:i + size]
            end = next((j for j, x in enumerate(chunk) if x.strip().startswith("See accompanying notes")), len(chunk))
            return i, chunk[:end]
    raise Missing(f"en-tete introuvable : {header}")


def one(lines: list[str], label: str, *, next_line_if_bare: bool = False) -> tuple[str, float]:
    hits = [i for i, x in enumerate(lines) if re.match(label, x.strip())]
    if len(hits) != 1:
        raise Missing(f"{label!r}: {len(hits)} lignes candidates (attendu 1)")
    i = hits[0]
    src = lines[i].strip()
    rest = re.sub(label, "", src, count=1)
    # appels de note colles au libelle ("costs(2)", "(1)(2)") et renvois "(Note 12)" :
    # jamais des montants.
    rest = re.sub(r"\(Note \d+\)", "", rest)
    rest = re.sub(r"^\s*(\(\d\))+", "", rest)
    vals = numbers(rest)
    if not vals and next_line_if_bare:
        src = src + " | " + lines[i + 1].strip()
        vals = numbers(lines[i + 1])
    if not vals:
        raise Missing(f"{label!r}: aucun nombre sur la ligne {src!r}")
    return src, vals[-1]          # derniere colonne = exercice courant


def extract(fy: int) -> dict:
    lines, accession, sha = load(fy)
    rec: dict[str, dict] = {}

    def put(field, src, value, note=""):
        rec[field] = {"value": value, "source": f"10-K FY{fy} ({accession}): {src}", "note": note}

    _, inc = block(lines, r"CONSOLIDATED STATEMENTS OF INCOME", 30)
    for field, label in [
        ("revenue", r"Revenues \$"),
        ("rd_expense", r"Research and development "),
        ("operating_income", r"Income from operations "),
        ("pretax_income", r"Income before (provision for )?income taxes "),
        ("income_tax", r"Provision for income taxes "),
        ("net_income", r"Net income \$"),
    ]:
        put(field, *one(inc, label))
    put("eps_diluted", *one(inc, r"Diluted net income per share", next_line_if_bare=True))

    _, cfs = block(lines, r"CONSOLIDATED STATEMENTS OF CASH FLOWS", 80)
    for field, label, sign in [
        ("ocf", r"Net cash provided by operating activities ", 1),
        ("capex", r"Purchases of property and equipment (?!included)", -1),
        ("sbc", r"Stock-based compensation expense ", 1),
    ]:
        src, v = one(cfs, label)
        put(field, src, sign * v)

    _, bs = block(lines, r"CONSOLIDATED BALANCE SHEETS", 60)
    for field, label in [
        ("cash_and_equivalents", r"Cash and cash equivalents \$"),
        ("marketable_securities_current", r"Marketable securities "),
        ("total_current_assets", r"Total current assets "),
        ("total_current_liabilities", r"Total current liabilities "),
        ("total_liabilities", r"Total liabilities \$?\s?\d"),
        ("stockholders_equity", r"Total stockholders.{1,2}\s?equity "),
        ("long_term_debt_noncurrent", r"Long-term debt "),
        ("operating_lease_liabilities_noncurrent", r"Operating lease liabilities "),
    ]:
        put(field, *one(bs, label))

    # --- actions diluees totales : derniere table du BPA (exercice courant), A + C.
    idx = [i for i, x in enumerate(lines) if x.strip().startswith("Number of shares used in per share computation")]
    last = idx[-1]
    hdr_i = next((j for j in range(last - 1, last - 60, -1) if "Year Ended December 31" in lines[j]), None)
    if hdr_i is None:
        raise Missing(f"FY{fy}: en-tete d'exercice de la table BPA introuvable")
    year_hdr = lines[hdr_i] + " " + lines[hdr_i + 1]
    if not re.search(rf"December 31,?\s*{fy}\b", year_hdr):
        raise Missing(f"table BPA : en-tete {year_hdr!r} n'est pas FY{fy}")
    unit_hdr = next(
        (x for x in reversed(lines[:last]) if re.search(r"in (thousands|millions), except (per share|share)", x, re.IGNORECASE)),
        "",
    )
    scale = 1 / 1000 if "thousand" in unit_hdr.lower() else 1.0
    src = lines[last].strip()
    v = numbers(src.removeprefix("Number of shares used in per share computation"))
    put("diluted_shares_total", src, round((v[0] + v[2]) * scale, 3),
        f"Class A diluted (inclut la conversion de B) + Class C diluted ; unite de la table : {unit_hdr.strip()[:80]!r}")

    # --- dette selon la regle REGISTER : emprunts (valeur comptable, part courante incluse)
    #     + location-financement + papier commercial.
    note_start = next(i for i, x in enumerate(lines) if re.match(r"Total outstanding (long-term )?debt is summarized", x.strip()))
    note = lines[note_start:note_start + 40]
    if fy <= 2023:
        put("debt_gross_per_note", *one(note, r"Total debt "),
            note="Notes + location-financement (presentation FY2021-2023)")
        rec["finance_lease_liabilities_separate"] = {"value": 0.0, "source": "incluses dans 'Total debt' (note Debt)", "note": ""}
    else:
        put("debt_gross_per_note", *one(note, r"Total face value of long-term debt "), note="Notes seules (FY2024+)")
        put("finance_lease_liabilities_separate", *one(lines, r"Total finance lease liabilities "))
    put("debt_unamortized_discount", *one(note, r"Unamortized discount and debt issuance costs", next_line_if_bare=True))
    # Papier commercial : seulement en texte. Valeur + phrase exacte attendue, verifiee
    # dans le paragraphe "Short-Term Debt" de la note.
    cp_value, cp_phrase = {
        2021: (0.0, "We had no commercial paper outstanding as of December 31, 2020 and 2021"),
        2022: (0.0, "We had no commercial paper outstanding as of December 31, 2021 and 2022"),
        2023: (0.0, "We had no commercial paper outstanding as of December 31, 2022 and 2023"),
        2024: (2300.0, ("$2.3 billion of commercial paper outstanding with a weighted-average effective "
                       "interest rate of 4.4% as of December 31, 2024")),
        2025: (0.0, "no commercial paper outstanding as of December 31, 2025"),
    }[fy]
    st_i = next((i for i, x in enumerate(lines) if x.strip() == "Short-Term Debt"), None)
    if st_i is None or cp_phrase not in lines[st_i + 1]:
        raise Missing(f"FY{fy}: phrase papier commercial introuvable : {cp_phrase!r}")
    put("commercial_paper", cp_phrase, cp_value,
        "imprime arrondi au 0.1 Md$ (+/- 50 M$)" if fy == 2024 else "")
    rec["_document_sha256"] = sha
    return rec


DEFS = {
    "revenue": "Income statement - Revenues",
    "operating_income": "Income statement - Income from operations",
    "rd_expense": "Income statement - Research and development",
    "pretax_income": "Income statement - Income before (provision for) income taxes",
    "income_tax": "Income statement - Provision for income taxes",
    "net_income": "Income statement - Net income",
    "eps_diluted": "Income statement - Diluted net income per share (USD)",
    "diluted_shares_total": "EPS note - diluted shares: Class A diluted (includes B conversion) + Class C diluted (millions). NOT A+B+C.",
    "ocf": "Cash flow - Net cash provided by operating activities",
    "capex": "Cash flow - Purchases of property and equipment (positive)",
    "sbc": "Cash flow - Stock-based compensation expense",
    "cash_and_equivalents": "Balance sheet - Cash and cash equivalents",
    "marketable_securities_current": "Balance sheet - Marketable securities",
    "total_current_assets": "Balance sheet - Total current assets",
    "total_current_liabilities": "Balance sheet - Total current liabilities",
    "total_liabilities": "Balance sheet - Total liabilities",
    "stockholders_equity": "Balance sheet - Total stockholders' equity",
    "long_term_debt_noncurrent": "Balance sheet - Long-term debt (as printed that year)",
    "operating_lease_liabilities_noncurrent": "Balance sheet - Operating lease liabilities (non-current)",
    "debt_gross_per_note": "Debt note - 'Total debt' (FY2021-23, incl. finance leases) or 'Total face value' (FY2024+)",
    "debt_unamortized_discount": "Debt note - unamortized discount and issuance costs (negative)",
    "finance_lease_liabilities_separate": "Lease note - total finance lease liabilities when presented apart (FY2024+), else 0",
    "commercial_paper": "Debt note text - commercial paper outstanding at year end",
}


def main() -> int:
    try:
        years = {str(fy): extract(fy) for fy in YEARS}
    except Missing as exc:
        print(f"ERROR: {exc}")
        return 3
    for fy, rec in years.items():
        print(f"=== FY{fy}")
        for k, v in rec.items():
            if k.startswith("_"):
                continue
            print(f"  {k:40s} {v['value']:>14,.3f}  <- {v['source'][38:150]}".encode("ascii", "replace").decode())
    if "--write" in sys.argv:
        doc = {
            "_instructions": [
                ("VERITE TERRAIN : chiffres IMPRIMES des 10-K d'origine (etats + notes), extraits par "
                "scripts/extract_googl_ground_truth.py depuis le texte du document, PAS depuis le XBRL."),
                "Chaque exercice vient de SON 10-K d'origine (regle Point-in-Time first_filed).",
                "Unite : millions USD tels qu'imprimes ; eps_diluted en USD ; diluted_shares_total en millions.",
                "Dette (REGISTER) = debt_gross_per_note + debt_unamortized_discount + finance_lease_liabilities_separate + commercial_paper.",
                "Critere H1 : 0 ecart > 0.5 %.",
            ],
            "company": "Alphabet Inc.", "ticker": "GOOGL", "cik": "0001652044",
            "field_definitions": DEFS,
            "fiscal_years": years,
        }
        OUT.write_text(json.dumps(doc, indent=2, ensure_ascii=True) + "\n", encoding="utf-8", newline="\n")
        print(f"written: {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
