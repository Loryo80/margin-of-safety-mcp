"""Racine des tests : jamais de cache disque HTTP partage entre tests (etat cache)."""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_disk_http_cache(monkeypatch, tmp_path):
    monkeypatch.setenv("VALUE_MACHINE_DISK_CACHE", "0")
    # Cache disque (prix, instances, textes) isole par test : un fichier ecrit dans data/cache
    # par une autre session ne doit pas changer un resultat de test.
    monkeypatch.setenv("VALUE_MACHINE_CACHE", str(tmp_path / "vm-cache"))


@pytest.fixture(autouse=True)
def _no_alpaca_wait(monkeypatch):
    """Rythme et attentes Alpaca neutralises (les delais sont enregistres pour les tests)."""
    from value_machine.providers.prices import alpaca

    waits: list[float] = []

    async def fake_sleep(s):
        waits.append(s)
    monkeypatch.setattr(alpaca, "_sleep", fake_sleep)
    monkeypatch.setattr(alpaca, "_next_slot", 0.0)
    return waits


_GOOGL_FIXTURE = __import__("pathlib").Path(__file__).parent / "fixtures" / "googl_companyfacts.json.gz"
_GOOGL_FILINGS = (
    {"accession": "x1", "form": "8-K", "filing_date": "2026-01-10", "items": "4.02"},
    {"accession": "x2", "form": "8-K", "filing_date": "2016-06-01", "items": "2.02"},
    {"accession": "x3", "form": "8-K", "filing_date": "2025-03-01", "items": "4.01"},
)


@pytest.fixture
def googl_offline(monkeypatch):
    """GOOGL hors reseau (seams : ticker, XBRL, historique 8-K, instance). Renvoie un dict d'observations."""
    import gzip
    import json

    from value_machine import pipeline
    from value_machine.providers.sec_edgar import history, instance, service
    from value_machine.quant import parser_xbrl as px

    monkeypatch.setenv("SEC_USER_AGENT", "ValueMachineTests research (tests@value-machine.invalid)")
    seen = {}

    async def resolve(ticker):
        return {"cik": 1652044, "cik_padded": "0001652044", "name": "Alphabet Inc.", "ticker": ticker.upper()}

    async def facts(cik):
        return px.load_company_facts(json.loads(gzip.decompress(_GOOGL_FIXTURE.read_bytes())))

    async def hist(cik, since):
        seen["since"] = since
        return history.FilingHistory(cik, since, _GOOGL_FILINGS, True, ("p-001.json",))

    async def no_instance(cik, accession):
        seen.setdefault("instances", []).append(accession)

    async def submissions(cik_padded):
        # SIC lu par les outils MCP (avertissement secteur financier) ; 7370 = Alphabet
        return {"cik": 1652044, "name": "Alphabet Inc.", "sic": "7370", "sic_description": None,
                "exchanges": [], "fiscal_year_end": "1231", "filings": [],
                "older_filings_available": False, "older_files": []}

    monkeypatch.setattr(service, "resolve_ticker", resolve)
    monkeypatch.setattr(service, "_submissions", submissions)
    monkeypatch.setattr(pipeline, "company_facts", facts)
    monkeypatch.setattr(history, "filing_history", hist)
    monkeypatch.setattr(instance, "fetch_instance", no_instance)
    return seen
