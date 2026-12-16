"""REGISTER S45.5 : SIC 6141 jamais assureur ; companyfacts reels de CACC, RM (6141) et SNFCA (6199)."""
from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from value_machine.quant import financial_family as ffam
from value_machine.quant import parser_xbrl as px

PATH = Path(__file__).parent / "fixtures" / "s45_family.json.gz"
CASES = {c["ticker"]: c for c in json.loads(gzip.decompress(PATH.read_bytes()))["cases"]}


def family(ticker: str, sic=None, **tags) -> str | None:
    """Famille du temoin ; ``tags`` : balise ajoutee au meme depot, au montant des primes."""
    payload = json.loads(json.dumps(CASES[ticker]["companyfacts"]))
    gaap = payload["facts"]["us-gaap"]
    for tag in tags:
        gaap[tag] = gaap["PremiumsEarnedNet"]
    return ffam.detect_family(px.load_company_facts(payload), sic or CASES[ticker]["sic"], as_of=None)


@pytest.mark.parametrize("ticker, sic, expected", [
    ("CACC", "6141", "financial_other"), ("RM", "6141", "financial_other"), ("SNFCA", "6199", "insurer")])
def test_the_witnesses(ticker, sic, expected):
    assert "PremiumsEarnedNet" in CASES[ticker]["companyfacts"]["facts"]["us-gaap"]
    assert CASES[ticker]["sic"] == sic and family(ticker) == expected


@pytest.mark.parametrize("sic", ["6140", "6153", "6199", "6331"])
def test_no_other_code_changes(sic):
    assert family("CACC", sic) == "insurer"


def test_bank_and_bdc_stay_before():
    assert family("CACC", Deposits=1) == "bank" and family("CACC", NetAssetValuePerShare=1) == "bdc"
