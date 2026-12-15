"""Trimestres fiscaux reconstitues depuis les companyfacts SEC (XBRL), Point-in-Time.

Fonction pure, sans reseau. Regles gelees : docs/REGISTER.md, section "Serveur MCP 0.1.6 -
trimestres et TTM dans vm_financials", points 1 a 4.

- **Periodes reperees par leurs dates** (debut, fin, duree), jamais par les etiquettes
  ``fp`` / ``fy`` (piege 1 de docs/notes/sec-data-traps.md : elles decrivent le depot).
- **Cumul de l'exercice** : fait de flux dont ``start == S`` (debut d'exercice). Duree en
  jours (fin - debut) : 3 mois = 80 a 100, 6 mois = 170 a 200, 9 mois = 260 a 290, exercice =
  fenetre annuelle de parser_xbrl (350 a 380). Hors fenetre : ignore.
- **Squelette ancre sur le chiffre d'affaires** : fins de T1, T2, T3 = fins des cumuls 3, 6,
  9 mois de la chaine ``revenue`` ; T4 = fin d'exercice, une fois le fait annuel de CA
  depose <= T. Les autres champs ne creent ni ne deplacent jamais un trimestre. Debut du
  trimestre k = fin du trimestre k-1 + 1 jour (T1 : S) : sans la fin du trimestre k-1, le
  trimestre k n'est pas date. Ancre = fin la plus recente connue a T (cumul ou exercice) ;
  les trimestres rendus forment la suite contigue qui finit a l'ancre (au plus 4, un trou la
  raccourcit, aucun si l'ancre n'est pas datee), jamais une suite plus ancienne.
- **Valeur d'un trimestre** : premiere methode qui aboutit : ``reported_3m`` (fait publie sur
  le trimestre exact), ``ytd_difference`` (T2, T3 : difference de deux cumuls), ``fy_minus_9m``
  (T4 : exercice - 9 mois). Jamais une difference entre deux balises : si les premiers depots
  different, la paire d'une meme balise qui porte les deux cumuls (amendement 2, REGISTER
  0.1.11) ; aucune, null ``mixed_tags``.
- **Point-in-Time** : aucun fait depose apres T ; ``first_filed`` tous tags confondus par
  periode (debut, fin), a depot egal l'ordre de la chaine (comme ``px.resolve_chain``).
- **Conflit** : deux valeurs pour la meme periode dans un meme depot -> le champ de ce
  trimestre est null ``tag_conflict`` (jamais une exception, jamais un choix).
- **Absent n'est pas zero** : null avec raison ``not_reported``.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from itertools import pairwise

from value_machine.quant import financials_10y as f10
from value_machine.quant import normalizer as nz
from value_machine.quant import parser_xbrl as px
from value_machine.quant import share_scale as ss

FLOW_FIELDS = ("revenue", "operating_income", "net_income", "ocf", "capex", "sbc")
FCF_FIELD = "fcf"                 # derive : ocf - capex du meme trimestre (REGISTER 0.1.19, S24)
FCF_METHOD = "ocf_minus_capex"
MISSING_INPUT = "missing_input"
CAPEX_UNCONFIRMED = "capex_not_confirmed"
# S44.5.1 : SBC annuelle du dernier exercice relue ailleurs que sous ses balises (ou negative) : SBC des trimestres
# et du TTM inconnue, comme le fcf sous ``capex_not_confirmed``
SBC_UNCONFIRMED = "sbc_not_confirmed"
SHARES_FIELD = "diluted_shares"
SHARES_TAG = "WeightedAverageNumberOfDilutedSharesOutstanding"
SHARES_UNIT = "shares"

# Seuil de l'avertissement share_count_jump : copie de pipeline.SPLIT_GUARD_RATIO (deja gele),
# REGISTER 0.1.6 point 8. Recopie ici pour ne pas importer pipeline depuis quant.
SHARE_JUMP_RATIO = 1.2

# Fenetres de duree en jours, bornes incluses (REGISTER 0.1.6, point 2)
QUARTER_DAYS = (80, 100)
HALF_DAYS = (165, 200)
NINE_DAYS = (248, 290)
ANNUAL_DAYS = (px.ANNUAL_MIN_DAYS, px.ANNUAL_MAX_DAYS)

QUARTERLY_FORMS = frozenset({"10-Q", "10-Q/A", "10-K", "10-K/A"})
TEN_Q_FORMS = frozenset({"10-Q", "10-Q/A"})

# Raisons d'une valeur absente
NOT_REPORTED = "not_reported"
MIXED_TAGS = "mixed_tags"
TAG_CONFLICT = "tag_conflict"
NOT_DERIVABLE = "not_derivable_from_cumulative"
INCOMPLETE = "incomplete_quarters"
NO_QUARTERLY = "no_quarterly_data"
FOREIGN = "foreign_annual_filer"
SHARE_JUMP = "share_count_jump"
SPLIT_BASIS_UNKNOWN = "split_basis_unknown"
SPLIT_FACTOR_UNKNOWN = "split_factor_unknown"

# Methodes
REPORTED_3M = "reported_3m"
SUM_OF_4 = "sum_of_4_quarters"
LATEST_QUARTER = "latest_quarter"
FY_WEIGHTED_AVERAGE = "fiscal_year_weighted_average"
YTD_DIFFERENCE = "ytd_difference"
FY_MINUS_9M = "fy_minus_9m"

TAXONOMY = "us-gaap"
FLOW_UNIT = "USD"

# Memes chaines que les exercices annuels (REGISTER 0.1.6, point 1) ; operating_income sans
# le repli annuel RAI + interets, net_income sans les replis A5.2.
FLOW_CHAINS: dict[str, tuple[str, ...]] = {
    "revenue": tuple(px.CHAINS["revenue"]),
    "operating_income": ("OperatingIncomeLoss",),
    "net_income": tuple(nz.NET_INCOME_CHAIN),
    "ocf": tuple(f10.CONCEPTS["ocf"][0]),
    "capex": tuple(f10.CONCEPTS["capex"][0]),
    "sbc": tuple(f10.CONCEPTS["sbc"][0]),
}

# Fenetre du cumul qui fixe la fin du trimestre k (T1, T2, T3)
_CUMULATIVE_WINDOWS = (QUARTER_DAYS, HALF_DAYS, NINE_DAYS)
_ONE_DAY = timedelta(days=1)


@dataclass(frozen=True)
class QValue:
    value: float | None
    reason: str | None
    method: str | None
    sources: tuple[str, ...]          # numeros de depot des composantes
    tag: str | None = None            # balise lue (S27), None si derive ou sans balise


@dataclass(frozen=True)
class Quarter:
    fiscal_year_start: date
    fiscal_quarter: int               # 1..4
    period_start: date
    period_end: date
    values: dict[str, QValue]         # FLOW_FIELDS + SHARES_FIELD
    diluted_shares_latest_basis: float | None = None   # valeur x facteur du depot source
    diluted_shares_latest_basis_reason: str | None = None  # split_basis_unknown | split_factor_unknown


@dataclass(frozen=True)
class _Period:
    """Une periode (debut, fin) d'une balise : premier fait depose <= T, et conflit eventuel."""
    fact: px.Fact
    conflict: bool


