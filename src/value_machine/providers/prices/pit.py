"""Prix Point-in-Time (PROJECT_PLAN 4.3), fonctions pures, independantes de la source.

Une barre = cours de cloture BRUT (non ajuste) d'une seance + evenements de cette seance
(split, dividende en especes par action, base brute du jour). Toute source doit fournir
ces trois champs ; un cours deja ajuste ne doit jamais entrer ici.

Pourquoi brut : un cours ajuste des splits POSTERIEURS a T, multiplie par un nombre
d'actions depose avant le split, sous-estime la capitalisation a T de tout titre qui a
splitte depuis (look-ahead : les futurs gagnants paraissent bon marche).

- Capitalisation a T = cours brut(T) x actions x splits survenus entre le depot qui donne
  les actions et T (le depot est dans la base de split de sa date).
- Rendement total [a, b] : splits et dividendes reinvestis a la cloture du jour ex.
"""
from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from itertools import pairwise


class PriceError(Exception):
    """Serie de prix inexploitable (ordre, valeurs, trou). Le CLI la traduit en exit 3."""


@dataclass(frozen=True)
class Bar:
    day: date
    raw_close: float
    split_ratio: float = 1.0      # actions nouvelles par action ancienne ce jour (20 pour 20:1)
    dividend: float = 0.0         # especes par action, base brute du jour ex


def validate(bars: Sequence[Bar]) -> list[Bar]:
    """Dates strictement croissantes, cours > 0 finis, split > 0, dividende >= 0."""
    out = list(bars)
    for prev, cur in pairwise(out):
        if cur.day <= prev.day:
            raise PriceError(f"dates not strictly increasing: {prev.day} then {cur.day}")
    for b in out:
        if not (math.isfinite(b.raw_close) and b.raw_close > 0):
            raise PriceError(f"invalid close on {b.day}: {b.raw_close!r}")
        if not (math.isfinite(b.split_ratio) and b.split_ratio > 0):
            raise PriceError(f"invalid split on {b.day}: {b.split_ratio!r}")
        if not (math.isfinite(b.dividend) and b.dividend >= 0):
            raise PriceError(f"invalid dividend on {b.day}: {b.dividend!r}")
    return out


def bar_at(bars: Sequence[Bar], t: date, *, max_staleness_days: int = 7) -> Bar | None:
    """Derniere seance <= t. Plus vieille que ``max_staleness_days`` -> None (suspension,
    radiation, trou de donnees : pas un cours de T)."""
    found = None
    for b in bars:
        if b.day > t:
            break
        found = b
    if found is None or (t - found.day).days > max_staleness_days:
        return None
    return found


def split_factor_between(bars: Sequence[Bar], after: date, until: date) -> float:
    """Produit des splits dont la date ex est dans ]after, until] : convertit un nombre
    d'actions de la base de ``after`` vers celle de ``until``."""
    f = 1.0
    for b in bars:
        if after < b.day <= until:
            f *= b.split_ratio
    return f


@dataclass(frozen=True)
class MarketCap:
    value: float | None
    price_day: date | None = None
    split_factor: float | None = None
    reason: str | None = None


def market_cap_at(bars: Sequence[Bar], t: date, shares: float | None, shares_basis: date | None) -> MarketCap:
    """``shares_basis`` = date de depot de la source des actions (base de split du depot)."""
    if shares is None or shares_basis is None:
        return MarketCap(None, reason="missing_shares")
    if shares <= 0:
        return MarketCap(None, reason="non_positive_shares")
    if shares_basis > t:
        return MarketCap(None, reason="shares_filed_after_t")      # look-ahead interdit
    bar = bar_at(bars, t)
    if bar is None:
        return MarketCap(None, reason="no_price_at_t")
    f = split_factor_between(bars, shares_basis, bar.day)
    return MarketCap(bar.raw_close * shares * f, bar.day, f)


def total_return(bars: Sequence[Bar], start: date, end: date) -> float | None:
    """Rendement total de la cloture de la derniere seance <= start a celle <= end.
    Chaque jour : (cours + dividende) x split / cours de la veille."""
    seq = [b for b in bars if b.day <= end]
    first = bar_at(seq, start)
    last = bar_at(seq, end)
    if first is None or last is None or last.day < first.day:
        return None
    growth, prev = 1.0, first.raw_close
    for b in seq:
        if b.day <= first.day:
            continue
        growth *= (b.raw_close + b.dividend) * b.split_ratio / prev
        prev = b.raw_close
    return growth - 1.0
