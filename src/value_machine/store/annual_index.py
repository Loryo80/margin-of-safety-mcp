"""Latest annual filing (10-K, 10-K/A, 20-F, 20-F/A, 40-F, 40-F/A) of a CIK filed on or before a date.

The ``annual_index`` table is filled quarter by quarter, on demand, from the extracts of
``datasets.ensure_form_index``: start at the quarter of ``min(as_of, today)`` and go back toward 2009 Q1, loading each
missing quarter, until the first quarter that holds an annual filing of this CIK dated on or before ``as_of`` (an older
quarter cannot hold a more recent one). A CIK with no annual filing makes every quarter down to 2009 Q1 load, once for
all CIKs.

Point-in-time: no filing after ``as_of`` is returned. Two filings on the same day: the greater filing number (SEC order
for one filer).

A quarter loaded from a ``final`` extract is never read again; a quarter loaded from a ``partial`` extract is reloaded
(in one transaction: the quarter's rows are deleted, then written again) when its file changes.

Settled index (``settled_through``): the index of a date is safe only if the quarter of ``min(as_of, today)`` comes from
a ``final`` extract, or from a ``partial`` extract downloaded at or after ``settled_cutoff(as_of)`` (the end of the
``as_of`` day at a fixed UTC-5 offset, i.e. 05:00 UTC the next day, plus 6 h = 11:00 UTC); otherwise an annual filing
made that day, or after the download, may be missing. The tool then returns no kept sheet (see ``tools_batch``).
"""
from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from value_machine import disk_cache
from value_machine.providers.sec_edgar import datasets, off_loop
from value_machine.providers.sec_edgar.datasets import AnnualFiling
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode
from value_machine.store import db

FIRST_QUARTER = (2009, 1)


def _quarters_back(end: tuple[int, int]):
    year, quarter = end
    while (year, quarter) >= FIRST_QUARTER:
        yield year, quarter
        year, quarter = (year - 1, 4) if quarter == 1 else (year, quarter - 1)


def _quarter_closed(year: int, quarter: int) -> bool:
    conn = db.connect()
    try:
        row = conn.execute("SELECT closed FROM index_quarters WHERE year = ? AND quarter = ?", (year, quarter)).fetchone()
    finally:
        conn.close()
    return row is not None and bool(row[0])


def _store_quarter(year: int, quarter: int, path: Path, final: bool) -> bool:
    """Charge l'extrait ``path`` dans ``annual_index`` (une transaction) s'il a change ; False si l'extrait est abime.

    Tourne dans l'unique fil de ``off_loop`` : deux chargements du meme trimestre ne s'entrelacent jamais."""
    try:
        rows = datasets.read_extract(path)
        mtime = path.stat().st_mtime_ns
    except disk_cache.READ_ERRORS:
        return False
    conn = db.connect()
    try:
        row = conn.execute("SELECT source_mtime_ns, closed FROM index_quarters WHERE year = ? AND quarter = ?",
                           (year, quarter)).fetchone()
        if row is not None and (row[1] or (row[0] == mtime and not final)):
            return True
        with conn:
            conn.execute("DELETE FROM annual_index WHERE year = ? AND quarter = ?", (year, quarter))
            conn.executemany(
                "INSERT OR REPLACE INTO annual_index (cik, accession, form, filed, year, quarter) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [(r.cik, r.accession, r.form, r.filed.isoformat(), year, quarter) for r in rows])
            conn.execute("INSERT OR REPLACE INTO index_quarters (year, quarter, source_mtime_ns, closed, rows) "
                         "VALUES (?, ?, ?, ?, ?)", (year, quarter, mtime, int(final), len(rows)))
        return True
    finally:
        conn.close()


def _find(cik: int, year: int, quarter: int, as_of: date) -> AnnualFiling | None:
    conn = db.connect()
    try:
        hit = conn.execute(
            "SELECT form, filed, accession FROM annual_index WHERE cik = ? AND year = ? AND quarter = ? "
            "AND filed <= ? ORDER BY filed DESC, accession DESC LIMIT 1",
            (cik, year, quarter, as_of.isoformat())).fetchone()
    finally:
        conn.close()
    return None if hit is None else AnnualFiling(cik, hit[0], date.fromisoformat(hit[1]), hit[2])


def settled_cutoff(as_of: date) -> datetime:
    """Earliest copy time (UTC) that sees every filing of ``as_of``: the end of that day in US Eastern standard time
    (UTC-5) plus a 6-hour margin for the SEC nightly rebuild. The offset is fixed (no ``zoneinfo``); EDT is UTC-4, so
    the fixed -5 is the later, safer bound."""
    return datetime.combine(as_of + timedelta(days=1), time(11, 0), tzinfo=UTC)


def _settled(year: int, quarter: int, as_of: date) -> bool:
    conn = db.connect()
    try:
        row = conn.execute("SELECT source_mtime_ns, closed FROM index_quarters WHERE year = ? AND quarter = ?",
                           (year, quarter)).fetchone()
    finally:
        conn.close()
    if row is None:
        return False
    return bool(row[1]) or datetime.fromtimestamp(row[0] / 1e9, UTC) >= settled_cutoff(as_of)


async def settled_through(as_of: date, *, today: date | None = None) -> bool:
    """Vrai si l'index du trimestre de ``min(as_of, today)`` est sur jusqu'a ``as_of`` (voir l'en-tete du module). A
    appeler apres ``latest_annual`` (qui charge ce trimestre) ; un trimestre non charge n'est pas regle."""
    today = today or date.today()
    day = min(as_of, today)
    year, quarter = datasets.quarter_of(day)
    return await off_loop.run(_settled, year, quarter, as_of)


async def _load(year: int, quarter: int, today: date) -> None:
    if await off_loop.run(_quarter_closed, year, quarter):
        return
    path = await datasets.ensure_form_index(year, quarter, today=today)
    final = path == datasets.extract_path(year, quarter, final=True)
    if not await off_loop.run(_store_quarter, year, quarter, path, final):
        path.unlink(missing_ok=True)          # extrait abime : efface et relu une fois
        path = await datasets.ensure_form_index(year, quarter, today=today)
        if not await off_loop.run(_store_quarter, year, quarter, path, final):
            raise EdgarError(ErrorCode.PARSE_FAILED, f"form.idx extract {year} QTR{quarter} unreadable after download.")


async def preload(until: date, *, today: date | None = None) -> int:
    """Charge tous les trimestres de 2009 T1 a celui de ``min(until, today)`` (un lot qui lira de nombreuses dates,
    avant tout appel d'outil) ; rend le nombre de trimestres parcourus. Memes regles de fraicheur que ``latest_annual``."""
    today = today or date.today()
    quarters = list(_quarters_back(datasets.quarter_of(min(until, today))))
    for year, quarter in reversed(quarters):
        await _load(year, quarter, today)
    return len(quarters)


async def latest_annual(cik: int, as_of: date, *, today: date | None = None) -> AnnualFiling | None:
    """Dernier depot annuel de ``cik`` depose au plus tard a ``as_of`` ; ``None`` s'il n'y en a aucun depuis 2009.

    Tout acces SQLite passe par ``off_loop.run`` : la boucle n'attend jamais la base."""
    today = today or date.today()
    for year, quarter in _quarters_back(datasets.quarter_of(min(as_of, today))):
        await _load(year, quarter, today)
        if (hit := await off_loop.run(_find, cik, year, quarter, as_of)) is not None:
            return hit
    return None