# balise -> (debut, fin) -> periode
_Index = Mapping[str, Mapping[tuple[date, date], _Period]]


def _within(days: int, window: tuple[int, int]) -> bool:
    lo, hi = window
    return lo <= days <= hi


def _index(cf: px.CompanyFacts, tags: Sequence[str], *, unit: str, t: date) -> _Index:
    out: dict[str, dict[tuple[date, date], _Period]] = {}
    for tag in tags:
        facts = [f for f in cf.facts.get((TAXONOMY, tag), {}).get(unit, ())
                 if f.form in QUARTERLY_FORMS and f.filed <= t and f.start is not None]
        # conflit : meme periode (debut, fin), meme depot, valeurs differentes
        seen: dict[tuple[date, date, str], float] = {}
        conflicts: set[tuple[date, date]] = set()
        for f in facts:
            key = (f.start, f.end, f.accession)
            if key in seen and seen[key] != f.value:
                conflicts.add((f.start, f.end))
            seen.setdefault(key, f.value)
        first: dict[tuple[date, date], px.Fact] = {}
        for f in sorted(facts, key=lambda f: (f.filed, f.accession)):
            first.setdefault((f.start, f.end), f)
        out[tag] = {p: _Period(f, p in conflicts) for p, f in first.items()}
    return out


