"""Source de prix Alpaca (API de DONNEES uniquement ; aucune route d'ordres n'est appelee).

- Barres journalieres ``adjustment=raw`` (cours bruts), flux SIP (consolide).
- Splits (forward / reverse) et dividendes en especes : ``/v1/corporate-actions``.
- Fusion en ``pit.Bar`` : chaque evenement est rattache a la seance de sa date ex (ou a
  la premiere seance suivante si la date ex n'a pas de barre) ; jamais perdu.
- Controle croise : chaque split doit se voir dans les cours bruts (rapport veille / jour
  ex dans [ratio/2 ; 2 x ratio]) ; sinon PriceError (donnee incoherente, pas un choix).
- Cache disque ``$VALUE_MACHINE_CACHE/prices/alpaca/`` : une serie dont la fin est
  anterieure au jour de son telechargement est immuable ; sinon valable le jour meme.

Erreurs (CLAUDE.md regle 6) : identifiants refuses, panne reseau, HTTP 429/5xx, reponse
non JSON -> erreur fournisseur (exit 2) ; donnee incoherente ou illisible -> PriceError
(exit 3). Un cache illisible n'est jamais une erreur : on re-telecharge.

Identifiants : ALPACA_API_KEY / ALPACA_SECRET_KEY (.env, jamais journalises).
Limites connues : scissions (spin-off) et dividendes en actions non integres au
rendement total (la capitalisation a T n'en depend pas).
"""
from __future__ import annotations

import asyncio
import gzip
import json
import os
import time
from collections.abc import Iterable
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

import httpx

from value_machine import credentials as _creds
from value_machine import disk_cache
from value_machine.providers.prices import pit
from value_machine.providers.prices.pit import Bar, PriceError

BASE_URL = "https://data.alpaca.markets"
KEY_ENV, SECRET_ENV = "ALPACA_API_KEY", "ALPACA_SECRET_KEY"
FEED = "sip"
MULTI_BARS_PATH = "/v2/stocks/bars"
SPLIT_TOLERANCE = 2.0
TIMEOUT = 30.0
# "Aujourd'hui" pour Alpaca = date de New York, pas la date locale : une fin a date seule vaut
# toute la journee de New York, et l'offre gratuite refuse le SIP de moins de 15 minutes. Avec la
# date locale, de minuit a ~6 h a Paris, la fin "hier" (local) etait encore la journee en cours a
# New York -> 403 "recent SIP data". UTC-5 toute l'annee (heure d'hiver de New York) : en heure
# d'ete la date bascule une heure plus tard que le vrai minuit, jamais plus tot ; marge 20 min.
NEW_YORK_UTC_OFFSET = timedelta(hours=-5)
RECENT_DATA_MARGIN = timedelta(minutes=20)
# Rythme et nouvelles tentatives (offre gratuite : ~200 requetes/minute). Un 429, un 5xx ou
# une panne reseau est retente avec attente (Retry-After si fourni) ; au-dela -> erreur
# fournisseur (exit 2), jamais une donnee manquante.
MIN_INTERVAL = float(os.environ.get("ALPACA_MIN_INTERVAL", "0.35"))      # ~170 req/min
MAX_ATTEMPTS = max(1, int(os.environ.get("ALPACA_MAX_ATTEMPTS", "5")))
_next_slot = 0.0
_sleep = asyncio.sleep                     # remplace dans les tests


async def _pace() -> None:
    """Espace les requetes d'au moins MIN_INTERVAL, toutes coroutines confondues (lecture et
    ecriture de ``_next_slot`` sans await entre les deux : atomiques sous asyncio)."""
    global _next_slot
    now = time.monotonic()
    slot = max(now, _next_slot)
    _next_slot = slot + MIN_INTERVAL
    if slot > now:
        await _sleep(slot - now)


def _retry_delay(attempt: int, r: httpx.Response | None) -> float:
    if r is not None:
        try:
            return min(float(r.headers.get("Retry-After", "")), 120.0)
        except ValueError:
            pass
    return min(2.0 * 2 ** attempt, 60.0)


