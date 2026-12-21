"""Ventes annuelles lues dans les Financial Statement Data Sets (FSDS) de la SEC, pour le pre-filtre ``vm_prefilter``.

Donnees traitees seulement (decision de l'utilisateur du 2026-12-18) : un trimestre FSDS est telecharge
(``datasets.ensure_fsds``), ses ventes utiles sont ecrites dans ``fsds_revenue`` (une ligne par depot annuel), le
trimestre est note dans ``sources`` (jeu ``fsds``, annee, trimestre, adresse, sha256 du zip, lignes, date), puis le zip
est efface. Un trimestre note n'est jamais retelecharge (un trimestre FSDS publie ne change pas) ; un fichier deja
ingere, reconnu par son sha256, n'est pas relu.

Regle de lecture (celle de ``scripts/fsds_compare.py``) : depots de forme ``FSDS_FORMS`` (``sub.txt``) ; dans
``num.txt``, valeur ``qtrs == 4``, ``uom == "USD"``, sans ``segments`` ni ``coreg``, ``ddate`` egale a la fin
d'exercice du depot (``sub.period``, fin de mois) ; premiere balise presente dans l'ordre de ``REVENUE_TAGS``. Un depot
sans aucune valeur retenue est garde avec ``tag`` et ``value`` nuls (``no_revenue_tag``). Deux lignes retenues de la
meme balise dans un depot : la DERNIERE lue dans ``num.txt`` (comme ``scripts/fsds_compare.py`` ; aucun cas dans les
fichiers 2019, 2020 et 2022).

Regle de la paire (REGISTER, tache 7 ; A a C mot pour mot, decision du controleur du 2026-12-18) :
A. `latest` = among annual FSDS filings (FSDS_FORMS) filed <= as_of, take the greatest fiscal_year_end (period), then
   the last-filed filing for that fiscal year end (ties on filed date: greatest accession).
B. `prior` = the fiscal year ending exactly 12 months before (same month, previous year; FSDS periods are month-ends),
   value read by the same rule (last-filed annual filing filed <= as_of reporting that fiscal year end, tag priority);
   if no such year -> reason `no_prior_year` (so a change of fiscal year end gives `unknown`).
C. Literal rule: if the chosen filing for the latest year has no qualifying revenue tag -> `unknown` /
   `no_revenue_tag` (no fallback to an earlier filing of the same year).
D. prior <= 0 (zero or negative) -> `unknown`, reason `prior_not_positive` (no growth is computed).
Rationale: `unknown` is never a reject; ambiguity costs a full read, never a false reject.

`growth_pct = (latest / prior - 1) * 100`, seulement si `prior > 0`. Decision : `unknown` si `latest` ou `prior` manque
ou si `prior <= 0` ; sinon `pass` si `latest >= min_revenue_usd` et `growth_pct >= min_growth_pct` ; sinon `fail`.
Raisons : `no_annual_filing_in_fsds`, `no_revenue_tag`, `no_prior_year`, `prior_not_positive` ; dans l'outil
seulement : `ticker_unknown`, et `fsds_quarter_not_published` (regle E de ``mcp/tools_batch.py`` : un `fail` dont le
rapport annuel suivant est deja du dans un trimestre FSDS pas encore publie devient `unknown`).

Point-in-Time : aucun depot depose apres ``as_of`` n'est lu (``filed <= as_of``). Fonctions synchrones prenant une
connexion (``ingest``, ``revenue_pair``) ; depuis l'outil, tout acces SQLite passe par ``off_loop.run``.
"""
from __future__ import annotations

import asyncio
import calendar
import csv
import hashlib
import io
import logging
import sqlite3
import time
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from pathlib import Path

from value_machine.providers.sec_edgar import datasets, off_loop
from value_machine.store import db

REVENUE_TAGS = ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet",
                "RevenueFromContractWithCustomerIncludingAssessedTax")
FSDS_FORMS = ("10-K", "10-K/A", "20-F", "40-F")
DATASET = "fsds"
log = logging.getLogger("value_machine.store.fsds")

NO_FILING = "no_annual_filing_in_fsds"
NO_TAG = "no_revenue_tag"
NO_PRIOR = "no_prior_year"
PRIOR_NOT_POSITIVE = "prior_not_positive"
TICKER_UNKNOWN = "ticker_unknown"
NOT_PUBLISHED = "fsds_quarter_not_published"

_TAG_RANK = {t: i for i, t in enumerate(REVENUE_TAGS)}
_TAGS_B = {t.encode("ascii") for t in REVENUE_TAGS}
csv.field_size_limit(2**31 - 1)


@dataclass(frozen=True)
class RevenuePair:
    latest: float | None
    prior: float | None
    fiscal_year_end: date | None
    accession: str | None
    reason: str | None


# ------------------------------------------------------------------ lecture d'un fichier FSDS
def _iso(yyyymmdd: str) -> str:
    return f"{yyyymmdd[:4]}-{yyyymmdd[4:6]}-{yyyymmdd[6:8]}"