def _resolve(index: _Index, chain: Sequence[str], start: date, end: date) -> _Period | None:
    """Valeur d'une periode pour une chaine : depot le plus ancien tous tags confondus, a
    depot egal l'ordre de la chaine. Le fait retenu garde sa balise (regle mixed_tags)."""
    best: tuple[tuple[date, int], _Period] | None = None
    for rank, tag in enumerate(chain):
        p = index[tag].get((start, end))
        if p is None:
            continue
        key = (p.fact.filed, rank)
        if best is None or key < best[0]:
            best = (key, p)
    return None if best is None else best[1]


def _cumulative_end(index: _Index, chain: Sequence[str], s: date,
                    window: tuple[int, int]) -> date | None:
    """Fin du cumul de CA commencant a s dans la fenetre donnee (le premier depose)."""
    best: tuple[date, date, int] | None = None
    for rank, tag in enumerate(chain):
        for (start, end), p in index[tag].items():
            if start != s or not _within((end - start).days, window):
                continue
            key = (p.fact.filed, end, rank)
            if best is None or key < best:
                best = key
    return None if best is None else best[1]


def _annual_known(index: _Index, chain: Sequence[str], s: date, fy_end: date | None) -> bool:
    """Fait annuel de CA (s, fin) depose <= T : le T4 existe."""
    return (fy_end is not None and _within((fy_end - s).days, ANNUAL_DAYS)
            and any((s, fy_end) in index[tag] for tag in chain))


def _known_ends(index: _Index, chain: Sequence[str], s: date, fy_end: date | None) -> set[date]:
    """Toutes les fins connues a T d'un exercice : cumuls de CA (3, 6, 9 mois) commencant a s
    et fin d'exercice si son fait annuel est depose."""
    ends = {end for tag in chain for (start, end) in index[tag]
            if start == s and any(_within((end - start).days, w) for w in _CUMULATIVE_WINDOWS)}
    if _annual_known(index, chain, s, fy_end):
        ends.add(fy_end)
    return ends


def _year_skeleton(index: _Index, chain: Sequence[str], s: date,
                   fy_end: date | None) -> list[tuple[int, date, date]]:
    """(k, debut, fin) des trimestres dates d'un exercice : fin du trimestre k et fin du
    trimestre k-1 connues (T1 : S). Un trou ne date pas le trimestre qui le suit."""
    ends = [_cumulative_end(index, chain, s, w) for w in _CUMULATIVE_WINDOWS]
    ends.append(fy_end if _annual_known(index, chain, s, fy_end) else None)
    out: list[tuple[int, date, date]] = []
    prevs = [s - _ONE_DAY, *ends[:-1]]
    for k, (prev_end, end) in enumerate(zip(prevs, ends, strict=True), start=1):
        if end is None or prev_end is None or end <= prev_end:
            continue
        out.append((k, prev_end + _ONE_DAY, end))
    return out


def _null(reason: str) -> QValue:
    return QValue(None, reason, None, ())


def _sources(*periods: _Period) -> tuple[str, ...]:
    return tuple(dict.fromkeys(p.fact.accession for p in periods))


def _difference(minuend: _Period | None, subtrahend: _Period | None, method: str) -> QValue:
    if minuend is None or subtrahend is None:
        return _null(NOT_REPORTED)
    if minuend.conflict or subtrahend.conflict:
        return _null(TAG_CONFLICT)
    if minuend.fact.tag != subtrahend.fact.tag:
        return _null(MIXED_TAGS)
    return QValue(float(minuend.fact.value - subtrahend.fact.value), None, method,
                  _sources(minuend, subtrahend), minuend.fact.tag)


def _same_tag_pair(index: _Index, chain: Sequence[str], s: date, end: date,
                   prev_end: date) -> tuple[_Period | None, _Period | None]:
    """Composantes d'une difference (cumul (s, end) moins cumul (s, prev_end)), REGISTER 0.1.11.

    Premiers faits deposes tous tags confondus ; s'ils portent deux balises differentes, la
    paire d'une seule balise qui porte les deux periodes : depot le plus tardif des deux le
    plus ancien, a egalite l'ordre de la chaine. Aucune : la paire d'origine (mixed_tags)."""
    minuend, subtrahend = _resolve(index, chain, s, end), _resolve(index, chain, s, prev_end)
    if minuend is None or subtrahend is None or minuend.fact.tag == subtrahend.fact.tag:
        return minuend, subtrahend
    best: tuple[tuple[date, int], tuple[_Period, _Period]] | None = None
    for rank, tag in enumerate(chain):
        a, b = index[tag].get((s, end)), index[tag].get((s, prev_end))
        if a is None or b is None:
            continue
        key = (max(a.fact.filed, b.fact.filed), rank)
        if best is None or key < best[0]:
            best = (key, (a, b))
    return (minuend, subtrahend) if best is None else best[1]


