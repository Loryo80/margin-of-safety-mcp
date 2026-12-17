"""Racine des tests : jamais de cache disque HTTP partage entre tests (etat cache)."""
from __future__ import annotations

import socket

import pytest


async def no_structure(cik, accession):
    """Structure de calcul et libelles imprimes absents (0.1.15, 0.1.18) : aucun test hors reseau ne la telecharge."""
    return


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


@pytest.fixture(autouse=True)
def _no_network(request, monkeypatch):
    """Suite rapide hors reseau : cles Alpaca retirees (un test qui charge le .env les laisse dans
    l'environnement) et resolution de nom refusee hors de la machine. Sans effet sur ``slow``."""
    if request.node.get_closest_marker("slow"):
        return
    for name in ("ALPACA_API_KEY", "ALPACA_SECRET_KEY"):
        monkeypatch.delenv(name, raising=False)
    real = socket.getaddrinfo

    def local_only(host, *args, **kwargs):
        if host not in (None, "", "localhost", "127.0.0.1", "::1"):
            raise OSError(f"network blocked in fast tests: {host}")
        return real(host, *args, **kwargs)
    monkeypatch.setattr(socket, "getaddrinfo", local_only)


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
    from value_machine.providers.sec_edgar import (
        balance_presentation,
        calculation,
        cash_flow_labels,
        history,
        instance,
        service,
    )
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

    async def no_lease_locations(cik, accession):
        seen.setdefault("lease_locations", []).append(accession)   # S29.11.2 (0.1.21) : seam distinct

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
    monkeypatch.setattr(instance, "fetch_lease_locations", no_lease_locations)
    monkeypatch.setattr(calculation, "fetch_calculation", no_structure)
    monkeypatch.setattr(cash_flow_labels, "fetch_labels", no_structure)
    monkeypatch.setattr(balance_presentation, "fetch_presentation", no_structure)   # S42.3 bis.2 (0.1.31)
    return seen


_FIXTURES = __import__("pathlib").Path(__file__).parent / "fixtures"


@pytest.fixture
def issuer_offline(monkeypatch):
    """Fabrique : ``issuer_offline("MSFT")`` pose les memes seams que ``googl_offline`` depuis
    ``<ticker>_companyfacts.json.gz`` et ``<ticker>_filings.json`` (emetteurs reels). L'instance
    XBRL reste absente."""
    import gzip
    import json

    from value_machine import pipeline
    from value_machine.providers.sec_edgar import (
        balance_presentation,
        calculation,
        cash_flow_labels,
        history,
        instance,
        service,
    )
    from value_machine.quant import parser_xbrl as px

    monkeypatch.setenv("SEC_USER_AGENT", "ValueMachineTests research (tests@value-machine.invalid)")

    def install(ticker):
        key = ticker.lower()
        meta = json.loads((_FIXTURES / f"{key}_filings.json").read_text(encoding="utf-8"))
        raw = json.loads(gzip.decompress((_FIXTURES / f"{key}_companyfacts.json.gz").read_bytes()))
        padded = f"{meta['cik']:010d}"
        rows = tuple(meta["filings"])

        async def resolve(t):
            return {"cik": meta["cik"], "cik_padded": padded, "name": meta["name"], "ticker": t.upper()}

        async def facts(cik):
            return px.load_company_facts(raw)

        async def hist(cik, since):
            kept = tuple(r for r in rows if r["filing_date"] >= since.isoformat())
            return history.FilingHistory(cik, since, kept, True, ())

        async def no_instance(cik, accession):
            return None

        async def submissions(cik_padded):
            return {"cik": meta["cik"], "name": meta["name"], "sic": meta["sic"], "sic_description": None,
                    "exchanges": meta["exchanges"], "fiscal_year_end": meta["fiscal_year_end"],
                    "filings": [], "older_filings_available": False, "older_files": []}

        monkeypatch.setattr(service, "resolve_ticker", resolve)
        monkeypatch.setattr(service, "_submissions", submissions)
        monkeypatch.setattr(pipeline, "company_facts", facts)
        monkeypatch.setattr(history, "filing_history", hist)
        monkeypatch.setattr(instance, "fetch_instance", no_instance)
        monkeypatch.setattr(instance, "fetch_lease_locations", no_instance)
        monkeypatch.setattr(calculation, "fetch_calculation", no_structure)
        monkeypatch.setattr(cash_flow_labels, "fetch_labels", no_structure)
        monkeypatch.setattr(balance_presentation, "fetch_presentation", no_structure)   # S42.3 bis.2 (0.1.31)
        return meta

    return install


@pytest.fixture(autouse=True)
def _debt_files_offline(monkeypatch):
    """S44 (0.1.31) : libelles du bilan et notes de location absents par defaut, page de garde (S46) sans titre, jamais le reseau. Un test des lecteurs
    importe la fonction d'origine."""
    from value_machine.providers.sec_edgar import balance_sheet_labels, instance

    async def absent(cik, accession):
        return None

    monkeypatch.setattr(balance_sheet_labels, "fetch_labels", absent)
    monkeypatch.setattr(instance, "fetch_lease_notes", absent)

    async def untitled(cik, accession):
        return ()

    monkeypatch.setattr(instance, "fetch_cover", untitled)


@pytest.fixture
def real_archive():
    """Demande par un test qui lit l'archive XBRL d'un depot ; les autres voient un depot sans archive."""


@pytest.fixture(autouse=True)
def _raw_files_forgotten(request, monkeypatch):
    """Memoire courte des fichiers bruts (0.1.31) : vide a chaque test, un test ne lit jamais ceux d'un autre."""
    from value_machine.providers.sec_edgar import raw_files

    if "real_archive" not in request.fixturenames:
        async def no_archive(folder):
            return None
        monkeypatch.setattr(raw_files, "_download", no_archive, raising=False)

    raw_files.clear()
    yield
    raw_files.clear()


@pytest.fixture(autouse=True)
def _logging_level_restored():
    """Les scripts de mesure coupent la journalisation (``logging.disable``) pour tout le processus : sans cette remise, un test
    de journal execute ensuite echoue selon l'ordre (``pytest -n``)."""
    import logging

    before = logging.root.manager.disable
    yield
    logging.disable(before)
