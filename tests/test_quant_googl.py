"""H1 - verite terrain : le pipeline XBRL face aux chiffres IMPRIMES des 10-K d'Alphabet.

tests/fixtures/googl_10k_real.json est produit par scripts/extract_googl_ground_truth.py
depuis le texte des 10-K d'origine (chemin independant du XBRL). Tolerance : 0.5 %
(REGISTER H1). Politique first_filed : chaque exercice face a SON 10-K d'origine.

- Champs directs : serie XBRL (parser_xbrl) ;
- diluted_shares_total : normalizer (tag du 10-K d'origine ou RN / BPA du meme depot) ;
- dette (REGISTER) : financials_10y["debt"] face a la somme des composantes imprimees.
"""
from __future__ import annotations

import gzip
import json
from datetime import date
from pathlib import Path

import pytest

from value_machine.quant import financials_10y as f10
from value_machine.quant import normalizer as nz
from value_machine.quant import parser_xbrl as px

FIX = Path(__file__).parent / "fixtures"
TRUTH = json.loads((FIX / "googl_10k_real.json").read_text(encoding="utf-8"))
TOLERANCE = 0.005  # REGISTER H1 : 0.5 %
MILLION = 1_000_000

# champ -> (tags par priorite, unite XBRL, nature, facteur verite -> XBRL)
DIRECT: dict[str, tuple[list[str], str, str, float]] = {
    "revenue": (px.CHAINS["revenue"], "USD", "flow", MILLION),
    "operating_income": (["OperatingIncomeLoss"], "USD", "flow", MILLION),
    "rd_expense": (["ResearchAndDevelopmentExpense"], "USD", "flow", MILLION),
    "pretax_income": (px.CHAINS["pretax_income"], "USD", "flow", MILLION),
    "income_tax": (["IncomeTaxExpenseBenefit"], "USD", "flow", MILLION),
    "net_income": (["NetIncomeLoss"], "USD", "flow", MILLION),
    "eps_diluted": (["EarningsPerShareDiluted"], "USD/shares", "flow", 1),
    "ocf": (["NetCashProvidedByUsedInOperatingActivities"], "USD", "flow", MILLION),
    "capex": (["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"],
              "USD", "flow", MILLION),
    "sbc": (["ShareBasedCompensation"], "USD", "flow", MILLION),
    "cash_and_equivalents": (["CashAndCashEquivalentsAtCarryingValue"], "USD", "instant", MILLION),
    "marketable_securities_current": (["MarketableSecuritiesCurrent"], "USD", "instant", MILLION),
    "total_current_assets": (["AssetsCurrent"], "USD", "instant", MILLION),
    "total_current_liabilities": (["LiabilitiesCurrent"], "USD", "instant", MILLION),
    "total_liabilities": (["Liabilities"], "USD", "instant", MILLION),
    "stockholders_equity": (["StockholdersEquity"], "USD", "instant", MILLION),
    # Ligne imprimee "Long-term debt" : incluait la location-financement jusqu'en FY2023.
    "long_term_debt_noncurrent": (["LongTermDebtAndCapitalLeaseObligations", "LongTermDebtNoncurrent"],
                                  "USD", "instant", MILLION),
    "operating_lease_liabilities_noncurrent": (["OperatingLeaseLiabilityNoncurrent"], "USD", "instant", MILLION),
}
DEBT_COMPONENTS = ("debt_gross_per_note", "debt_unamortized_discount",
                   "finance_lease_liabilities_separate", "commercial_paper")
DERIVED = {"diluted_shares_total", *DEBT_COMPONENTS}
YEARS = sorted(int(y) for y in TRUTH["fiscal_years"])


def _gap(got: float, expected: float) -> float:
    return abs(got - expected) / abs(expected) if expected else abs(got)


@pytest.fixture(scope="module")
def googl() -> px.CompanyFacts:
    return px.load_company_facts(json.loads(gzip.decompress((FIX / "googl_companyfacts.json.gz").read_bytes())))


@pytest.fixture(scope="module")
def rows(googl):
    return {r.fiscal_year_end.year: r for r in f10.build_financials(googl)}