def alpaca_symbol(ticker: str) -> str:
    """Symbole SEC -> Alpaca : classes d'actions en point (SEC ``BF-B`` = Alpaca ``BF.B``)."""
    return ticker.upper().strip().replace("-", ".")


class PriceProviderError(PriceError):
    """Le fournisseur n'a pas repondu correctement (reseau, 429, 5xx, format) : erreur
    d'outil (exit 2), pas une donnee manquante."""


class PriceAuthError(PriceProviderError):
    """Identifiants absents ou refuses, ou donnee hors abonnement."""


def credentials() -> dict[str, str]:
    key, secret = _creds.lookup(KEY_ENV), _creds.lookup(SECRET_ENV)
    if not key or not secret:
        raise PriceAuthError(f"{KEY_ENV} / {SECRET_ENV} are not set")
    return {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}


# ------------------------------------------------------------------ fusion (pur)

def merge(raw_bars: Iterable[dict[str, Any]], actions: dict[str, list[dict[str, Any]]], symbol: str) -> list[Bar]:
    """Barres Alpaca + actions sur titres -> ``pit.Bar`` valides et controlees."""
    days: list[tuple[date, float]] = []
    for b in raw_bars:
        try:
            days.append((date.fromisoformat(str(b["t"])[:10]), float(b["c"])))
        except (KeyError, TypeError, ValueError) as exc:
            raise PriceError(f"{symbol}: unreadable bar {b!r}") from exc
    days.sort()
    splits: dict[date, float] = {}
    dividends: dict[date, float] = {}
    for kind in ("forward_splits", "reverse_splits"):
        for a in actions.get(kind) or []:
            if not isinstance(a, dict) or a.get("symbol") != symbol:
                continue
            try:
                ex = date.fromisoformat(a["ex_date"])
                new, old = float(a["new_rate"]), float(a["old_rate"])
            except (KeyError, TypeError, ValueError) as exc:
                raise PriceError(f"{symbol}: unreadable split {a!r}") from exc
            if not (new > 0 and old > 0):
                raise PriceError(f"{symbol}: split with a non-positive rate {a!r}")
            splits[ex] = splits.get(ex, 1.0) * new / old
    for a in actions.get("cash_dividends") or []:
        if not isinstance(a, dict) or a.get("symbol") != symbol:
            continue
        try:
            ex = date.fromisoformat(a["ex_date"])
            rate = float(a["rate"])
        except (KeyError, TypeError, ValueError) as exc:
            raise PriceError(f"{symbol}: unreadable dividend {a!r}") from exc
        dividends[ex] = dividends.get(ex, 0.0) + rate

    def attach(events: dict[date, float]) -> dict[date, list[float]]:
        out: dict[date, list[float]] = {}
        for ex, v in events.items():
            target = next((d for d, _ in days if d >= ex), None)
            if target is not None and (not days or ex >= days[0][0]):
                out.setdefault(target, []).append(v)
        return out

    s_at, d_at = attach(splits), attach(dividends)
    bars = []
    for d, close in days:
        ratio = 1.0
        for r in s_at.get(d, []):
            ratio *= r
        bars.append(Bar(d, close, ratio, sum(d_at.get(d, []))))
    bars = pit.validate(bars)
    for prev, cur in pairwise(bars):
        if cur.split_ratio != 1.0:
            observed = prev.raw_close / cur.raw_close
            if not (cur.split_ratio / SPLIT_TOLERANCE <= observed <= cur.split_ratio * SPLIT_TOLERANCE):
                raise PriceError(
                    f"{symbol}: split {cur.split_ratio:g} on {cur.day} invisible in the raw prices "
                    f"({prev.raw_close} -> {cur.raw_close})")
    return bars


# ------------------------------------------------------------------ reseau