def _flow_value(index: _Index, chain: Sequence[str], s: date, k: int,
                start: date, end: date) -> QValue:
    # (1) publie sur le trimestre exact
    p = _resolve(index, chain, start, end)
    if p is not None and _within((end - start).days, QUARTER_DAYS):
        if p.conflict:
            return _null(TAG_CONFLICT)
        return QValue(float(p.fact.value), None, REPORTED_3M, _sources(p), p.fact.tag)
    if k == 1:
        return _null(NOT_REPORTED)
    # (2) T2, T3 : difference de cumuls ; (3) T4 : exercice - 9 mois. Les deux commencent a S.
    method = FY_MINUS_9M if k == 4 else YTD_DIFFERENCE
    prev_end = start - _ONE_DAY
    return _difference(*_same_tag_pair(index, chain, s, end, prev_end), method)


def _split_basis_unknown(fact: px.Fact, eps_filings: Mapping[str, tuple[date, object]],
                         factors: Mapping[str, float]) -> bool:
    """Amendement 1 du 0.1.6 : 10-Q entre deux depots annuels a BPA (connus a T) de facteurs
    differents (dernier depose avant ou le jour du 10-Q, premier depose apres) -> sa base de
    split ne peut pas etre etablie (ses actions peuvent etre deja apres le split)."""
    if fact.form not in TEN_Q_FORMS:
        return False
    before = [a for a, (filed, _) in eps_filings.items() if filed <= fact.filed and a in factors]
    after = [a for a, (filed, _) in eps_filings.items() if filed > fact.filed and a in factors]
    return bool(before and after) and factors[before[-1]] != factors[after[0]]


def _shares_value(cf: px.CompanyFacts, index: _Index, factors: Mapping[str, float],
                  eps_filings: Mapping[str, tuple[date, object]], s: date, k: int, start: date,
                  end: date) -> tuple[QValue, float | None, str | None]:
    """Actions diluees d'un trimestre : fait de 3 mois seulement (une moyenne ne se soustrait
    pas) ; avec la valeur en base de split la plus recente (facteur du depot source) et la
    raison de son absence (``split_basis_unknown``, amendement 1)."""
    chain = (SHARES_TAG,)
    p = _resolve(index, chain, start, end)
    if p is not None and _within((end - start).days, QUARTER_DAYS):
        if p.conflict:
            return _null(TAG_CONFLICT), None, None
        f = p.fact
        v = ss.judge(f.value, cover=ss.cover_in_filing(cf, f.accession),
                     net_income=ss.unique_value(cf, nz.NET_INCOME_CHAIN, unit=FLOW_UNIT, start=start, end=end,
                                                accession=f.accession),
                     eps=ss.unique_value(cf, (nz.EPS_DILUTED_TAG,), unit="USD/shares", start=start, end=end,
                                         accession=f.accession))
        if v.suspect:                                   # REGISTER 0.1.17, S20
            return _null(ss.SUSPECT), None, ss.SUSPECT
        method = REPORTED_3M if v.scale is None else f"{REPORTED_3M}_rescaled_{v.scale}"
        reported = QValue(float(v.value), None, method, _sources(p))
        if _split_basis_unknown(p.fact, eps_filings, factors):
            return reported, None, SPLIT_BASIS_UNKNOWN
        factor = nz.factor_for(cf, p.fact.accession, p.fact.filed, factors)
        if factor is None:
            return reported, None, SPLIT_FACTOR_UNKNOWN
        return reported, float(v.value) * factor, None
    # un cumul (6 mois, 9 mois, exercice) existe sans fait de 3 mois : non derivable
    if k > 1 and _resolve(index, chain, s, end) is not None:
        return _null(NOT_DERIVABLE), None, None
    return _null(NOT_REPORTED), None, None