def test_the_fixture_covers_every_tag_the_code_reads():
    """Un tag lu par le code mais retire de l'extrait se lirait 'absent' a tort."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "build_googl_fixture", Path(__file__).resolve().parents[1] / "scripts" / "build_googl_fixture.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    fixture = json.loads(gzip.decompress((FIX / "googl_companyfacts.json.gz").read_bytes()))
    covered = set(fixture["facts"]["us-gaap"]) | set(fixture["_absent_in_source"])
    missing = mod.wanted_tags() - covered
    assert not missing, f"regenerer la fixture (scripts/build_googl_fixture.py) : {sorted(missing)}"


def test_every_ground_truth_field_is_checked():
    fields = set(TRUTH["field_definitions"])
    assert fields == set(DIRECT) | DERIVED, fields ^ (set(DIRECT) | DERIVED)


def test_every_value_has_a_source():
    for fy, rec in TRUTH["fiscal_years"].items():
        for field, entry in rec.items():
            if not field.startswith("_"):
                assert entry["value"] is not None and entry["source"].strip(), (fy, field)


CASES = [(fy, field) for fy in YEARS for field in DIRECT]


@pytest.mark.parametrize("fy,field", CASES, ids=[f"FY{c[0]}-{c[1]}" for c in CASES])
def test_xbrl_matches_the_printed_10k(googl, fy, field):
    entry = TRUTH["fiscal_years"][str(fy)][field]
    tags, unit, kind, factor = DIRECT[field]
    got = px.resolve_chain(googl, tags, unit=unit, kind=kind).get(date(fy, 12, 31))
    assert got is not None, f"FY{fy} {field}: absent du XBRL ({tags})"
    expected = entry["value"] * factor
    assert _gap(got.value, expected) <= TOLERANCE, (
        f"FY{fy} {field}: XBRL {got.value:,.0f} ({got.tag}, depose {got.filed}) "
        f"vs 10-K {expected:,.0f} ({entry['source']}) -> ecart {_gap(got.value, expected):.3%}"
    )


@pytest.mark.parametrize("fy", YEARS)
def test_total_diluted_shares_match_the_eps_note(googl, fy):
    entry = TRUTH["fiscal_years"][str(fy)]["diluted_shares_total"]
    got = nz.diluted_shares_by_year(googl)[date(fy, 12, 31)]
    assert got.value is not None, f"FY{fy}: actions indisponibles ({got.method})"
    expected = entry["value"] * MILLION
    assert _gap(got.value, expected) <= TOLERANCE, (
        f"FY{fy}: {got.value / MILLION:,.1f} M ({got.method}) vs note BPA {entry['value']:,.1f} M"
    )


@pytest.mark.parametrize("fy", YEARS)
def test_debt_matches_the_register_definition(rows, fy):
    rec = TRUTH["fiscal_years"][str(fy)]
    expected = sum(rec[c]["value"] for c in DEBT_COMPONENTS) * MILLION
    got = rows[fy]["debt"]
    assert got is not None, f"FY{fy}: dette indisponible"
    assert _gap(got, expected) <= TOLERANCE, (
        f"FY{fy}: dette {got / MILLION:,.0f} M ({rows[fy].debt_method}) vs 10-K {expected / MILLION:,.0f} M "
        f"-> ecart {_gap(got, expected):.2%}"
    )


DOCS = Path(__file__).resolve().parents[1] / "data" / "raw" / "googl_10k"


@pytest.mark.slow
@pytest.mark.skipif(not DOCS.is_dir(), reason="10-K locaux absents (data/ non versionne)")
def test_sources_are_verbatim_lines_of_the_local_10k():
    """Les lignes sources existent mot pour mot dans le texte du document d'origine."""
    import hashlib

    from value_machine.providers.sec_edgar.parsers import html_to_text

    for fy in YEARS:
        rec = TRUTH["fiscal_years"][str(fy)]
        [doc] = DOCS.glob(f"FY{fy}_*.htm.gz")
        raw = gzip.decompress(doc.read_bytes())
        assert hashlib.sha256(raw).hexdigest() == rec["_document_sha256"], f"FY{fy}: document different"
        text = html_to_text(raw.decode("utf-8", "replace"))
        for field, entry in rec.items():
            if field.startswith("_") or ":" not in entry["source"]:
                continue
            for part in entry["source"].split(": ", 1)[1].split(" | "):
                assert part in text, (fy, field, part[:80])