def _subs(z: zipfile.ZipFile) -> dict[str, tuple[int, str, str, str]]:
    """Depots de forme ``FSDS_FORMS`` : numero -> (CIK, forme, date de depot ISO, fin d'exercice YYYYMMDD)."""
    out = {}
    with z.open("sub.txt") as fh:
        for s in csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8", errors="replace"), delimiter="\t",
                                quoting=csv.QUOTE_NONE):
            if s.get("form") in FSDS_FORMS and (s.get("cik") or "").isdigit() and s.get("period") and s.get("filed"):
                out[s["adsh"]] = (int(s["cik"]), s["form"], _iso(s["filed"]), s["period"])
    return out


def _revenues(z: zipfile.ZipFile, subs: dict[str, tuple[int, str, str, str]]) -> dict[str, tuple[str, float]]:
    """Numero de depot -> (balise, valeur) : premiere balise presente dans l'ordre de ``REVENUE_TAGS``."""
    found: dict[str, dict[str, float]] = {}
    wanted = {a.encode("ascii") for a in subs}
    with z.open("num.txt") as fh:
        cols = fh.readline().decode("utf-8").rstrip("\r\n").split("\t")
        at = {c: i for i, c in enumerate(cols)}
        i_adsh, i_tag = at["adsh"], at["tag"]
        for raw in fh:
            cells = raw.split(b"\t", max(i_adsh, i_tag) + 1)
            if len(cells) <= max(i_adsh, i_tag) or cells[i_tag] not in _TAGS_B or cells[i_adsh] not in wanted:
                continue
            row = raw.decode("utf-8", errors="replace").rstrip("\r\n").split("\t")

            def cell(name: str, row: list[str] = row) -> str:
                i = at.get(name)
                return row[i] if i is not None and i < len(row) else ""
            adsh, tag = cell("adsh"), cell("tag")
            if cell("qtrs") != "4" or cell("uom") != "USD" or cell("segments") or cell("coreg"):
                continue
            if cell("ddate") != subs[adsh][3] or not cell("value"):
                continue
            try:
                value = float(cell("value"))
            except ValueError:
                continue
            found.setdefault(adsh, {})[tag] = value          # meme balise deux fois : la derniere lue
    return {a: min(tags.items(), key=lambda kv: _TAG_RANK[kv[0]]) for a, tags in found.items()}


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def recorded(conn: sqlite3.Connection, year: int, quarter: int) -> bool:
    return conn.execute("SELECT 1 FROM sources WHERE dataset = ? AND year = ? AND quarter = ?",
                        (DATASET, year, quarter)).fetchone() is not None