async def _get(client: httpx.AsyncClient, path: str, q: dict[str, Any]) -> httpx.Response:
    """Une requete, rythmee ; 429 / 5xx / reseau retentes MAX_ATTEMPTS fois au total."""
    for attempt in range(MAX_ATTEMPTS):
        await _pace()
        r = None
        try:
            r = await client.get(path, params=q)
        except httpx.HTTPError as exc:
            if attempt == MAX_ATTEMPTS - 1:
                raise PriceProviderError(f"Alpaca {path}: network failure ({type(exc).__name__})") from exc
        else:
            if not (r.status_code == 429 or r.status_code >= 500):
                return r
            if attempt == MAX_ATTEMPTS - 1:
                raise PriceProviderError(f"Alpaca {path}: HTTP {r.status_code} (provider unavailable)")
        await _sleep(_retry_delay(attempt, r))
    raise PriceProviderError(f"Alpaca {path}: no attempt made")      # inatteignable


async def _paged(client: httpx.AsyncClient, path: str, params: dict[str, Any], key: str) -> list | dict:
    single = key == "bars" and path != MULTI_BARS_PATH      # un symbole : liste ; sinon dictionnaire par cle
    items: list | dict = [] if single else {}
    token = None
    for _ in range(1000):
        q = dict(params, **({"page_token": token} if token else {}))
        r = await _get(client, path, q)
        if r.status_code == 403 and "subscription" in r.text:
            raise PriceAuthError(f"Alpaca: data outside the subscription ({r.text.strip()[:120]})")
        if r.status_code in (401, 403):
            raise PriceAuthError(f"Alpaca refused the credentials (HTTP {r.status_code})")
        if r.status_code != 200:
            raise PriceError(f"Alpaca {path}: HTTP {r.status_code}")      # 404/422 : symbole, requete
        try:
            payload = r.json()
        except ValueError as exc:
            raise PriceProviderError(f"Alpaca {path}: response is not JSON") from exc
        if not isinstance(payload, dict):
            raise PriceProviderError(f"Alpaca {path}: unexpected JSON response")
        page = payload.get(key) or ([] if single else {})
        if single:
            items.extend(page)
        else:
            for k, v in page.items():
                items.setdefault(k, []).extend(v or [])
        token = payload.get("next_page_token")
        if not token:
            return items
    raise PriceProviderError(f"Alpaca {path}: pagination does not end")


async def split_events(start: date, end: date) -> list[dict[str, Any]]:
    """Divisions (et dividendes en actions) de tout le marche entre ``start`` et ``end`` (REGISTER S48.1) : chacune porte
    son CUSIP, donc une requete suffit a designer les lignes d'un 13F a relire."""
    async with httpx.AsyncClient(base_url=BASE_URL, headers=credentials(), timeout=TIMEOUT) as client:
        groups = await _paged(client, "/v1/corporate-actions", {
            "types": "forward_split,reverse_split,stock_dividend",
            "start": start.isoformat(), "end": end.isoformat(), "limit": 1000}, "corporate_actions")
    return [event for events in groups.values() for event in events]


async def closes_on(symbols: list[str], day: date, adjustment: str, lookback_days: int,
                    asof: date | None = None) -> dict[str, float]:
    """{symbole: derniere cloture <= ``day``}, ``adjustment`` = ``raw`` ou ``split``, par lots de 100. Un lot refuse (symbole
    inconnu) est redemande symbole par symbole ; un symbole sans barre est absent. Une panne fournisseur remonte.
    ``asof`` : le symbole est lu comme a cette date (ticker reattribue depuis) ; sans lui, requete inchangee."""
    params = {"timeframe": "1Day", "start": (day - timedelta(days=lookback_days)).isoformat(), "end": day.isoformat(),
              "adjustment": adjustment, "feed": FEED, "limit": 10000}
    if asof is not None:
        params["asof"] = asof.isoformat()
    out: dict[str, float] = {}
    async with httpx.AsyncClient(base_url=BASE_URL, headers=credentials(), timeout=TIMEOUT) as client:
        pending = [symbols[i:i + 100] for i in range(0, len(symbols), 100)]
        while pending:
            batch = pending.pop(0)
            try:
                bars = await _paged(client, MULTI_BARS_PATH, dict(params, symbols=",".join(batch)), "bars")
            except PriceProviderError:
                raise
            except PriceError:
                if len(batch) > 1:
                    pending += [[s] for s in batch]
                continue
            for symbol, rows in bars.items():
                rows = sorted((r for r in rows if str(r["t"])[:10] <= day.isoformat()), key=lambda r: str(r["t"]))
                if rows:
                    out[symbol] = float(rows[-1]["c"])
    return out