def quarters(cf: px.CompanyFacts, *, fiscal_years: Sequence[tuple[date, date]],
             t: date, revenue_tag: str | None = None) -> list[Quarter]:
    """Les 4 derniers trimestres connus a ``t`` (au plus), du plus ancien au plus recent.

    La suite finit toujours au dernier trimestre dont la fin est connue a ``t`` ; un trou la
    raccourcit (au plus 4, eventuellement aucun), jamais une suite plus ancienne.

    ``fiscal_years`` : (debut S, fin) des exercices connus, du plus ancien au plus recent ;
    l'exercice en cours commence le lendemain de la fin du dernier.

    ``revenue_tag`` (REGISTER 0.1.13, B7) : les valeurs du CA (trimestres, T4, TTM) viennent de
    cette seule balise, null ``not_reported`` sans fait, jamais un repli sur la balise de contrats ;
    le squelette et l'ancre (dates) utilisent cette balise ET la chaine habituelle, pour que les
    autres champs gardent leurs valeurs.
    """
    if not fiscal_years:
        return []
    years: list[tuple[date, date | None]] = list(fiscal_years)
    years.append((fiscal_years[-1][1] + _ONE_DAY, None))

    # valeurs du CA : la balise donnee seule ; dates (squelette, ancre) : cette balise et la chaine
    chains = {**FLOW_CHAINS, "revenue": (revenue_tag,)} if revenue_tag else FLOW_CHAINS
    rev_chain = tuple(dict.fromkeys((revenue_tag, *FLOW_CHAINS["revenue"]))) if revenue_tag else FLOW_CHAINS["revenue"]
    indexes = {field: _index(cf, chain, unit=FLOW_UNIT, t=t) for field, chain in chains.items()}
    indexes["revenue"] = _index(cf, rev_chain, unit=FLOW_UNIT, t=t)
    shares_index = _index(cf, (SHARES_TAG,), unit=SHARES_UNIT, t=t)
    factors = nz.split_factors_by_filing(cf, as_of=t)
    eps_filings = px.annual_filings(cf, nz.EPS_DILUTED_TAG, unit="USD/shares", as_of=t)
    # ancre (REGISTER 0.1.6, point 2) : la fin la plus recente connue a T, cumul de CA ou
    # fin d'exercice. La suite rendue finit a cette ancre, jamais avant : si le trimestre de
    # l'ancre n'est pas date (trou), rien n'est rendu plutot qu'une suite perimee.
    known = set().union(*(_known_ends(indexes["revenue"], rev_chain, s, fy_end)
                          for s, fy_end in years))
    if not known:
        return []
    anchor = max(known)
    skeleton = [(s, k, start, end)
                for s, fy_end in years
                for k, start, end in _year_skeleton(indexes["revenue"], rev_chain, s, fy_end)]
    skeleton.sort(key=lambda x: x[3])
    if not skeleton or skeleton[-1][3] != anchor:
        return []

    # suite contigue finissant a l'ancre (au plus 4, eventuellement moins)
    run = [skeleton[-1]]
    for cand in reversed(skeleton[:-1]):
        if len(run) == 4 or cand[3] + _ONE_DAY != run[0][2]:
            break
        run.insert(0, cand)

    out: list[Quarter] = []
    for s, k, start, end in run:
        values = {field: _flow_value(indexes[field], chains[field], s, k, start, end)
                  for field in FLOW_FIELDS}
        shares, latest, latest_reason = _shares_value(cf, shares_index, factors, eps_filings,
                                                      s, k, start, end)
        values[SHARES_FIELD] = shares
        out.append(Quarter(fiscal_year_start=s, fiscal_quarter=k, period_start=start,
                           period_end=end, values=values, diluted_shares_latest_basis=latest,
                           diluted_shares_latest_basis_reason=latest_reason))
    return out


# ------------------------------------------------------------------ signaux (REGISTER 0.1.22, S30.4 et S30.5)
NON_OPERATING_GAP = "non_operating_gap"
TTM_DIFFERS = "ttm_differs_from_fiscal_year"
TTM_DIFFERS_RATIO = 0.25          # S32.1 (0.1.24) : ecart >= 25 % du plus grand des deux |fcf| (S30.5 : 25 % de |ocf|)
NON_OPERATING_RATIO = 1.25        # S32.2 (0.1.24) : resultat net > 1,25 x resultat operationnel (S30.4 : aucun seuil)


