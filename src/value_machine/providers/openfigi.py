"""CUSIP -> ticker par OpenFIGI (sans cle ; REGISTER S39.1 : controle de l'unite des 13F par le marche).

- Sans cle : 10 CUSIP par requete, 25 requetes par minute ; une pause entre deux lots.
- Un ticker seulement s'il est le seul ticker distinct des reponses du CUSIP (bourse US) ; ``BRK/B`` -> ``BRK.B``.
- Cache disque (``disk_cache``, 30 jours) : un CUSIP deja vu ne repart pas sur le reseau.
- Jamais d'exception vers l'appelant : une panne rend des CUSIP sans ticker et une raison (le controle de l'unite
  conclut alors ``dollars_unconfirmed``, jamais une valeur multipliee sans preuve).
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx

from value_machine import disk_cache

URL = "https://api.openfigi.com/v3/mapping"
BATCH = 10
PAUSE_S = 2.6                       # 25 requetes par minute sans cle
TIMEOUT = 20.0
CACHE_NAMESPACE = "openfigi"
CACHE_MAX_AGE_S = 30 * 86400.0
_sleep = asyncio.sleep              # remplace dans les tests


def ticker_of(result: Any) -> str | None:
    """Le seul ticker distinct d'une reponse OpenFIGI pour un CUSIP, sinon None."""
    data = result.get("data") if isinstance(result, dict) else None
    tickers = {str(d.get("ticker")).strip() for d in (data or []) if isinstance(d, dict) and d.get("ticker")}
    if len(tickers) != 1:
        return None
    return tickers.pop().replace("/", ".").upper()


def _id_type(cusip: str) -> str:
    """S49.1 : un identifiant commencant par une lettre est un CINS (emetteur etranger), absent de ID_CUSIP."""
    return "ID_CINS" if cusip[:1].isalpha() else "ID_CUSIP"


def _cache_key(cusip: str) -> str:
    return f"cins:{cusip}" if _id_type(cusip) == "ID_CINS" else cusip   # un echec ancien n'est pas relu


async def tickers(cusips: list[str]) -> tuple[dict[str, str], str | None]:
    """({cusip: ticker}, raison) ; un CUSIP sans ticker unique est absent. Raison None si chaque lot a repondu."""
    out: dict[str, str] = {}
    todo: list[str] = []
    for c in dict.fromkeys(cusips):
        hit = disk_cache.get(CACHE_NAMESPACE, _cache_key(c), CACHE_MAX_AGE_S)
        if hit is None:
            todo.append(c)
            continue
        try:
            t = json.loads(hit[0]).get("ticker")
        except (ValueError, AttributeError):
            todo.append(c)
            continue
        if t:
            out[c] = t
    reason = None
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            for i in range(0, len(todo), BATCH):
                if i:
                    await _sleep(PAUSE_S)
                batch = todo[i:i + BATCH]
                r = await client.post(URL, json=[{"idType": _id_type(c), "idValue": c, "exchCode": "US"} for c in batch])
                if r.status_code != 200:
                    return out, f"openfigi_http_{r.status_code}"
                results = r.json()
                if not isinstance(results, list) or len(results) != len(batch):
                    return out, "openfigi_unexpected_response"
                for c, res in zip(batch, results):
                    t = ticker_of(res)
                    disk_cache.put(CACHE_NAMESPACE, _cache_key(c), json.dumps({"ticker": t}))
                    if t:
                        out[c] = t
    except (httpx.HTTPError, ValueError):
        reason = "openfigi_unavailable"
    return out, reason
