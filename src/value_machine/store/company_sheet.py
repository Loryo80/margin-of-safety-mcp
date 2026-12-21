"""Fiche durable d'une societe et erreurs gardees.

Regle de reutilisation : la fiche d'une societe est la reponse annuelle de `vm_financials` ; sa cle est le dernier
depot annuel connu a la date demandee. Deux dates qui voient le meme dernier depot annuel lisent la meme fiche. Un
nouveau depot annuel, ou une nouvelle version du serveur, donne une cle neuve : l'ancienne fiche reste pour les dates
anciennes.

Cle : ``SheetKey(cik, accession, years, server_version)``. Charge utile : JSON compresse (``disk_cache.pack``) ; une
charge illisible se lit comme une fiche absente (un cache ne fait jamais echouer une analyse). Ecriture en une
transaction : la fiche est entiere ou absente, meme apres une coupure de courant.

Erreurs, par ``(cik, accession, server_version)`` : une erreur notee par une autre version du serveur est ignoree
(une version qui corrige la cause ne la voit pas).
- ``RETRY_AFTER_NEW_FILING`` : gardees pour ce depot ; un nouveau depot annuel (autre ``accession``) n'en voit aucune ;
- tout autre code : ``tries`` monte a chaque ``put_error`` du meme code, plafonne a ``MAX_UPSTREAM_TRIES`` ; un autre
  code repart a 1. L'outil ``vm_company_sheet`` ne garde jamais une panne amont (``UPSTREAM_ERROR``) ni n'utilise
  ``tries`` : seules les erreurs de ``RETRY_AFTER_NEW_FILING`` sont notees.
Une fiche ecrite efface l'erreur de son depot pour sa version.

Fonctions asynchrones : tout acces SQLite passe hors de la boucle (``off_loop.run``, un seul fil), pour qu'une ecriture
qui attend le verrou de la base ne fige pas les autres appels du serveur.
"""
from __future__ import annotations

import gzip
import json
import time
from dataclasses import dataclass

from value_machine import disk_cache
from value_machine.providers.sec_edgar import off_loop
from value_machine.store import db

RETRY_AFTER_NEW_FILING = ("NO_ANNUAL_FINANCIALS", "OUT_OF_SCOPE", "UNSUPPORTED_FILER")
MAX_UPSTREAM_TRIES = 3


@dataclass(frozen=True)
class SheetKey:
    cik: int
    accession: str
    years: int
    server_version: str


@dataclass(frozen=True)
class StoredError:
    code: str
    tries: int
    updated_at: float


def _key(key: SheetKey) -> tuple:
    return key.cik, key.accession, key.years, key.server_version


def _get(key: SheetKey) -> dict | None:
    conn = db.connect()
    try:
        row = conn.execute("SELECT payload FROM company_sheet WHERE cik = ? AND accession = ? AND years = ? "
                           "AND server_version = ?", _key(key)).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    try:
        payload = json.loads(gzip.decompress(row[0]).decode("utf-8"))
    except disk_cache.READ_ERRORS:
        return None
    return payload if isinstance(payload, dict) else None


def _put(key: SheetKey, ticker: str | None, blob: bytes) -> None:
    conn = db.connect()
    try:
        with conn:
            conn.execute("INSERT OR REPLACE INTO company_sheet (cik, accession, years, server_version, ticker, payload, "
                         "stored_at) VALUES (?, ?, ?, ?, ?, ?, ?)", (*_key(key), ticker, blob, time.time()))
            conn.execute("DELETE FROM sheet_error WHERE cik = ? AND accession = ? AND server_version = ?",
                         (key.cik, key.accession, key.server_version))
    finally:
        conn.close()


def _error(cik: int, accession: str, server_version: str) -> StoredError | None:
    conn = db.connect()
    try:
        row = conn.execute("SELECT code, tries, updated_at FROM sheet_error WHERE cik = ? AND accession = ? "
                           "AND server_version = ?", (cik, accession, server_version)).fetchone()
    finally:
        conn.close()
    return None if row is None else StoredError(row[0], row[1], row[2])


def _put_error(cik: int, accession: str, server_version: str, code: str) -> None:
    conn = db.connect()
    try:
        with conn:
            conn.execute(
                "INSERT INTO sheet_error (cik, accession, server_version, code, tries, updated_at) "
                "VALUES (?, ?, ?, ?, 1, ?) ON CONFLICT (cik, accession, server_version) DO UPDATE SET "
                "tries = CASE WHEN sheet_error.code = excluded.code THEN MIN(sheet_error.tries + 1, ?) ELSE 1 END, "
                "code = excluded.code, updated_at = excluded.updated_at",
                (cik, accession, server_version, code, time.time(), MAX_UPSTREAM_TRIES))
    finally:
        conn.close()


async def get(key: SheetKey) -> dict | None:
    return await off_loop.run(_get, key)


async def put(key: SheetKey, ticker: str | None, payload: dict) -> None:
    blob = disk_cache.pack(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    await off_loop.run(_put, key, ticker, blob)


async def error(cik: int, accession: str, server_version: str) -> StoredError | None:
    return await off_loop.run(_error, cik, accession, server_version)


async def put_error(cik: int, accession: str, server_version: str, code: str) -> None:
    await off_loop.run(_put_error, cik, accession, server_version, code)
