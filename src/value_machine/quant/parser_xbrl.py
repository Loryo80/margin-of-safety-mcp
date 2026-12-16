"""Lecture des companyfacts SEC (XBRL) en series annuelles Point-in-Time.

Fonctions pures, sans reseau : l'entree est le JSON de
``data.sec.gov/api/xbrl/companyfacts/CIK##########.json`` deja telecharge.

Regles (docs/notes/sec-data-traps.md, PROJECT_PLAN Phase 1) :

- **Fenetre annuelle.** Un concept de flux melange trimestres, cumuls 6/9 mois et
  exercices complets dans la meme liste. Seule une periode de 350 a 380 jours est
  annuelle (couvre les exercices de 52/53 semaines). Un concept de stock (bilan) est
  un instant : pas de ``start``.
- **Formulaires.** 10-K, 10-K/A, 20-F et 20-F/A (emetteurs etrangers en us-gaap).
  10-Q, 40-F, 10-KT exclus. Deposant IFRS (``ifrs-full``) : refuse par
  ``financials_10y`` (XbrlError explicite).
- **Point-in-Time (piege 8).** Une meme periode apparait une fois par depot qui la
  rapporte. ``first_filed`` (defaut) garde la premiere valeur deposee : c'est ce que le
  marche connaissait. ``latest_filed`` garde la derniere (retraitements, splits).
  ``as_of`` masque tout depot posterieur a la date (inclusive).
- **Conflit.** Deux valeurs differentes pour la meme periode dans le MEME depot
  signalent un fait par classe/segment dont SEC a retire la dimension : erreur, jamais
  un choix arbitraire.
- **Absent n'est pas zero.** Un concept non tague donne une serie vide.
- **Chaine de repli (piege 7).** Les tags changent (``Revenues`` ->
  ``RevenueFromContractWithCustomer...`` -> retour). La resolution se fait periode par
  periode, dans l'ordre de priorite, et chaque valeur garde le tag qui l'a fournie.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

Kind = Literal["flow", "instant"]
Policy = Literal["first_filed", "latest_filed"]

# 20-F : emetteurs etrangers qui deposent en us-gaap (STMicroelectronics). Les deposants
# IFRS (taxonomie ifrs-full, ex. TSMC) restent hors perimetre : XbrlError explicite.
ANNUAL_FORMS = frozenset({"10-K", "10-K/A", "20-F", "20-F/A"})
FOREIGN_FORMS = frozenset({"20-F", "20-F/A"})
ANNUAL_MIN_DAYS = 350
ANNUAL_MAX_DAYS = 380

# Ordre = priorite. Etendu au fil des entreprises du panel, jamais apres avoir vu un resultat
# sans le noter dans docs/METHODOLOGY.md.
CHAINS: dict[str, list[str]] = {
    "revenue": [
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
        # CrowdStrike, Keysight FY2018 : CA "taxes collectees incluses" (taxes non
        # significatives pour un editeur / fabricant ; dernier recours de la chaine).
        "RevenueFromContractWithCustomerIncludingAssessedTax",
    ],
    "pretax_income": [
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
    ],
}


# Codes de perimetre portes par ``XbrlError.code`` (le serveur MCP les rend tels quels).
OUT_OF_SCOPE = "OUT_OF_SCOPE"                    # emetteur IFRS (ifrs-full)
NO_ANNUAL_FINANCIALS = "NO_ANNUAL_FINANCIALS"    # aucun CA annuel, ou aucun fichier companyfacts
UNSUPPORTED_FILER = "UNSUPPORTED_FILER"          # comptes presents mais devise ou formulaire non lu (S47.3)


class XbrlError(Exception):
    """Donnee XBRL inexploitable ou ambigue. Le CLI la traduit en exit 3.

    ``code`` : code de perimetre (``OUT_OF_SCOPE``, ``NO_ANNUAL_FINANCIALS``) ou None."""

    def __init__(self, message: str = "", *, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


def is_conflict(exc: XbrlError) -> bool:
    """Deux valeurs pour la meme periode dans le meme depot (message "conflict: ...")."""
    return str(exc).startswith("conflict")


@dataclass(frozen=True)
class Fact:
    tag: str
    unit: str
    value: float
    start: date | None
    end: date
    filed: date
    form: str
    accession: str
    fiscal_year: int | None
    fiscal_period: str | None

    @property
    def days(self) -> int | None:
        return None if self.start is None else (self.end - self.start).days


@dataclass(frozen=True)
class CompanyFacts:
    cik: int | None
    name: str | None
    # (taxonomy, tag) -> unit -> faits
    facts: Mapping[tuple[str, str], Mapping[str, tuple[Fact, ...]]]


def _d(s: Any) -> date | None:
    return date.fromisoformat(s) if isinstance(s, str) and s else None


def load_company_facts(payload: Mapping[str, Any]) -> CompanyFacts:
    """Convertit le JSON companyfacts. Les entrees mal formees sont ignorees une a une ;
    une structure globale absente est une erreur."""
    raw = payload.get("facts") if isinstance(payload, Mapping) else None
    if not isinstance(raw, Mapping):
        raise XbrlError("companyfacts payload has no `facts` object.")
    out: dict[tuple[str, str], dict[str, tuple[Fact, ...]]] = {}
    for taxonomy, concepts in raw.items():
        if not isinstance(concepts, Mapping):
            continue
        for tag, body in concepts.items():
            units = body.get("units") if isinstance(body, Mapping) else None
            if not isinstance(units, Mapping):
                continue
            per_unit: dict[str, tuple[Fact, ...]] = {}
            for unit, entries in units.items():
                facts = []
                for e in entries if isinstance(entries, list) else []:
                    if not isinstance(e, Mapping) or not isinstance(e.get("val"), (int, float)):
                        continue
                    end, filed = _d(e.get("end")), _d(e.get("filed"))
                    if end is None or filed is None:
                        continue
                    facts.append(Fact(
                        tag=tag, unit=unit, value=e["val"], start=_d(e.get("start")),
                        end=end, filed=filed, form=str(e.get("form") or ""),
                        accession=str(e.get("accn") or ""),
                        fiscal_year=e.get("fy"), fiscal_period=e.get("fp"),
                    ))
                per_unit[unit] = tuple(facts)
            out[(taxonomy, tag)] = per_unit
    return CompanyFacts(cik=payload.get("cik"), name=payload.get("entityName"), facts=out)


def _is_annual(f: Fact, kind: Kind) -> bool:
    if f.form not in ANNUAL_FORMS:
        return False
    if kind == "instant":
        return f.start is None
    return f.days is not None and ANNUAL_MIN_DAYS <= f.days <= ANNUAL_MAX_DAYS


def annual_series(
    cf: CompanyFacts,
    tag: str,
    *,
    unit: str,
    kind: Kind = "flow",
    policy: Policy = "first_filed",
    as_of: date | None = None,
    taxonomy: str = "us-gaap",
) -> dict[date, Fact]:
    """Une valeur par fin d'exercice, selon la politique Point-in-Time choisie."""
    if policy not in ("first_filed", "latest_filed"):
        raise XbrlError(f"unknown policy {policy!r}")
    facts = cf.facts.get((taxonomy, tag), {}).get(unit, ())
    candidates = [
        f for f in facts
        if _is_annual(f, kind) and (as_of is None or f.filed <= as_of)
    ]

    # Conflit : meme fin d'exercice, meme depot, valeurs differentes. Le debut de periode
    # n'entre pas dans la cle : deux periodes "annuelles" differentes pour la meme fin dans
    # un meme depot sont deja une ambiguite, et l'ordre de la liste ne doit jamais trancher.
    seen: dict[tuple[date, str], float] = {}
    for f in candidates:
        key = (f.end, f.accession)
        if key in seen and seen[key] != f.value:
            raise XbrlError(
                f"conflict: {tag} has two values ({seen[key]} vs {f.value}) for period "
                f"ending {f.end} in filing {f.accession} - likely a dimensional fact "
                "(share class / segment) flattened by SEC."
            )
        seen[key] = f.value

    chosen: dict[date, Fact] = {}
    for f in sorted(candidates, key=lambda f: (f.filed, f.accession)):
        if policy == "first_filed":
            chosen.setdefault(f.end, f)
        else:
            chosen[f.end] = f
    return dict(sorted(chosen.items()))