def ingest(conn: sqlite3.Connection, path: Path, year: int, quarter: int) -> int:
    """Ventes des depots annuels du fichier FSDS ``path`` ecrites dans ``fsds_revenue`` (une transaction, trimestre
    note dans ``sources``) ; rend le nombre de depots ecrits, 0 si un fichier de meme sha256 a deja ete ingere."""
    digest = _sha256(path)
    if conn.execute("SELECT 1 FROM sources WHERE dataset = ? AND sha256 = ?", (DATASET, digest)).fetchone():
        if not recorded(conn, year, quarter):         # meme fichier deja lu pour un autre trimestre : note, pas relu
            with conn:
                conn.execute("INSERT INTO sources (dataset, year, quarter, url, sha256, rows, ingested_at) "
                             "VALUES (?, ?, ?, ?, ?, 0, ?)",
                             (DATASET, year, quarter, datasets.FSDS_URL(year, quarter), digest, time.time()))
        return 0
    with zipfile.ZipFile(path) as z:
        subs = _subs(z)
        revenue = _revenues(z, subs)
    rows = [(cik, adsh, form, filed, _iso(period), *revenue.get(adsh, (None, None)))
            for adsh, (cik, form, filed, period) in subs.items()]
    with conn:
        conn.executemany("INSERT OR REPLACE INTO fsds_revenue (cik, accession, form, filed, fiscal_year_end, tag, "
                         "value) VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
        conn.execute("INSERT OR REPLACE INTO sources (dataset, year, quarter, url, sha256, rows, ingested_at) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (DATASET, year, quarter, datasets.FSDS_URL(year, quarter), digest, len(rows), time.time()))
    return len(rows)


# ------------------------------------------------------------------ paire et decision
def prior_fiscal_year_end(fiscal_year_end: date) -> date:
    """Fin du mois de meme rang, un an plus tot (les fins d'exercice FSDS sont des fins de mois)."""
    year, month = fiscal_year_end.year - 1, fiscal_year_end.month
    return date(year, month, calendar.monthrange(year, month)[1])


def next_fiscal_year_end(fiscal_year_end: date) -> date:
    """Fin du mois de meme rang, un an plus tard (fin de l'exercice suivant)."""
    year, month = fiscal_year_end.year + 1, fiscal_year_end.month
    return date(year, month, calendar.monthrange(year, month)[1])


def _chosen(rows: Iterable[tuple], fye: str) -> tuple | None:
    """Depot depose en dernier (date de depot, puis numero) parmi ceux de la fin d'exercice ``fye``."""
    return max((r for r in rows if r[1] == fye), key=lambda r: (r[2], r[0]), default=None)


def revenue_pair(conn: sqlite3.Connection, cik: int, as_of: date) -> RevenuePair:
    """Ventes du dernier exercice et de l'exercice precedent de ``cik`` vues a ``as_of`` (regles A, B, C)."""
    rows = conn.execute("SELECT accession, fiscal_year_end, filed, value FROM fsds_revenue WHERE cik = ? "
                        "AND filed <= ?", (cik, as_of.isoformat())).fetchall()
    if not rows:
        return RevenuePair(None, None, None, None, NO_FILING)
    fye = max(r[1] for r in rows)
    latest = _chosen(rows, fye)
    end = date.fromisoformat(fye)
    if latest[3] is None:
        return RevenuePair(None, None, end, latest[0], NO_TAG)
    prior = _chosen(rows, prior_fiscal_year_end(end).isoformat())
    if prior is None or prior[3] is None:
        return RevenuePair(latest[3], None, end, latest[0], NO_PRIOR)
    return RevenuePair(latest[3], prior[3], end, latest[0], PRIOR_NOT_POSITIVE if prior[3] <= 0 else None)


def growth_pct(pair: RevenuePair) -> float | None:
    """Croissance en pourcent ; None si une vente manque ou si ``prior <= 0`` (regle D)."""
    if pair.latest is None or pair.prior is None or pair.prior <= 0:
        return None
    return (pair.latest / pair.prior - 1) * 100


def reason_of(pair: RevenuePair) -> str | None:
    """Raison d'un ``unknown`` : celle de la paire."""
    return pair.reason


def decide(pair: RevenuePair, min_revenue_usd: float, min_growth_pct: float) -> str:
    """``pass``, ``fail`` ou ``unknown`` (jamais un rejet : une donnee qui manque n'ecarte personne)."""
    if growth_pct(pair) is None:
        return "unknown"
    # Comparaison exacte (Fraction) : (latest / prior - 1) * 100 en flottant rate +20 % pile (60e6 / 50e6 -> 19,999...96).
    grows = Fraction(pair.latest) * 100 >= Fraction(pair.prior) * (100 + Fraction(min_growth_pct))
    return "pass" if Fraction(pair.latest) >= Fraction(min_revenue_usd) and grows else "fail"


# ------------------------------------------------------------------ acces asynchrones (outil)
def _recorded(year: int, quarter: int) -> bool:
    conn = db.connect()
    try:
        return recorded(conn, year, quarter)
    finally:
        conn.close()


def _ingest(path: Path, year: int, quarter: int) -> int:
    conn = db.connect()
    try:
        return ingest(conn, path, year, quarter)
    finally:
        conn.close()


def _pairs(ciks: list[int], as_of: date) -> dict[int, RevenuePair]:
    conn = db.connect()
    try:
        return {cik: revenue_pair(conn, cik, as_of) for cik in ciks}
    finally:
        conn.close()


_locks: dict[tuple[int, int], asyncio.Lock] = {}
_locks_loop: asyncio.AbstractEventLoop | None = None


def _lock(year: int, quarter: int) -> asyncio.Lock:
    global _locks_loop
    loop = asyncio.get_running_loop()
    if _locks_loop is not loop:               # verrous lies a la boucle : une nouvelle boucle repart de zero
        _locks.clear()
        _locks_loop = loop
    return _locks.setdefault((year, quarter), asyncio.Lock())


async def is_recorded(year: int, quarter: int) -> bool:
    return await off_loop.run(_recorded, year, quarter)


def drop_zip(year: int, quarter: int) -> None:
    """Efface le zip du trimestre s'il reste sur disque ; un fichier encore ouvert (Windows) reste pour le prochain
    appel, avec une ligne de journal."""
    path = datasets.fsds_path(year, quarter)
    try:
        path.unlink(missing_ok=True)
    except PermissionError:
        log.warning("FSDS %sq%s zip still in use; left for the next call", year, quarter)


async def _ingest_then_drop(path: Path, year: int, quarter: int) -> None:
    try:
        await off_loop.run(_ingest, path, year, quarter)
    finally:
        drop_zip(year, quarter)         # lu ou non : un zip dont la lecture a echoue est retelecharge au prochain appel


async def load_quarter(year: int, quarter: int) -> bool:
    """Trimestre FSDS lu et note s'il ne l'est pas deja ; rend True s'il a ete telecharge dans cet appel. Le zip est
    efface apres lecture. Un 404 (``NO_RESULTS``) remonte a l'appelant.

    Lecture puis effacement forment UNE tache protegee (``asyncio.shield``) : un appel annule pendant la lecture (delai
    de l'outil) laisse cette tache finir, trimestre note ET zip efface."""
    async with _lock(year, quarter):
        if await off_loop.run(_recorded, year, quarter):
            drop_zip(year, quarter)                    # reste d'un appel interrompu
            return False
        path = await datasets.ensure_fsds(year, quarter)
        await asyncio.shield(_ingest_then_drop(path, year, quarter))
        return True


async def pairs(ciks: list[int], as_of: date) -> dict[int, RevenuePair]:
    return await off_loop.run(_pairs, ciks, as_of)
