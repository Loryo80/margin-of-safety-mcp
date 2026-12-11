"""Controle du nombre d'actions (REGISTER 0.1.22, S30) : somme des classes lue dans le document XBRL du depot.

companyfacts retire les faits par classe ; le document du depot les garde (``InstanceFact.dims``).
La somme est une PREUVE quand elle concorde avec les actions diluees, jamais un motif de refus.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from value_machine.providers.sec_edgar.instance import InstanceFact
    from value_machine.quant.parser_xbrl import Fact

COVER_FACT = "EntityCommonStockSharesOutstanding"
CLASS_AXIS = "us-gaap:StatementClassOfStockAxis"

# Gardes du mode ``price`` (capitalisation = cours fourni x actions diluees du dernier 10-K).
# Ecart : actions de la page de garde contre actions diluees moyennes du dernier 10-K. Un rapport >= 1,2
# dit que le nombre a bouge depuis ce 10-K (split, meme 6:5, 5:4 ou 4:3 ; emission ou rachat massif ; ou
# valeur de garde fausse). REGISTER "Serveur MCP 0.1.2 - garde de split du mode price (1,2)".
SPLIT_GUARD_RATIO = 1.2
# Fraicheur : depot deja au plus tot le jour du 10-K d'origine du dernier exercice ET au plus
# COVER_MAX_AGE_DAYS avant T. companyfacts perd les faits par classe : le dernier fait sans dimension
# peut dater de plusieurs annees (UPS 2010 contre un 10-K de 2026).
COVER_MAX_AGE_DAYS = 120
# REGISTER 0.1.20, S28.1 : page de garde >= 1,10 x les actions du 10-K (sous le refus de 1,2) -> avertissement.
COVER_GAP_RATIO = 1.10

# Statuts de ``check_shares`` et origine du nombre rendu.
OK, GAP, UNCHECKED, STALE, MISMATCH, INVALID = "ok", "gap", "unchecked", "stale", "mismatch", "invalid"
COVER_PAGE, SUM_OF_CLASSES = "cover_page", "sum_of_classes"


@dataclass(frozen=True)
class ClassSum:
    total: float
    as_of: date
    members: tuple[tuple[str, float], ...]


def sum_of_classes(facts: Sequence[InstanceFact]) -> ClassSum | None:
    """S30.1 : faits ``dei:EntityCommonStockSharesOutstanding`` en actions, a la date la plus recente,
    portant exactement UN axe (``StatementClassOfStockAxis``), au moins deux membres distincts, une
    valeur par membre. Sinon ``None`` (un membre a deux valeurs : pas de somme)."""
    rows = [(f.end, f.dims[0][1], f.value) for f in facts
            if f.name == COVER_FACT and f.taxonomy == "dei" and f.unit == "shares"
            and len(f.dims) == 1 and f.dims[0][0] == CLASS_AXIS]
    if not rows:
        return None
    latest = max(r[0] for r in rows)
    by_member: dict[str, set[float]] = {}
    for end, member, value in rows:
        if end == latest:
            by_member.setdefault(member, set()).add(value)
    if len(by_member) < 2 or any(len(v) != 1 for v in by_member.values()):
        return None
    members = tuple(sorted((m, next(iter(v))) for m, v in by_member.items()))
    return ClassSum(sum(v for _, v in members), latest, members)


@dataclass(frozen=True)
class ShareCheck:
    """Verdict du controle du nombre d'actions. ``status`` : ``ok``, ``gap`` (>= ``COVER_GAP_RATIO``, sous le refus),
    ``unchecked`` (rien ne confirme), ``stale`` et ``mismatch`` (page de garde simple seulement), ``invalid``
    (page de garde de valeur <= 0). ``ratio`` = nombre lu / actions du rapport."""
    status: str
    cover_shares: float | None = None
    cover_filed: date | None = None
    basis: str | None = None
    ratio: float | None = None


def is_fresh(filed: date, last_10k_filed: date, t: date) -> bool:
    """Depot au plus tot le jour du 10-K du dernier exercice et au plus ``COVER_MAX_AGE_DAYS`` avant ``t``."""
    return not (filed < last_10k_filed or filed < t - timedelta(days=COVER_MAX_AGE_DAYS))


def _spread(value: float, report: float) -> float:
    return max(value, report) / min(value, report)


def _from_classes(classes: ClassSum | None, classes_filed: date | None, report: float, last_10k_filed: date,
                  t: date) -> ShareCheck:
    """S30.2 et S30.9 : la somme confirme quand elle est fraiche et que ``max/min`` contre ``report`` est sous
    ``SPLIT_GUARD_RATIO`` ; sinon ``unchecked`` (jamais un refus, jamais un ecart)."""
    if classes is None or classes_filed is None or classes.total <= 0 or not is_fresh(classes_filed, last_10k_filed, t):
        return ShareCheck(UNCHECKED)
    if _spread(classes.total, report) >= SPLIT_GUARD_RATIO:
        return ShareCheck(UNCHECKED)
    ratio = classes.total / report
    return ShareCheck(GAP if ratio >= COVER_GAP_RATIO else OK, classes.total, classes_filed, SUM_OF_CLASSES, ratio)


def check_shares(cover: Fact | None, classes: ClassSum | None, classes_filed: date | None, report_shares: float, *,
                 last_10k_filed: date, t: date) -> ShareCheck:
    """Un seul controle pour les modes ``price`` et Alpaca (REGISTER 0.1.22, S30.2, S30.3, S30.9). ``report_shares`` > 0,
    deja a la base de split voulue par l'appelant. Une page de garde simple fraiche decide seule ; absente, en conflit
    (``cover`` None) ou perimee, la somme des classes peut confirmer. ``stale`` et ``mismatch`` ne viennent que de la
    page de garde simple ; une page perimee sans somme reste ``stale`` (le refus de la 0.1.2 demeure)."""
    if report_shares <= 0:
        return ShareCheck(UNCHECKED)
    if cover is not None:
        if cover.value <= 0:
            return ShareCheck(INVALID, cover.value, cover.filed, COVER_PAGE)
        if is_fresh(cover.filed, last_10k_filed, t):
            ratio = cover.value / report_shares
            status = (MISMATCH if _spread(cover.value, report_shares) >= SPLIT_GUARD_RATIO
                      else GAP if ratio >= COVER_GAP_RATIO else OK)
            return ShareCheck(status, cover.value, cover.filed, COVER_PAGE, ratio)
        if classes is None:
            return ShareCheck(STALE, cover.value, cover.filed, COVER_PAGE)
    return _from_classes(classes, classes_filed, report_shares, last_10k_filed, t)