def resolve_chain(
    cf: CompanyFacts,
    tags: Sequence[str],
    *,
    unit: str,
    kind: Kind = "flow",
    policy: Policy = "first_filed",
    as_of: date | None = None,
    taxonomy: str = "us-gaap",
) -> dict[date, Fact]:
    """Fusionne plusieurs tags periode par periode. La politique Point-in-Time prime :
    ``first_filed`` prend le depot le plus ancien tous tags confondus (``latest_filed``
    le plus recent) ; a depot egal, l'ordre de la liste decide. ``Fact.tag`` garde la
    provenance."""
    if not tags:
        raise XbrlError("empty tag chain")
    best: dict[date, tuple[tuple, Fact]] = {}
    for rank, tag in enumerate(tags):
        for end, f in annual_series(
            cf, tag, unit=unit, kind=kind, policy=policy, as_of=as_of, taxonomy=taxonomy
        ).items():
            when = f.filed.toordinal()
            key = (when if policy == "first_filed" else -when, rank)
            if end not in best or key < best[end][0]:
                best[end] = (key, f)
    return {end: f for end, (_, f) in sorted(best.items())}


def fact_in_filing(
    cf: CompanyFacts,
    tag: str,
    *,
    unit: str,
    end: date,
    accession: str,
    kind: Kind = "flow",
    taxonomy: str = "us-gaap",
) -> Fact | None:
    """La valeur annuelle de ``tag`` pour ``end`` telle que rapportee dans UN depot donne.

    Sert a combiner deux concepts sur la meme base (ex. resultat net / BPA du meme 10-K,
    donc avant ou apres un split, jamais un melange). Conflit -> XbrlError, comme ailleurs.
    """
    found = [
        f for f in cf.facts.get((taxonomy, tag), {}).get(unit, ())
        if f.accession == accession and f.end == end and _is_annual(f, kind)
    ]
    values = {f.value for f in found}
    if len(values) > 1:
        raise XbrlError(
            f"conflict: {tag} has values {sorted(values)} for period ending {end} in "
            f"filing {accession}."
        )
    return found[0] if found else None