def non_operating_ratio(net_income: float | None, operating_income: float | None) -> float | None:
    """S32.2 : resultat net / resultat operationnel ; ``None`` si un terme est inconnu ou si l'operationnel est <= 0."""
    if net_income is None or operating_income is None or operating_income <= 0:
        return None
    return net_income / operating_income


def non_operating_gap(net_income: float | None, operating_income: float | None) -> bool | None:
    """S32.2 : resultat operationnel > 0 et resultat net > ``NON_OPERATING_RATIO`` x l'operationnel. Une perte ne declenche
    rien ; ``None`` si un terme est inconnu. Signal "regarder" : un gain d'impot exceptionnel ou une activite cedee le declenche aussi."""
    if net_income is None or operating_income is None:
        return None
    return operating_income > 0 and net_income > NON_OPERATING_RATIO * operating_income


def ttm_differs(fcf_ttm: float | None, fcf_year: float | None) -> bool | None:
    """S32.1 : flux libre des 12 derniers mois contre ``ocf - capex`` du dernier exercice : signes opposes, ou ecart
    >= ``TTM_DIFFERS_RATIO`` x le plus grand des deux |fcf|. ``None`` si un terme manque ; deux flux nuls : faux."""
    if fcf_ttm is None or fcf_year is None:
        return None
    if fcf_ttm * fcf_year < 0:
        return True
    biggest = max(abs(fcf_ttm), abs(fcf_year))
    return biggest > 0 and abs(fcf_ttm - fcf_year) >= TTM_DIFFERS_RATIO * biggest


def quarter_gap(values: Mapping[str, QValue]) -> bool | None:
    """``non_operating_gap`` d'un trimestre ou du TTM, depuis ses valeurs ``net_income`` et ``operating_income``."""
    ni, oi = values.get("net_income"), values.get("operating_income")
    return non_operating_gap(ni.value if ni is not None else None, oi.value if oi is not None else None)


def quarter_ratio(values: Mapping[str, QValue]) -> float | None:
    """``non_operating_ratio`` d'un trimestre ou du TTM (S32.2)."""
    ni, oi = values.get("net_income"), values.get("operating_income")
    return non_operating_ratio(ni.value if ni is not None else None, oi.value if oi is not None else None)


def gap_warnings(quarters_gap: Sequence[bool | None], ttm_gap: bool | None) -> tuple[str, ...]:
    """S30.4 : avertissement ``non_operating_gap`` quand un trimestre ou le TTM le declenche."""
    return (NON_OPERATING_GAP,) if any(g is True for g in (*quarters_gap, ttm_gap)) else ()


@dataclass(frozen=True)
class Ttm:
    period_start: date
    period_end: date
    values: dict[str, QValue]         # flux : sum_of_4_quarters ; actions : latest_quarter | fiscal_year_weighted_average


@dataclass(frozen=True)
class QuarterlyBlock:
    quarters: tuple[Quarter, ...]
    ttm: Ttm | None
    reason: str | None
    warnings: tuple[str, ...]          # share_count_jump, non_operating_gap, ou ()


def _fcf_value(q: Quarter, *, capex_confirmed: bool, capex_tag: str | None = None) -> QValue:
    """FCF d'un trimestre = ocf - capex du MEME trimestre, SBC non deduite (S24, points 2 et 4)."""
    if not capex_confirmed:
        return _null(CAPEX_UNCONFIRMED)
    ocf, capex = q.values["ocf"], q.values["capex"]
    if capex_tag is not None and capex.value is not None and capex.tag != capex_tag:
        return _null(CAPEX_UNCONFIRMED)                      # S27.1 : autre balise que celle du capex annuel confirme
    if ocf.value is None or capex.value is None:
        return _null(MISSING_INPUT)
    return QValue(float(ocf.value - capex.value), None, FCF_METHOD,
                  tuple(dict.fromkeys((*ocf.sources, *capex.sources))))


