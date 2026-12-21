"""Connexion a la base locale ``<cache>/store/vm_store.sqlite`` (journal WAL, schema cree si absent).

Atomicite : toute ecriture passe par ``with conn:`` (une transaction). Une exception ou une coupure de courant pendant
l'ecriture laisse la ligne entiere ou absente, jamais a moitie : SQLite annule la transaction non validee a la
reouverture. WAL : plusieurs lecteurs pendant une ecriture (appels paralleles du serveur, scripts).
Une table ajoutee au schema (``TABLES``) est creee a l'ouverture d'une base qui ne l'a pas encore (meme version).
Appels bloquants (jusqu'a ``BUSY_TIMEOUT_S`` si un autre processus ecrit) : depuis du code asynchrone, toujours par
``off_loop.run`` (connexion ouverte, utilisee et fermee dans le meme fil), jamais sur la boucle.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from value_machine.providers.sec_edgar.instance import cache_dir

SCHEMA_VERSION = 1
FILE_NAME = "vm_store.sqlite"
BUSY_TIMEOUT_S = 30.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS index_quarters (
    year INTEGER NOT NULL, quarter INTEGER NOT NULL,
    source_mtime_ns INTEGER NOT NULL, closed INTEGER NOT NULL, rows INTEGER NOT NULL,
    PRIMARY KEY (year, quarter));
CREATE TABLE IF NOT EXISTS annual_index (
    cik INTEGER NOT NULL, accession TEXT NOT NULL, form TEXT NOT NULL, filed TEXT NOT NULL,
    year INTEGER NOT NULL, quarter INTEGER NOT NULL,
    PRIMARY KEY (cik, accession));
CREATE INDEX IF NOT EXISTS annual_index_cik_filed ON annual_index (cik, filed);
CREATE INDEX IF NOT EXISTS annual_index_quarter ON annual_index (year, quarter);
CREATE TABLE IF NOT EXISTS company_sheet (
    cik INTEGER NOT NULL, accession TEXT NOT NULL, years INTEGER NOT NULL, server_version TEXT NOT NULL,
    ticker TEXT, payload BLOB NOT NULL, stored_at REAL NOT NULL,
    PRIMARY KEY (cik, accession, years, server_version));
CREATE TABLE IF NOT EXISTS sheet_error (
    cik INTEGER NOT NULL, accession TEXT NOT NULL, server_version TEXT NOT NULL,
    code TEXT NOT NULL, tries INTEGER NOT NULL, updated_at REAL NOT NULL,
    PRIMARY KEY (cik, accession, server_version));
CREATE TABLE IF NOT EXISTS sources (
    dataset TEXT NOT NULL, year INTEGER NOT NULL, quarter INTEGER NOT NULL, url TEXT NOT NULL,
    sha256 TEXT NOT NULL, rows INTEGER NOT NULL, ingested_at REAL NOT NULL,
    PRIMARY KEY (dataset, year, quarter));
CREATE TABLE IF NOT EXISTS fsds_revenue (
    cik INTEGER NOT NULL, accession TEXT NOT NULL, form TEXT NOT NULL, filed TEXT NOT NULL,
    fiscal_year_end TEXT NOT NULL, tag TEXT, value REAL,
    PRIMARY KEY (cik, accession));
"""
TABLES = ("index_quarters", "annual_index", "company_sheet", "sheet_error", "sources", "fsds_revenue")


def store_dir() -> Path:
    return cache_dir() / "store"


def db_path() -> Path:
    return store_dir() / FILE_NAME


def connect(path: Path | None = None) -> sqlite3.Connection:
    """Connexion ouverte (a fermer par l'appelant) ; cree le dossier, le fichier et le schema s'ils manquent."""
    target = path or db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target, timeout=BUSY_TIMEOUT_S)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, SCHEMA_VERSION):
            raise sqlite3.DatabaseError(f"{target.name}: schema version {version}, expected {SCHEMA_VERSION}")
        if version == 0:                  # une seule transaction : schema et version ensemble, ou rien
            conn.executescript(f"BEGIN;{_SCHEMA}PRAGMA user_version = {SCHEMA_VERSION};COMMIT;")
        elif not set(TABLES) <= {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}:
            conn.executescript(f"BEGIN;{_SCHEMA}COMMIT;")     # base d'une version anterieure : tables ajoutees
    except BaseException:
        conn.close()
        raise
    return conn
