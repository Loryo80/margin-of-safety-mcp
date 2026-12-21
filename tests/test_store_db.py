"""Base locale du serveur (tache 3 du lot 1) : fichier, WAL, schema, transactions."""
from __future__ import annotations

import sqlite3

import pytest

from value_machine.store import db


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv("VALUE_MACHINE_CACHE", str(tmp_path))
    return tmp_path


def test_the_base_is_created_in_the_cache_dir(cache):
    with db.connect() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION == 1
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    conn.close()
    assert (cache / "store" / "vm_store.sqlite").is_file()
    assert {"annual_index", "index_quarters", "company_sheet", "sheet_error"} <= tables


def test_two_connections_read_the_same_row(cache):
    a, b = db.connect(), db.connect()
    try:
        with a:
            a.execute("INSERT INTO sheet_error (cik, accession, server_version, code, tries, updated_at) VALUES (1, 'x', 'v', 'C', 1, 0)")
        assert b.execute("SELECT code FROM sheet_error WHERE cik = 1").fetchall() == [("C",)]
    finally:
        a.close()
        b.close()


def test_an_interrupted_transaction_leaves_no_row(cache):
    conn = db.connect()
    try:
        with pytest.raises(RuntimeError), conn:
            conn.execute("INSERT INTO sheet_error (cik, accession, server_version, code, tries, updated_at) VALUES (1, 'x', 'v', 'C', 1, 0)")
            raise RuntimeError("coupure")
        assert conn.execute("SELECT COUNT(*) FROM sheet_error").fetchone()[0] == 0
    finally:
        conn.close()
    with sqlite3.connect(cache / "store" / "vm_store.sqlite") as other:
        assert other.execute("SELECT COUNT(*) FROM sheet_error").fetchone()[0] == 0
    other.close()


def test_reopening_keeps_the_rows(cache):
    conn = db.connect()
    with conn:
        conn.execute("INSERT INTO sheet_error (cik, accession, server_version, code, tries, updated_at) VALUES (2, 'y', 'v', 'C', 1, 0)")
    conn.close()
    conn = db.connect()
    try:
        assert conn.execute("SELECT cik FROM sheet_error").fetchall() == [(2,)]
    finally:
        conn.close()


def test_a_version_1_base_without_the_new_tables_gets_them(cache):
    """Base ecrite avant la tache 6 (version 1, sans ``sources`` ni ``fsds_revenue``) : tables ajoutees, lignes gardees."""
    path = cache / "store" / "vm_store.sqlite"
    path.parent.mkdir(parents=True)
    with sqlite3.connect(path) as old:
        old.executescript("CREATE TABLE sheet_error (cik INTEGER NOT NULL, accession TEXT NOT NULL, "
                          "server_version TEXT NOT NULL, code TEXT NOT NULL, tries INTEGER NOT NULL, "
                          "updated_at REAL NOT NULL, PRIMARY KEY (cik, accession, server_version));"
                          "INSERT INTO sheet_error VALUES (3, 'z', 'v', 'C', 1, 0); PRAGMA user_version = 1;")
    old.close()
    conn = db.connect()
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert set(db.TABLES) <= tables
        assert conn.execute("SELECT cik FROM sheet_error").fetchall() == [(3,)]
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    finally:
        conn.close()