def original_annual_filings(
    cf: CompanyFacts, ends: Sequence[date], *, as_of: date | None = None, taxonomy: str = "us-gaap",
) -> dict[date, Fact]:
    """Pour chaque fin d'exercice, un fait du depot annuel D'ORIGINE : le plus ancien depot
    qui rapporte un flux annuel se terminant a cette date, TOUS tags confondus.

    Le tag d'ancrage (chiffre d'affaires) peut n'apparaitre que dans un 10-K posterieur
    (Amphenol FY2016 : tag ASC 606 seulement en comparatif du 10-K de 2019). Dette et
    actions doivent pourtant etre lues dans le 10-K d'origine (Point-in-Time)."""
    wanted = set(ends)
    best: dict[date, Fact] = {}
    for (tax, _tag), units in cf.facts.items():
        if tax != taxonomy:
            continue
        for facts in units.values():
            for f in facts:
                if f.end not in wanted or not _is_annual(f, "flow") or (as_of is not None and f.filed > as_of):
                    continue
                cur = best.get(f.end)
                if cur is None or (f.filed, f.accession) < (cur.filed, cur.accession):
                    best[f.end] = f
    return best


COVER_SHARES_TAG = "EntityCommonStockSharesOutstanding"
COVER_SHARES_FORMS = frozenset({"10-K", "10-K/A", "10-Q", "10-Q/A"})


def latest_cover_shares(cf: CompanyFacts, *, as_of: date) -> Fact | None:
    """``dei:EntityCommonStockSharesOutstanding`` (page de garde d'un 10-K ou 10-Q) de date de
    couverture la plus recente parmi les depots au plus tard a ``as_of`` (a egalite : le depot
    le plus recent) : actions en circulation a une date proche du depot,
    dans la base de split de ce depot. Aucun depot posterieur a ``as_of`` n'est lu.

    Deux valeurs dans le dernier depot (classes d'actions dont SEC a retire la dimension) :
    ``XbrlError`` "conflict", jamais un choix ni une somme."""
    facts = [f for f in cf.facts.get(("dei", COVER_SHARES_TAG), {}).get("shares", ())
             if f.form in COVER_SHARES_FORMS and f.filed <= as_of]
    if not facts:
        return None
    # date de couverture d'abord : un 10-K/A tardif qui repete une date ancienne ne doit pas
    # deplacer le nombre plus recent d'un 10-Q
    latest = max(facts, key=lambda f: (f.end, f.filed, f.accession))
    values = {f.value for f in facts if f.accession == latest.accession and f.end == latest.end}
    if len(values) > 1:
        raise XbrlError(
            f"conflict: {COVER_SHARES_TAG} has values {sorted(values)} at {latest.end} in "
            f"filing {latest.accession} - likely one value per share class."
        )
    return latest


def annual_filings(
    cf: CompanyFacts,
    tag: str,
    *,
    unit: str,
    kind: Kind = "flow",
    as_of: date | None = None,
    taxonomy: str = "us-gaap",
) -> dict[str, tuple[date, dict[date, float]]]:
    """Par depot annuel : (date de depot, {fin d'exercice: valeur}) pour ``tag``.

    Chaque 10-K rapporte aussi les exercices precedents (comparatifs) ; c'est ce qui
    permet de detecter un split entre deux depots consecutifs.
    """
    out: dict[str, tuple[date, dict[date, float]]] = {}
    for f in cf.facts.get((taxonomy, tag), {}).get(unit, ()):
        if not _is_annual(f, kind) or (as_of is not None and f.filed > as_of):
            continue
        _filed, values = out.setdefault(f.accession, (f.filed, {}))
        values[f.end] = f.value
    return dict(sorted(out.items(), key=lambda kv: (kv[1][0], kv[0])))