async def raw_series(symbol: str, start: date, end: date, asof: date) -> list[tuple[date, float]]:
    """(seance, cloture brute) de ``symbol`` lu comme a ``asof``, triees ; symbole inconnu : liste vide. ``start`` doit
    etre proche de ``asof`` : sur une fenetre posterieure a la fin de la serie, Alpaca rend le titre qui a repris le
    symbole."""
    name = alpaca_symbol(symbol)
    params = {"symbols": name, "timeframe": "1Day", "start": start.isoformat(), "end": end.isoformat(),
              "adjustment": "raw", "feed": FEED, "limit": 10000, "asof": asof.isoformat()}
    async with httpx.AsyncClient(base_url=BASE_URL, headers=credentials(), timeout=TIMEOUT) as client:
        try:
            bars = await _paged(client, MULTI_BARS_PATH, params, "bars")
        except PriceProviderError:
            raise
        except PriceError:
            return []
    return sorted((date.fromisoformat(str(r["t"])[:10]), float(r["c"])) for r in bars.get(name, []))


def _load_cache(path: Path, end: date, today: date) -> list[Bar] | None:
    """Serie en cache encore valable, sinon None. Illisible ou incoherente -> None :
    on re-telecharge, le cache ne fait jamais echouer une valorisation."""
    if not path.is_file():
        return None
    try:
        cached = json.loads(gzip.decompress(path.read_bytes()))
        fetched_on = date.fromisoformat(cached["fetched_on"])
        if not (end < fetched_on or fetched_on == today):
            return None
        return pit.validate([Bar(date.fromisoformat(b["day"]), float(b["raw_close"]),
                                 float(b["split_ratio"]), float(b["dividend"])) for b in cached["bars"]])
    except (*disk_cache.READ_ERRORS, PriceError):
        return None


def _utcnow() -> datetime:
    return datetime.now(UTC)


def market_today(now: datetime | None = None) -> date:
    """Date de New York (UTC-5, prudente) de l'instant ``now`` moins la marge de 20 minutes."""
    now = now or _utcnow()
    return (now + NEW_YORK_UTC_OFFSET - RECENT_DATA_MARGIN).date()


def _cache_path(symbol: str, start: date, end: date) -> Path:
    from value_machine.providers.sec_edgar.instance import cache_dir
    return cache_dir() / "prices" / "alpaca" / f"{symbol}_{start}_{end}.json.gz"


async def fetch_bars(symbol: str, start: date, end: date, *, today: date | None = None) -> list[Bar]:
    """Cours bruts + splits + dividendes de ``symbol`` sur [start, end]."""
    symbol = alpaca_symbol(symbol)
    today = today or market_today()
    # Seances CLOSES seulement : la cloture du jour n'est pas connue avant la fin de seance,
    # et l'offre gratuite refuse le SIP recent (403). T = aujourd'hui -> derniere cloture d'hier.
    end = min(end, today - timedelta(days=1))
    if end < start:
        return []
    path = _cache_path(symbol, start, end)
    if (cached := _load_cache(path, end, today)) is not None:
        return cached
    async with httpx.AsyncClient(base_url=BASE_URL, headers=credentials(), timeout=TIMEOUT) as client:
        raw = await _paged(client, f"/v2/stocks/{symbol}/bars", {
            "timeframe": "1Day", "start": start.isoformat(), "end": end.isoformat(),
            "adjustment": "raw", "feed": FEED, "limit": 10000}, "bars")
        actions = await _paged(client, "/v1/corporate-actions", {
            "symbols": symbol, "types": "forward_split,reverse_split,cash_dividend",
            "start": (start - timedelta(days=7)).isoformat(), "end": end.isoformat(), "limit": 1000},
            "corporate_actions")
    bars = merge(raw, actions, symbol)
    disk_cache.write_atomic(path, gzip.compress(json.dumps({
        "fetched_on": today.isoformat(),
        "bars": [dict(asdict(b), day=b.day.isoformat()) for b in bars]}).encode(), mtime=0))
    return bars
