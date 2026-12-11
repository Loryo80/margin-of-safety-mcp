"""Echelle d'un nombre d'actions etiquete (REGISTER 0.1.17, S20 et S21).

Des depots publient leurs actions en milliers ou en millions avec une etiquette "unites" (McDonald's : 716,4), ou
l'inverse. Deux preuves du MEME depot jugent l'etiquette : resultat net / BPA dilue, et page de garde. On ne corrige que
si elles concordent ; une etiquette contredite sans correction prouvee devient inconnue, jamais devinee."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from value_machine.quant import parser_xbrl as px

SCALES: dict[int, str] = {-6: "1e-6", -3: "1e-3", 0: "", 3: "1e3", 6: "1e6"}
EPS_WINDOW = 3.0
COVER_WINDOW = 5.0
MIN_EPS = 0.02
SUSPECT = "shares_scale_suspect"


@dataclass(frozen=True)
class Verdict:
    value: float | None
    scale: str | None             # "1e3"... si corrige, sinon None
    verified: bool                # au moins une preuve donne la valeur rendue
    suspect: bool = False


def _scale_of(ratio: float, window: float) -> int | None:
    return next((k for k in SCALES if 1 / window <= ratio / 10.0**k <= window), None)


def eps_ratio(tagged: float, net_income: float | None, eps: float | None) -> float | None:
    if net_income is None or eps is None or abs(eps) < MIN_EPS:
        return None
    return abs(net_income / eps) / tagged


def judge(tagged: float, *, net_income: float | None, eps: float | None, cover: float | None) -> Verdict:
    """Table de decision S20.2, deux preuves obligatoires pour corriger (S21.1)."""
    if tagged <= 0:
        return Verdict(tagged, None, False)
    ratio = eps_ratio(tagged, net_income, eps)
    e = None if ratio is None else _scale_of(ratio, EPS_WINDOW)
    c = None if cover is None else _scale_of(cover / tagged, COVER_WINDOW)
    if e == 0 or (e is None and c in (0, None)):
        return Verdict(tagged, None, e == 0 or c == 0)
    if c == e:
        return Verdict(tagged * 10.0**e, SCALES[e], True)
    return Verdict(None, None, False, suspect=True)


def cover_in_filing(cf: px.CompanyFacts, accession: str) -> float | None:
    """Actions de la page de garde d'UN depot : date la plus recente, None si une valeur par classe."""
    facts = [f for f in cf.facts.get(("dei", px.COVER_SHARES_TAG), {}).get("shares", ()) if f.accession == accession]
    if not facts:
        return None
    last = max(f.end for f in facts)
    values = {f.value for f in facts if f.end == last}
    return values.pop() if len(values) == 1 else None


def unique_value(cf: px.CompanyFacts, tags: Sequence[str], *, unit: str, start, end, accession: str) -> float | None:
    """Valeur de la premiere balise qui porte (debut, fin) dans ce depot ; None si absente ou en conflit."""
    for tag in tags:
        values = {f.value for f in cf.facts.get(("us-gaap", tag), {}).get(unit, ())
                  if f.accession == accession and f.start == start and f.end == end}
        if values:
            return values.pop() if len(values) == 1 else None
    return None
