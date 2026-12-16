"""Divisions d'actions entre deux 13F (REGISTER S48.1, contrat K3).

Le facteur vient d'Alpaca : (cloture brute / cloture ajustee des divisions) au rapport precedent, divise par le meme
rapport au rapport courant. La liste des operations Alpaca, appariee au CUSIP, designe les lignes a lire ; s'y ajoutent
les lignes "suspectes" (actions x1,5 ou x2/3 a valeur a peu pres stable), dont le ticker vient d'OpenFIGI.
Aucune exception vers l'appelant : un facteur illisible est absent, et le comparateur le dit.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import date, timedelta
from typing import Any

from value_machine.providers import openfigi
from value_machine.providers.prices import alpaca
from value_machine.providers.prices.pit import PriceError

SUSPECT_RATIOS = (1.5, 2.0 / 3.0)
SUSPECT_TOLERANCE = 0.03
SUSPECT_VALUE_WINDOW = (0.65, 1.45)     # meme fenetre que capital-flow : valeur a peu pres stable
EVENT_MARGIN_DAYS = 7
CLOSE_LOOKBACK_DAYS = 10
NO_SPLIT_TOLERANCE = 0.005
SNAP_DENOMINATOR = 100
SNAP_TOLERANCE = 0.002


def suspect(before: Mapping[str, Any], after: Mapping[str, Any]) -> bool:
    ps, cs, pv, cv = before.get("shares"), after.get("shares"), before.get("value_usd"), after.get("value_usd")
    if not ps or not cs or not pv or not cv:
        return False
    if not any(abs(cs / ps / r - 1.0) <= SUSPECT_TOLERANCE for r in SUSPECT_RATIOS):
        return False
    return SUSPECT_VALUE_WINDOW[0] <= cv / pv <= SUSPECT_VALUE_WINDOW[1]


def snap_factor(f: float) -> float:
    """1 a 0,5 % pres ; sinon la fraction de plus petit denominateur a 0,2 % pres ; sinon ``f``."""
    if abs(f - 1.0) <= NO_SPLIT_TOLERANCE:
        return 1.0
    for d in range(1, SNAP_DENOMINATOR + 1):
        n = round(f * d)
        if n and abs(n / d - f) / f <= SNAP_TOLERANCE:
            return n / d
    return f


def _symbol(event: Mapping[str, Any]) -> str | None:
    for key in ("new_symbol", "symbol"):
        s = str(event.get(key) or "").upper()
        if 0 < len(s) <= 6 and s.replace(".", "").isalnum():
            return s
    return None


def _reason(exc: PriceError) -> str:
    return "alpaca_not_configured_or_refused" if isinstance(exc, alpaca.PriceAuthError) else "alpaca_unavailable"


async def read_factors(
    was: Mapping[str, Mapping[str, Any]], now: Mapping[str, Mapping[str, Any]], prior_day: date, current_day: date,
) -> tuple[dict[str, float], set[str], str | None]:
    """({cusip: facteur lu, 1.0 compris}, CUSIP listes dont le facteur est illisible, raison si la liste l'est)."""
    common = [c for c, row in now.items()
              if (row.get("shares") or 0) > 0 and c in was and (was[c].get("shares") or 0) > 0]
    margin = timedelta(days=EVENT_MARGIN_DAYS)
    listed: dict[str, str | None] = {}
    reason = None
    try:
        for event in await alpaca.split_events(prior_day - margin, current_day + margin):
            for key in ("cusip", "old_cusip", "new_cusip"):
                if event.get(key):
                    listed[event[key]] = _symbol(event) or listed.get(event[key])
    except PriceError as exc:
        reason = _reason(exc)
    symbols = {c: listed[c] for c in common if listed.get(c)}
    missing = [c for c in common if c not in symbols and (c in listed or suspect(was[c], now[c]))]
    if missing:
        found, _ = await openfigi.tickers(missing)
        symbols.update(found)
    wanted = sorted(set(symbols.values()))
    closes: dict[tuple[str, date], dict[str, float]] = {}
    if wanted:
        try:
            for day in (prior_day, current_day):
                for adjustment in ("raw", "split"):
                    closes[adjustment, day] = await alpaca.closes_on(wanted, day, adjustment, CLOSE_LOOKBACK_DAYS)
        except PriceError as exc:
            closes, reason = {}, reason or _reason(exc)
    factors: dict[str, float] = {}
    for cusip, symbol in symbols.items():
        values = [closes.get((a, d), {}).get(symbol) for d in (prior_day, current_day) for a in ("raw", "split")]
        if all(v and v > 0 for v in values):
            raw_before, adjusted_before, raw_after, adjusted_after = values
            factors[cusip] = snap_factor((raw_before / adjusted_before) / (raw_after / adjusted_after))
    unchecked = {c for c in common if c in listed and c not in factors}
    return factors, unchecked, reason