def _ttm_flow(qs: Sequence[Quarter], field: str, tag_field: str | None = None) -> QValue:
    """``tag_field`` (S27.2) : champ dont les quatre trimestres doivent porter la meme balise, sinon ``mixed_tags``."""
    vals = [x.values[field] for x in qs]
    if len(qs) < 4 or any(v.value is None for v in vals):
        return _null(INCOMPLETE)
    if tag_field is not None and len({x.values[tag_field].tag for x in qs}) > 1:
        return _null(MIXED_TAGS)
    sources = tuple(dict.fromkeys(a for v in vals for a in v.sources))
    return QValue(float(sum(v.value for v in vals)), None, SUM_OF_4, sources)


def _ttm_shares(latest: Quarter, annual_shares_latest_basis: Mapping[date, float | None]) -> QValue:
    if latest.fiscal_quarter == 4:
        # les 12 mois sont exactement l'exercice : sa moyenne diluee (les lignes annuelles
        # portent la provenance)
        v = annual_shares_latest_basis.get(latest.period_end)
        if v is None:
            return _null(NOT_REPORTED)
        return QValue(float(v), None, FY_WEIGHTED_AVERAGE, ())
    if latest.diluted_shares_latest_basis is None:
        return _null(latest.diluted_shares_latest_basis_reason
                     or latest.values[SHARES_FIELD].reason or NOT_REPORTED)
    return QValue(latest.diluted_shares_latest_basis, None, LATEST_QUARTER,
                  latest.values[SHARES_FIELD].sources)


def _share_jump(qs: Sequence[Quarter]) -> bool:
    for a, b in pairwise(qs):
        x, y = a.diluted_shares_latest_basis, b.diluted_shares_latest_basis
        if x is None or y is None or min(x, y) <= 0:
            continue
        if max(x, y) / min(x, y) >= SHARE_JUMP_RATIO:
            return True
    return False


def block_warnings(qs: Sequence[Quarter], ttm_values: Mapping[str, QValue]) -> tuple[str, ...]:
    """Avertissements du bloc : ``share_count_jump`` puis ``non_operating_gap`` (un trimestre ou le TTM)."""
    return ((SHARE_JUMP,) if _share_jump(qs) else ()) + gap_warnings([quarter_gap(x.values) for x in qs],
                                                                     quarter_gap(ttm_values))


def quarterly_block(cf: px.CompanyFacts, *, fiscal_years: Sequence[tuple[date, date]], t: date,
                    last_annual_form: str, annual_shares_latest_basis: Mapping[date, float | None],
                    revenue_tag: str | None = None, capex_confirmed: bool = True,
                    capex_tag: str | None = None, sbc_confirmed: bool = True) -> QuarterlyBlock:
    """Bloc trimestriel : 4 trimestres au plus et TTM. Emetteur etranger (20-F) puis absence
    de trimestre sont traites avant tout calcul. ``capex_confirmed`` faux (capex du dernier
    exercice non confirme par son libelle, S24 point 4) rend le ``fcf`` inconnu ; ``sbc_confirmed`` faux (S44.5.1) rend
    la SBC de chaque trimestre et du TTM inconnue (``sbc_not_confirmed``)."""
    if last_annual_form in px.FOREIGN_FORMS:
        return QuarterlyBlock((), None, FOREIGN, ())
    qs = quarters(cf, fiscal_years=fiscal_years, t=t, revenue_tag=revenue_tag)
    if not qs:
        return QuarterlyBlock((), None, NO_QUARTERLY, ())
    qs = [replace(x, values={**x.values, FCF_FIELD: _fcf_value(x, capex_confirmed=capex_confirmed, capex_tag=capex_tag)})
          for x in qs]
    if not sbc_confirmed:
        qs = [replace(x, values={**x.values, "sbc": _null(SBC_UNCONFIRMED)}) for x in qs]
    values = {field: _ttm_flow(qs, field, {"sbc": "sbc", FCF_FIELD: "capex"}.get(field)) for field in (*FLOW_FIELDS, FCF_FIELD)}
    if not capex_confirmed or any(x.values[FCF_FIELD].reason == CAPEX_UNCONFIRMED for x in qs):
        values[FCF_FIELD] = _null(CAPEX_UNCONFIRMED)
    if not sbc_confirmed:
        values["sbc"] = _null(SBC_UNCONFIRMED)
    values[SHARES_FIELD] = _ttm_shares(qs[-1], annual_shares_latest_basis)
    ttm = Ttm(period_start=qs[0].period_start, period_end=qs[-1].period_end, values=values)
    return QuarterlyBlock(tuple(qs), ttm, None, block_warnings(qs, values))
