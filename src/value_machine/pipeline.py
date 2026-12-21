"""Chaine Phase 1 pour un emetteur : XBRL SEC -> historique 10 ans -> drapeaux rouges.

Reseau uniquement via le provider SEC (identite, rythme, cache). Calculs purs ensuite.
Point-in-Time : avec ``as_of``, aucun depot posterieur n'est lu (XBRL ni 8-K).
"""
from __future__ import annotations

import asyncio
import copy
import dataclasses
import json
import logging
import math
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import pairwise
from typing import Any

from value_machine.providers.sec_edgar import (
    balance_presentation,
    balance_sheet_labels,
    calculation,
    cash_flow_labels,
    history,
    instance,
    provider,
    raw_files,
    request_queue,
    service,
)
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode
from value_machine.quant import balance_structure as bs
from value_machine.quant import buffett_metrics as bm
from value_machine.quant import capex_rules as cr
from value_machine.quant import capex_structure as cs
from value_machine.quant import cash_flow_structure as cfs
from value_machine.quant import debt_rules as dr
from value_machine.quant import financial_family as ffam
from value_machine.quant import financials_10y as f10
from value_machine.quant import listing_basis as lb
from value_machine.quant import normalizer as nz
from value_machine.quant import parser_xbrl as px
from value_machine.quant import printed_cash as pc
from value_machine.quant import quarterly as qt
from value_machine.quant import red_flags as rf
from value_machine.quant import revenue as rv
from value_machine.quant import revenue_statement as rs
from value_machine.quant import share_check
from value_machine.quant.debt_filing import DebtFiling, Unread, null

# Journal (stderr) : le serveur MCP masque toute valeur d'identifiant dans ses handlers.
log = logging.getLogger("value_machine.pipeline")


@dataclass(frozen=True)
class QuarterlyFiling:
    form: str
    filed: date
    period_end: date | None
    accession: str


NO_10Q_FOREIGN = "foreign_annual_filer"
NO_10Q_NONE = "none_filed_after_last_annual"


@dataclass(frozen=True)
class CompanyReport:
    ticker: str
    name: str
    cik_padded: str
    rows: list[f10.FinancialYear]
    buffett: bm.BuffettReport
    flags: rf.RedFlagReport
    filings_pages_read: tuple[str, ...]
    # Exercices anterieurs a ``rows`` (opening compris), du plus ancien au plus recent : memes corrections que ``rows``
    # (S44.5.3) ; ils ne servent qu'aux calculs (mediane CapEx, t-1 et t-2 des scores, capex_surge), jamais affiches.
    history: tuple[f10.FinancialYear, ...] = ()
    # Non None si l'historique de mediane a ete reduit a l'exercice d'ouverture (``HISTORY_NOTE``).
    history_note: str | None = None
    # Signal seulement (aucun chiffre du 10-Q n'est lu) : dernier 10-Q depose apres le depot annuel.
    latest_10q: QuarterlyFiling | None = None
    latest_10q_reason: str | None = None
    # Bloc SEPARE des exercices audites (REGISTER 0.1.6) : None si son calcul a echoue (point 9).
    # Rien n'en est lu par rows, buffett, flags ni la valorisation.
    quarterly: qt.QuarterlyBlock | None = None
    # Famille d'une financiere (REGISTER 0.1.23, S31.1) : None hors financieres ou si la detection a echoue.
    family: str | None = None


# Exercices lus en plus de la fenetre pour que chaque annee affichee ait MAINT_CAPEX_WINDOW_YEARS
# exercices de mediane (REGISTER : "mediane 10 ans") et capex_surge ses 10 annees anterieures.
MEDIAN_HISTORY_EXTRA = bm.MAINT_CAPEX_WINDOW_YEARS - 1
# Un conflit de balises dans un exercice de mediane seulement ne fait pas echouer le rapport :
# repli sur la profondeur 0.1.1 (years + 1, ouverture seule) et cette note pour l'appelant.
HISTORY_NOTE = ("fewer than 10 earlier fiscal years were used for the CapEx median and "
                "capex_surge: an early filing has conflicting XBRL values")


async def company_facts(cik_padded: str) -> px.CompanyFacts:
    try:
        payload = await provider.get_provider().fetch(
            f"api/xbrl/companyfacts/CIK{cik_padded}.json", host="data", fresh_ttl=provider.TTL_XBRL,
        )
    except EdgarError as exc:
        if exc.code is not ErrorCode.NO_RESULTS:
            raise
        # 404 : fonds, ETF ou emetteur sans etats XBRL ; code de perimetre, pas une panne SEC
        raise px.XbrlError(
            f"no XBRL company facts at SEC for CIK {cik_padded} (a fund, an ETF, or an issuer "
            "that files no XBRL financial statements).", code=px.NO_ANNUAL_FINANCIALS) from exc
    return px.load_company_facts(json.loads(payload))


async def complete_last_year_from_instance(cik: int, row: f10.FinancialYear) -> None:
    """Dette LT (Graham) du dernier exercice : si companyfacts ne permet pas de separer la
    location-financement non courante, la lire dans l'instance XBRL du MEME 10-K (faits
    dimensionnels). Seul le dernier exercice est concerne (red_flags) : 1 lecture au plus,
    mise en cache disque."""
    debt = row.debt
    if debt is None or debt.noncurrent is not None or debt.noncurrent_excl_leases is None:
        return
    try:
        facts = await instance.fetch_instance(cik, debt.accession)
    except EdgarError as exc:
        # regles 0.1.13 allumees : instance illisible -> part non courante inconnue, l'emetteur reste
        # (comme amendment5_from_instance) ; regles coupees ou erreur reseau : comme en 0.1.12
        if row.revenue_method is None or exc.code != ErrorCode.PARSE_FAILED:
            raise
        return
    if facts is None:
        return
    row.debt = nz.complete_noncurrent_debt(debt, facts, row.fiscal_year_end)
    row.values["debt_noncurrent"] = row.debt.noncurrent


LATER_FILING = "_later_filing"
_LEASE_ROUTES = ("excl_finance_leases", "noncurrent_components", "none_reported_instance")


# Panne SEC pendant les regles de dette : ni valeur ni raison des regles, cette raison-ci (jamais gardee en cache)
SEC_UNAVAILABLE_DEBT = "sec_unavailable_debt_rules_not_applied"


class DebtFiles:
    """Fichiers d'UN depot, lus au plus une fois chacun et seulement a la demande. Fichier absent ou illisible : None.
    Panne SEC (``S43_OUTAGES``) : ``unavailable``, et plus aucune lecture pour ce depot."""

    def __init__(self, cik: int, accession: str) -> None:
        self.cik, self.accession = cik, accession
        self._read: dict[str, Any] = {}
        self.unavailable = False
        self.unreadable: set[str] = set()             # fichiers demandes, absents ou illisibles (S44.5.2)

    async def get(self, kind: str) -> Any:
        if kind not in self._read and not self.unavailable:
            fetch = {"roles": calculation.fetch_calculation, "presentation": balance_presentation.fetch_presentation,
                     "facts": instance.fetch_instance, "locations": instance.fetch_lease_locations,
                     "labels": balance_sheet_labels.fetch_labels, "notes": instance.fetch_lease_notes}[kind]
            try:
                if (outage := provider.recorded_outage()) is not None:
                    raise outage                      # panne deja vue dans la reponse : lecture non demandee
                self._read[kind] = await fetch(self.cik, self.accession)
            except EdgarError as exc:
                self.unavailable = exc.code in S43_OUTAGES
                self._read[kind] = None
            if self._read[kind] is None:
                self.unreadable.add(kind)
        return self._read.get(kind)


async def apply_debt_rules(cf: px.CompanyFacts, debt: nz.DebtResult, end: date, files: DebtFiles, *,
                           annual: bool = True) -> nz.DebtResult:
    """REGISTER S44.1, S44 bis et S44 ter : ``quant/debt_rules`` sur la dette d'un depot, 10-K ou 10-Q (``cf`` : vue
    du depot ; ``annual`` faux pour un 10-Q : S44 ter ne vaut que pour un 10-K). Un fichier n'est lu que lorsqu'une regle en a besoin."""
    filing = DebtFiling(cf, end, annual=annual)
    while True:
        try:
            return dr.apply(debt, filing)
        except Unread as need:
            got = await files.get(need.kind)
            if files.unavailable:                     # panne SEC : pas un fichier illisible au sens de S44.1
                return null(debt, SEC_UNAVAILABLE_DEBT)
            filing = dataclasses.replace(filing, **{need.kind: got})


async def prove_debt_in_filing(cf: px.CompanyFacts, cik: int, row: f10.FinancialYear) -> None:
    """Dette du depot de l'exercice : preuves S29.11 et S42.3, puis regles S44.1, S44 bis et S44 ter, dans cet ordre."""
    debt = row.debt
    if debt is None or debt.value is None or not debt.accession or debt.filed is None:
        return
    files = DebtFiles(cik, debt.accession)
    new = await _proven_debt(cf, debt, row.fiscal_year_end, files)
    new = await apply_debt_rules(cf, new, row.fiscal_year_end, files)
    if new is debt:
        return
    row.debt = new
    row.values["debt"], row.values["debt_noncurrent"] = new.value, new.noncurrent
    # S44 : dette inconnue ou reprise du bilan, le zero prouve par l'instance ne tient plus
    if not new.method.startswith("none_reported_instance"):
        row.zero_from_instance = tuple(z for z in row.zero_from_instance if z != "borrowings")


DEBT_10Q_NOT_CONFIRMED = "debt_10q_not_confirmed"


async def debt_of_10q(view: px.CompanyFacts, cik: int, reason_10k: str | None, accession: str, end: date,
                      filed: date | None, files: DebtFiles | None = None) -> nz.DebtResult:
    """REGISTER S44.5.2 : dette du dernier 10-Q par la chaine du 10-K (``view`` : faits du seul 10-Q, lus comme annuels) :
    premiere lecture, preuves S29.11 et S42.3, puis regles S44.1 et S44 bis (S44 ter : 10-K seulement). Dette du 10-K
    null (``reason_10k`` : sa raison, None si elle est connue) : null, meme raison. Un fichier du 10-Q demande et absent
    ou illisible : null ``debt_10q_not_confirmed`` (une regle qui rend null garde sa raison) ; panne SEC :
    ``sec_unavailable_debt_rules_not_applied``. ``files`` : seam de test."""
    if reason_10k is not None:
        return nz.DebtResult(None, reason_10k, accession, filed)
    first = nz.debt_in_filing(view, end, accession, filed)
    if first.value is None:
        return first
    files = files or DebtFiles(cik, accession)
    new = await _proven_debt(view, first, end, files)
    new = await apply_debt_rules(view, new, end, files, annual=False)     # panne SEC : null, raison de la panne
    if new.value is not None and files.unreadable:
        return null(first, DEBT_10Q_NOT_CONFIRMED)
    return new


async def _proven_debt(cf: px.CompanyFacts, debt: nz.DebtResult, end: date, files: DebtFiles) -> nz.DebtResult:
    """REGISTER 0.1.21, S29.11 : relire la dette du MEME depot avec deux preuves lues dans ce depot.
    (b) DebtCurrent non prouvee par un total : structure de calcul. Location-financement ajoutee
    (voies 1 et 3) : son emplacement dans le bilan. Toute erreur de lecture laisse la valeur (S29.11.3).
    S42.3 (meme structure, lue une fois) : voie 2 avant la voie 1 (B), lignes de dette courante (A), garde de la
    voie 3 sur les lignes de dette du bilan (C, instance du meme depot)."""
    route = debt.method.removesuffix(LATER_FILING)
    need_proof = debt.note == nz.CURRENT_DEBT_UNPROVEN
    need_leases = route in _LEASE_ROUTES and bool(dict(debt.components).get(nz.FINANCE_LEASE_TOTAL))
    need_lines = nz.debt_lines_to_check(cf, end, debt)
    if not (need_proof or need_leases or need_lines):
        return debt
    roles = await files.get("roles") if need_proof or need_lines else None
    # une preuve (b) ne sert que si DebtCurrent remplacerait les parts : la lire des que la structure est lue
    proven = nz.current_debt_in_structure(roles)
    locations = await files.get("locations") if need_leases else None
    incl_first = need_lines and route == "excl_finance_leases" and nz.incl_route_proven(roles)
    new = debt
    if proven or locations or incl_first:
        try:
            reread = nz.debt_in_filing(cf, end, debt.accession, debt.filed,
                                       no_borrowings=route == "none_reported_instance", current_debt_proven=proven,
                                       lease_locations=locations, incl_first=incl_first)
        except px.XbrlError:
            reread = None
        if reread is not None and reread.value is not None:
            new = reread
            if debt.method.endswith(LATER_FILING):
                new = dataclasses.replace(new, method=new.method + LATER_FILING)
    if need_lines:
        presentation = None
        # S42.3 bis.2 : au bilan ou en note ? Structure non servie ou sans role de bilan unique (S42.3ter.3) : aucun
        # element non prouve, la presentation n'est jamais demandee (echec rapide), aucune note.
        if nz.unproven_current_debt_lines(new, cf, end, roles):
            presentation = await files.get("presentation")
        new = nz.add_current_debt_lines(new, cf, end, roles, presentation)
        if new.method.removesuffix(LATER_FILING) == "noncurrent_components" and nz.balance_sheet_debt_lines(roles):
            new = nz.unmapped_debt_lines(new, roles, await files.get("facts"), end)
    return new


async def cash_from_total(cf: px.CompanyFacts, cik: int, row: f10.FinancialYear) -> None:
    """Tresorerie inconnue (REGISTER 0.1.13, B5) : total avec tresorerie bloquee - part courante - part
    non courante, lus dans le depot d'origine. Une part non taguee vaut 0 seulement si l'instance du
    meme depot ne porte aucun autre solde bloque ; instance absente ou illisible -> inconnue.
    Un conflit de balises sur ces lectures laisse la tresorerie inconnue (l'emetteur reste)."""
    if row["cash"] is not None or "cash" in row.conflicts or row.original is None:
        return
    accession, end = row.original.accession, row.fiscal_year_end
    try:
        total, *parts = (px.fact_in_filing(cf, tag, unit="USD", end=end, accession=accession, kind="instant")
                         for tag in (nz.CASH_TOTAL_WITH_RESTRICTED, *nz.RESTRICTED_CASH_PARTS))
    except px.XbrlError as exc:
        if not px.is_conflict(exc):
            raise
        row.note_conflicts(["cash"])
        return
    if total is None:
        return
    read = [p.tag for p in parts if p is not None]
    if len(read) < len(parts):                       # une part non taguee : preuve dans l'instance
        try:
            facts = await instance.fetch_instance(cik, accession)
        except EdgarError as exc:
            if exc.code != ErrorCode.PARSE_FAILED:
                raise                                # reseau / HTTP : erreur d'outil, on propage
            return                                   # index ou XML illisible : tresorerie inconnue
        if facts is None or not nz.no_other_restricted_cash(facts, end, read):
            return
    row.values["cash"] = total.value - sum(p.value for p in parts if p is not None)
    row.sources["cash"], row.cash_method = total, "total_minus_restricted"
    if row["excess_cash"] is None and row["short_term_securities"] is not None:
        row.values["excess_cash"] = nz.excess_cash(row["cash"], row["short_term_securities"])
        row.excess_cash_reason = None


async def refuse_note_cash(cik: int, row: f10.FinancialYear, reads: S43Reads | None = None) -> None:
    """0.1.38 S53.5 P1, just before ``cash_from_total``: a cash figure tagged ``Cash`` that the balance sheet of its filing does
    not print (a note amount: ``printed_cash.is_note_amount``) is refused. The restricted total route (B5) is then tried by
    ``cash_from_total``; if it fails, cash stays unknown. ``excess_cash`` built from the refused cash is dropped (reason
    ``not_reported``) unless it came from the printed cash-and-short-term subtotal. The files are read like S43.3
    (``_s43_read``): a file not read (missing, unreadable, SEC outage or error) leaves the row unchanged, and after a first
    outage of the response no further file is read."""
    source = row.sources.get("cash")
    if row.cash_method != "tagged" or row["cash"] is None or source is None:
        return
    if source.tag != pc.NOTE_TAG:                    # only ``Cash``: no file is read for another cash tag
        return
    read, presentation = await _s43_read(reads, balance_presentation.fetch_presentation, cik, source.accession)
    if not read or presentation is None:
        return
    _, facts = await _s43_read(reads, instance.fetch_instance, cik, source.accession)   # None when not read
    if not pc.is_note_amount(presentation, facts, row.fiscal_year_end, source.tag, row["cash"]):
        return
    row.values["cash"] = None
    row.sources = {k: v for k, v in row.sources.items() if k != "cash"}
    row.cash_method = None
    if row.securities_method != "cash_and_short_term":
        row.values["excess_cash"] = None
        row.excess_cash_reason = "not_reported"


async def refuse_securities_inside_cash(cik: int, row: f10.FinancialYear, reads: S43Reads | None = None) -> None:
    """0.1.38 S53.5 P2, just after ``zero_when_absent_in_instance``: current securities served from a tag, in a filing whose
    balance-sheet calculation places them inside the served cash (``printed_cash.inside_cash``), are not added to it. Securities
    and excess cash become unknown, reason ``unclassified_securities``; the cash-and-short-term subtotal is NOT a fallback (it
    would serve the cash alone). The files are read like S43.3 (``_s43_read``): a file not read (missing, unreadable, SEC
    outage or error) leaves the row unchanged, and after a first outage of the response no further file is read."""
    source = row.sources.get("short_term_securities")
    if row.securities_method != "tagged":
        return
    if not row["short_term_securities"]:             # unknown or zero: nothing to remove
        return
    if row["cash"] is None or source is None:
        return
    read, roles = await _s43_read(reads, calculation.fetch_calculation, cik, source.accession)
    if not read or roles is None:
        return
    _, facts = await _s43_read(reads, instance.fetch_instance, cik, source.accession)   # None when not read
    if not pc.inside_cash(roles, facts, row.fiscal_year_end, source.tag, row["cash"]):
        return
    row.values["short_term_securities"] = None
    row.values["excess_cash"] = None
    row.sources = {k: v for k, v in row.sources.items() if k != "short_term_securities"}
    row.securities_method, row.securities_lines = None, ()
    row.excess_cash_reason = "unclassified_securities"


# REGISTER 0.1.18 (S22.8) : fichier FACULTATIF que la SEC ne sert pas -> les champs qui en dependent restent inconnus.
SOURCE_UNAVAILABLE = "source_unavailable"
_NOT_SERVED = (ErrorCode.UPSTREAM_ERROR, ErrorCode.TIMEOUT, ErrorCode.NO_RESULTS)


async def securities_from_balance_structure(cik: int, row: f10.FinancialYear, facts) -> None:
    """REGISTER 0.1.15 (S1 a S6) : la preuve d'absence a echoue ; lire les lignes de l'actif courant dans la
    structure de calcul du depot d'origine. Un controle rate -> rien ne change (cause dans ``structure_unknown``).
    Structure que la SEC ne sert pas : ``source_unavailable`` (0.1.18, S22.8)."""
    cash = row.sources.get("cash")
    if cash is None:
        row.structure_unknown = "cash_line_missing"
        return
    try:
        roles = await calculation.fetch_calculation(cik, row.original.accession)
    except EdgarError as exc:
        if exc.code not in _NOT_SERVED:
            raise
        row.structure_unknown = row.excess_cash_reason = SOURCE_UNAVAILABLE
        return
    out = bs.current_securities(roles, facts, row.fiscal_year_end, cash.tag, row["cash"])
    if out.value is None:
        row.structure_unknown = out.unknown
        return
    row.values["short_term_securities"] = out.value
    row.values["excess_cash"] = nz.excess_cash(row["cash"], out.value)
    row.excess_cash_reason, row.securities_method, row.securities_lines = None, out.method, out.lines
    row.securities_note = out.note


async def _cash_flow_capex(cik: int, row: f10.FinancialYear, labels=None, qname: str | None = None) -> cs.Outcome:
    """Capex du 10-K d'origine par la structure et les libelles imprimes (S22, S23). Fichier que la SEC ne sert pas ->
    cause ``source_unavailable`` (S22.8) ; instance illisible -> inconnu ; identite ou debit refuses : erreur d'outil."""
    accession, end = row.original.accession, row.fiscal_year_end
    try:
        facts = await instance.fetch_instance(cik, accession)
        roles = None if facts is None else await calculation.fetch_calculation(cik, accession)
        first = cs.capex(roles, facts or [], end, {})
        only = None if qname is None else cs.only_outflow(roles, facts or [], end, qname)
        if first.unknown in cs.UNREADABLE:
            return dataclasses.replace(first, only_outflow=only)
        if labels is None:
            labels = await cash_flow_labels.fetch_labels(cik, accession)
    except EdgarError as exc:
        if exc.code in _NOT_SERVED:
            return cs.Outcome(None, unknown=SOURCE_UNAVAILABLE)
        if exc.code != ErrorCode.PARSE_FAILED:
            raise
        return cs.Outcome(None)
    if labels is None:
        return cs.Outcome(None, unknown="no_labels", only_outflow=only)
    return dataclasses.replace(cs.capex(roles, facts, end, labels), only_outflow=only)


def _keep_refused_fallback(row: f10.FinancialYear, kind: str, out: cs.Outcome, texts: tuple[str, ...] | None = None) -> bool:
    """REGISTER 0.1.19, S26.3 et S26.4 : balise de repli que son libelle fait refuser, mais que la structure du depot prouve
    etre la seule sortie d'investissement : 0 gardee (rien n'a ete investi) ou montant garde avec la note ``intangibles_only``
    (classe ``other`` seulement, valeur strictement positive). Rien d'autre n'est jamais garde ici."""
    value, only = row["capex"], out.only_outflow
    if only is None:
        return False
    if value == 0 and only == 0:
        row.capex_zero_proven = True
        return True
    if (kind == "other" and value is not None and value > 0 and abs(only - value) <= cs.EXACT
            and texts and all(cs.INTANGIBLE_LABEL.search(t) for t in texts)):
        row.capex_note = cs.NOTE_INTANGIBLES
        return True
    return False


async def capex_from_cash_flow_structure(cik: int, row: f10.FinancialYear) -> None:
    """REGISTER 0.1.18 (S22, S23) : capex inconnu -> lignes d'investissement du 10-K d'origine ; capex d'une balise de
    repli -> confirme par le libelle imprime, sinon relu, sinon retire ou note. Balise principale : jamais touchee."""
    source = row.sources.get("capex")
    known = row["capex"] is not None
    if "capex" in row.negative:                     # S44.3 : CapEx negative, null garde, rien n'est relu
        return
    if row.original is None or (known and (source is None or source.tag not in cs.FALLBACK_TAGS)):
        return
    kind = labels = None
    if known:
        try:
            labels = await cash_flow_labels.fetch_labels(cik, row.original.accession)
        except EdgarError as exc:
            if exc.code not in _NOT_SERVED:
                raise
        if labels is None:
            row.capex_note = cs.NOTE_UNCONFIRMED
            return
        kind = cs.label_class(labels.get(f"{calculation.US_GAAP}:{source.tag}"))
        if kind == "capex":
            return
    out = await _cash_flow_capex(cik, row, labels, f"{calculation.US_GAAP}:{source.tag}" if known else None)
    if known and kind in cs.REFUSED and _keep_refused_fallback(
            row, kind, out, labels.get(f"{calculation.US_GAAP}:{source.tag}")):
        return
    if known and out.value is None and kind not in cs.REFUSED:
        row.capex_note = cs.NOTE_UNCONFIRMED
        return
    if known and out.value is not None and abs(out.value - row["capex"]) <= cs.EXACT:
        return
    if known:
        row.sources = {k: v for k, v in row.sources.items() if k != "capex"}
    row.values["capex"], row.capex_method, row.capex_note, row.capex_lines = out.value, out.method, out.note, out.lines
    row.capex_unknown = cs.REFUSED[kind] if known and out.value is None else out.unknown


# S43quater : seules les pannes arretent les lectures S43 d'une reponse : erreur reseau et HTTP 5xx (UPSTREAM_ERROR),
# delai depasse (TIMEOUT), refus de debit 429 et 403 (RATE_LIMITED), autre 403 de la SEC (IDENTITY_REJECTED).
# 404 (NO_RESULTS) ou fichier illisible (PARSE_FAILED) : regle precedente pour cette lecture seulement.
S43_OUTAGES = frozenset({ErrorCode.UPSTREAM_ERROR, ErrorCode.TIMEOUT, ErrorCode.RATE_LIMITED, ErrorCode.IDENTITY_REJECTED})


@dataclass
class S43Reads:
    """S43ter.3.7 precise par S43quater : etat des lectures S43 d'une meme reponse ; apres la premiere panne
    (``S43_OUTAGES``), les lectures S43 restantes sont sautees (regle precedente)."""
    failed: bool = False
    on_failed: Callable[[], None] | None = None       # prevenu a la premiere panne (``corrected_rows``)


async def _s43_read(reads: S43Reads | None, fetch, cik: int, accession: str) -> tuple[bool, Any]:
    """(lu, valeur) ; (False, None) si une erreur reseau a deja eu lieu dans la reponse, ou en cas d'erreur de lecture."""
    if reads is not None and reads.failed:
        return False, None
    try:
        if (outage := provider.recorded_outage()) is not None:
            raise outage                              # meme effet qu'une lecture en panne, sans requete (une panne par reponse)
        return True, await fetch(cik, accession)
    except EdgarError as exc:
        if reads is not None and exc.code in S43_OUTAGES:
            reads.failed = True
            if reads.on_failed is not None:
                reads.on_failed()
        return False, None


async def sbc_from_cash_flow_structure(cik: int, row: f10.FinancialYear, reads: S43Reads | None = None) -> None:
    """REGISTER S43.2 : dans le depot qui porte la SBC, la balise de la liste absente de la structure du tableau des flux
    cede la place aux elements au nom de SBC que ce tableau place sous les flux d'exploitation (valeurs de l'instance du
    depot). Structure ou instance illisible (erreur de lecture comprise), ou aucun element : regle actuelle inchangee.
    L'instance n'est lue que s'il existe un candidat."""
    source = row.sources.get("sbc")
    if row["sbc"] is None or source is None:
        return
    ok, roles = await _s43_read(reads, calculation.fetch_calculation, cik, source.accession)
    if not ok:
        return
    candidates = cfs.sbc_candidates(roles, f"{calculation.US_GAAP}:{source.tag}")
    if not candidates:
        return
    ok, facts = await _s43_read(reads, instance.fetch_instance, cik, source.accession)
    if not ok:
        return
    found = cfs.sbc_from_instance(candidates, facts, row.fiscal_year_end)
    if found is None:
        return
    if found.value < 0:                             # S44.3 : SBC negative -> null
        row.values["sbc"], row.sbc_method = None, None
        row.sources = {k: v for k, v in row.sources.items() if k != "sbc"}
        row.negative = (*row.negative, "sbc")
        return
    row.values["sbc"] = found.value
    # nom local nu, comme les autres sources ; la liste complete est dans ``sbc_lines``
    row.sources["sbc"] = dataclasses.replace(source, tag=found.lines[0][0].rpartition(":")[2], value=found.value)
    row.sbc_method, row.sbc_lines = cfs.SBC_METHOD, found.lines


NOT_ON_BALANCE_SHEET = "not_on_balance_sheet"         # S43.3 : titres tagues hors du bilan, rien n'est ajoute


def _securities_reset(row: f10.FinancialYear, value: float, method: str) -> None:
    """Titres courants remplaces (S43.3) ; cash excedentaire recalcule comme ``build_financials``."""
    row.values["short_term_securities"] = value
    row.securities_method = method
    excess = nz.excess_cash(row["cash"], value)
    row.values["excess_cash"] = excess if excess is not None else row["cash_and_short_term"]
    row.excess_cash_reason = None if row["excess_cash"] is not None else "not_reported"


async def securities_on_balance_sheet(cf: px.CompanyFacts, cik: int, row: f10.FinancialYear,
                                      reads: S43Reads | None = None) -> None:
    """REGISTER S43.3 : un element de la liste des titres n'est ajoute a la tresorerie que s'il figure dans la presentation
    du role de bilan (unique) du depot qui porte la valeur. Chiffre de note : remplace par le premier element de la liste
    present au bilan dans le meme depot, sinon rien n'est ajoute (titres 0, ``not_on_balance_sheet``). Presentation
    illisible (erreur de lecture comprise), bilan non unique ou conflit de balises : regle actuelle inchangee.
    S43 bis : seulement a une date de bilan que le depot imprime (S43bis.4), et seulement si l'actif courant du bilan ne
    presente aucune autre ligne de placements hors liste (S43bis.3 ; structure illisible : inchangee)."""
    source = row.sources.get("short_term_securities")
    if row.securities_method != "tagged" or row["short_term_securities"] is None or source is None:
        return
    if not nz.printed_balance_sheet_date(cf, source.accession, row.fiscal_year_end):
        return
    ok, presentation = await _s43_read(reads, balance_presentation.fetch_presentation, cik, source.accession)
    if not ok:
        return
    shown = nz.securities_on_balance_sheet(presentation, f"{calculation.US_GAAP}:{source.tag}")
    if shown is None or shown:
        return
    listed = [f"{calculation.US_GAAP}:{t}" for t in f10.CONCEPTS["short_term_securities"][0]]
    ok, roles = await _s43_read(reads, calculation.fetch_calculation, cik, source.accession)
    if not ok:
        return
    if nz.other_investment_lines(presentation, roles, listed) != ():
        return
    for tag in f10.CONCEPTS["short_term_securities"][0]:
        if tag == source.tag or not nz.securities_on_balance_sheet(presentation, f"{calculation.US_GAAP}:{tag}"):
            continue
        try:
            fact = px.fact_in_filing(cf, tag, unit="USD", end=row.fiscal_year_end, accession=source.accession,
                                     kind="instant")
        except px.XbrlError as exc:
            if not px.is_conflict(exc):
                raise
            return
        if fact is not None:
            row.sources["short_term_securities"] = fact
            _securities_reset(row, fact.value, "tagged")
            return
    row.sources = {k: v for k, v in row.sources.items() if k != "short_term_securities"}
    _securities_reset(row, 0.0, NOT_ON_BALANCE_SHEET)


async def capex_from_investing_lines(cik: int, row: f10.FinancialYear, reads: S43Reads | None = None) -> None:
    """REGISTER S44.2 (remplace S43.4 et S43bis.2), apres la relecture S22/S23 : la CapEx de balise est relue sur les lignes
    d'investissement du tableau des flux du depot de la valeur (structure de calcul, instance, libelles imprimes ;
    ``capex_rules.decide``). Null ``capex_line_unclear`` quand une ligne douteuse plus grande, ou un tableau qui ne
    boucle pas, empeche de trancher. Fichier illisible (erreur de lecture comprise) ou total absent : inchangee."""
    source = row.sources.get("capex")
    if row.capex_method != "tagged" or row["capex"] is None or source is None:
        return
    found = []
    for fetch in (calculation.fetch_calculation, instance.fetch_instance, cash_flow_labels.fetch_labels):
        ok, value = await _s43_read(reads, fetch, cik, source.accession)
        if not ok or value is None:
            return
        found.append(value)
    roles, facts, labels = found
    out = cr.decide(f"{calculation.US_GAAP}:{source.tag}", row["capex"], roles, facts, row.fiscal_year_end, labels)
    if out is None:
        return
    if out.value is None:
        row.sources = {k: v for k, v in row.sources.items() if k != "capex"}
        row.capex_unknown = cr.CAPEX_LINE_UNCLEAR
    row.values["capex"], row.capex_method, row.capex_lines = out.value, out.method, out.lines


async def revenue_from_statement(cf: px.CompanyFacts, cik: int, row: f10.FinancialYear) -> None:
    """0.1.38 R1 (C1-C3): a chain year that kept a revenue-from-contracts fact (B2 proved no total) is served the
    printed revenue total of its income statement, read from the calculation structure and the instance of the filing
    of that fact (``revenue_statement.statement_total``). A total within 0.5 % of the kept fact changes only the method;
    otherwise revenue, its source (bare local name for a us-gaap element, ``prefix:Name`` for an extension element;
    same filing) and the gross profit built from it follow. No statement total, a missing file or an unreadable one
    (PARSE_FAILED): the row is unchanged, except S53.5 P3 (no single total, but the kept fact is a proven part of
    ``us-gaap:Revenues``: ``rs.part_of_total``, served the same way) and P4 (the total, found by R1 or P3, only adds a legal settlement to the
    kept fact: revenue, source and method unchanged, ``revenue_doubtful`` False). ``cf`` is unused: the
    signature matches the other corrections."""
    source = row.sources.get("revenue")
    if (row.revenue_method != rv.CHAIN or source is None or row.original is None
            or not source.tag.startswith(rv.CONTRACT_PREFIX)):
        return
    try:
        roles = await calculation.fetch_calculation(cik, source.accession)
        if roles is None:
            return
        facts = await instance.fetch_instance(cik, source.accession)
    except EdgarError as exc:
        if exc.code != ErrorCode.PARSE_FAILED:
            raise
        return
    out = rs.statement_total(roles, facts, row.fiscal_year_end)
    if out.value is None:
        # S53.5 P3: no single printed total, but the served contract revenue is a proven part of ``us-gaap:Revenues``
        out = rs.part_of_total(roles, facts, row.fiscal_year_end, f"{rs.US_GAAP}:{source.tag}", source.value)
    if out.value is None:
        return
    if not rv.within(out.value, source.value) and rs.without_settlement(roles, facts, row.fiscal_year_end, out, source.value):
        # S53.5 P4 (also on a P3 total, S53.5bis 2): the total only adds a legal settlement: the kept fact stands
        row.revenue_doubtful = False
        return
    row.revenue_method, row.revenue_doubtful = rv.STATEMENT_TOTAL, False
    if rv.within(out.value, source.value):
        return                                      # C1: same figure, only the method changes
    row.values["revenue"] = out.value
    prefix, _, local = out.qname.partition(":")
    # 0.1.38 C3: us-gaap -> local name; an extension keeps "prefix:Name" so it never matches a us-gaap element
    row.sources["revenue"] = dataclasses.replace(source, tag=local if prefix == rs.US_GAAP else out.qname,
                                                 value=out.value)
    if row.gross_profit_method == "revenue_minus_cost":
        row.values["gross_profit"] = f10.gross_profit_from_cost(out.value, row.sources["gross_profit"])


async def zero_when_absent_in_instance(cf: px.CompanyFacts, cik: int, row: f10.FinancialYear, *,
                                       structure: bool = True) -> None:
    """Debt or current securities unknown: read the instance of the original filing. No nonzero fact of that
    kind (extensions included) -> 0, noted in ``zero_from_instance``.
    0.1.38 D1 guard (S53.1 point 3): no zero is given unless the instance prints a balance sheet of that date.
    ``structure`` (0.1.15): when the proof of absence of securities fails -> balance sheet structure."""
    need_debt = row.debt is not None and row.debt.method == "unavailable" and row.debt.accession
    need_sec = row["excess_cash"] is None and row["cash"] is not None and row.original
    if not (need_debt or need_sec):
        return
    accession = row.debt.accession if need_debt else row.original.accession
    try:
        facts = await instance.fetch_instance(cik, accession)
    except EdgarError as exc:
        # 0.1.13 rules on: unreadable instance -> securities, excess_cash and debt stay unknown, the row
        # (added, corrected or chain) stays; rules off or network error: as in 0.1.12
        if row.revenue_method is None or exc.code != ErrorCode.PARSE_FAILED:
            raise
        return
    if facts is None:
        return
    end, zeroed = row.fiscal_year_end, list(row.zero_from_instance)
    if row.revenue_method is not None and not nz.balance_sheet_printed(facts, end):
        # 0.1.38 D1: no balance sheet of that date in the filing -> nothing is proven absent, debt and
        # securities stay unknown with their reason (no zero, no dimensional read, no structure read)
        if need_debt:
            row.no_balance_sheet_in_filing = True
        if need_sec and accession == row.original.accession:
            row.excess_cash_reason = nz.NO_BALANCE_SHEET
        return
    blocking = (nz.dimensional_borrowing(facts, end)
                if need_debt and row.revenue_method is not None and nz.no_borrowings_reported(facts, end) else None)
    if blocking is not None:
        # 0.1.13 rules (debt tagged only by dimension): neither 0 nor a sum of branches, debt unknown
        row.debt = dataclasses.replace(row.debt, method=nz.DIMENSIONAL_DEBT_METHOD)
        row.values["debt"], row.values["debt_noncurrent"] = None, None
    elif need_debt and nz.no_borrowings_reported(facts, end):
        try:
            debt = nz.debt_in_filing(cf, end, row.debt.accession, row.debt.filed, no_borrowings=True)
        except px.XbrlError as exc:
            # 0.1.13: tag conflict read for the first time here (finance lease) -> debt unknown,
            # the issuer stays; rules off (revenue_method None): error as in 0.1.12
            if row.revenue_method is None or not px.is_conflict(exc):
                raise
            row.note_conflicts(["debt"])
        else:
            row.debt = debt
            row.values["debt"], row.values["debt_noncurrent"] = row.debt.value, row.debt.noncurrent
            zeroed.append("borrowings")
    elif need_debt:
        row.borrowings_unclassified = True            # S22.5: borrowings exist, with no readable total
    if need_sec and accession == row.original.accession:
        # 0.1.13 rules on (revenue_method known): RestrictedCash... is no longer a security (B6)
        if nz.no_securities_reported(facts, end, proven_tags=row.revenue_method is not None):
            row.values["short_term_securities"] = 0.0
            row.values["excess_cash"] = nz.excess_cash(row["cash"], 0.0)
            row.excess_cash_reason, row.securities_method = None, "none_reported_instance"
            zeroed.append("short_term_securities")
        else:
            row.excess_cash_reason = "unclassified_securities"
            if structure and row.revenue_method is not None:        # regles 0.1.13 coupees : pas de structure
                await securities_from_balance_structure(cik, row, facts)
    row.zero_from_instance = tuple(zeroed)


async def amendment5_from_instance(cf: px.CompanyFacts, cik: int, row: f10.FinancialYear) -> None:
    """A5.3 / A5.4 : preuves d'absence lues dans l'instance du 10-K d'ORIGINE (une lecture
    au plus par ligne, cache disque). Instance illisible -> valeurs laissees inconnues."""
    if row.original is None:
        return
    accession, end = row.original.accession, row.fiscal_year_end
    need_liab = False
    conflicts: list[str] = []
    if row["total_liabilities"] is None:
        try:
            se = px.fact_in_filing(cf, "StockholdersEquity", unit="USD", end=end, accession=accession,
                                   kind="instant")
            lse = px.fact_in_filing(cf, nz.LIABILITIES_AND_EQUITY, unit="USD", end=end, accession=accession,
                                    kind="instant")
        except px.XbrlError as exc:
            # A6.2 : conflit de balises sur la voie StockholdersEquity -> passifs inconnus
            if not px.is_conflict(exc):
                raise
            se = lse = None
            conflicts.append("total_liabilities")
        need_liab = (se is not None and lse is not None
                     and not nz.temporary_equity_reported(cf, end, accession, conflicts))
    row.note_conflicts(conflicts)
    # preferentielles en conflit (A6.2) : inconnues pour tous les exercices, la preuve d'absence n'y change rien
    need_pref = row["preferred_stock"] is None and "preferred_stock" not in row.conflicts
    if not (need_liab or need_pref):
        return
    try:
        facts = await instance.fetch_instance(cik, accession)
    except EdgarError as exc:
        if exc.code != ErrorCode.PARSE_FAILED:
            raise                                    # reseau / HTTP : erreur d'outil, on propage
        return                                       # index ou XML illisible : valeurs inconnues (A5.3)
    if facts is None:
        return
    if need_liab and nz.no_minority_interest_reported(facts, end):
        row.values["total_liabilities"] = lse.value - se.value
        row.liabilities_method = "total_minus_equity_no_nci"
    if need_pref and nz.no_preferred_reported(facts, end):
        row.values["preferred_stock"] = 0.0
        row.zero_from_instance = (*row.zero_from_instance, "preferred_stock")


def window_start(rows: list[f10.FinancialYear]) -> date:
    """Debut du premier exercice de la fenetre (meme regle que red_flags)."""
    return min(r.fiscal_year_end for r in rows) - timedelta(days=364)


def _q_key(q: QuarterlyFiling) -> tuple:
    return (q.filed, q.period_end or date.min, q.accession)


def latest_10q(filings: Sequence[Mapping[str, Any]], *, last_annual_filed: date,
               last_fiscal_year_end: date, t: date) -> QuarterlyFiling | None:
    """Plus recent depot de forme exactement ``10-Q`` : depose <= t, depose apres le depot
    annuel d'origine du dernier exercice, fin de periode > fin de cet exercice (fin de periode
    absente : la condition de depot suffit). REGISTER 0.1.5, point 3."""
    best: QuarterlyFiling | None = None
    for row in filings:
        if row.get("form") != "10-Q":
            continue
        filed = date.fromisoformat(row["filing_date"])
        if filed > t or filed <= last_annual_filed:
            continue
        # fin de periode illisible (ex. "2025-03-00") : traitee comme absente
        try:
            period_end = date.fromisoformat(row["report_date"]) if row.get("report_date") else None
        except (ValueError, TypeError):
            period_end = None
        if period_end is not None and period_end <= last_fiscal_year_end:
            continue
        # egalite de date de depot : choix independant de l'ordre (cle depot, fin, accession)
        cand = QuarterlyFiling("10-Q", filed, period_end, row["accession"])
        if best is None or _q_key(cand) > _q_key(best):
            best = cand
    return best


def latest_10q_reason(found: QuarterlyFiling | None, last_annual_form: str) -> str | None:
    """Raison de l'absence de 10-Q (None si trouve)."""
    if found is not None:
        return None
    return NO_10Q_FOREIGN if last_annual_form in px.FOREIGN_FORMS else NO_10Q_NONE


def fiscal_years(rows: Sequence[f10.FinancialYear]) -> list[tuple[date, date]]:
    """(debut S, fin) des exercices des lignes (deja Point-in-Time) : S = debut du fait annuel
    de CA retenu (REGISTER 0.1.6, point 2). Ligne sans debut de CA : ignoree."""
    out = []
    for r in rows:
        src = r.sources.get("revenue")
        if src is not None and src.start is not None:
            out.append((src.start, r.fiscal_year_end))
    return out


# Trou d'annees (REGISTER 0.1.13, B7) : deux fins d'exercice consecutives a plus de 400 jours
# (un exercice de 52/53 semaines fait au plus 371 jours). Affichage seulement.
GAP_DAYS = 400


def history_gaps(rows: Sequence[f10.FinancialYear]) -> list[tuple[date, date]]:
    """Paires (fin avant, fin apres) d'exercices consecutifs de ``rows`` separes de plus de GAP_DAYS."""
    ends = [r.fiscal_year_end for r in rows]
    return [(a, b) for a, b in pairwise(ends) if (b - a).days > GAP_DAYS]


def capex_confirmed(row: f10.FinancialYear) -> bool:
    """Capex du dernier exercice connu ET confirme : balises habituelles (``tagged``) sans note. Sinon le flux de
    tresorerie libre trimestriel reste inconnu (REGISTER 0.1.19, S24 point 4)."""
    return (row["capex"] is not None and row.capex_method == "tagged" and row.capex_note is None
            and not row.capex_zero_proven)


def sbc_confirmed(row: f10.FinancialYear) -> bool:
    """S44.5.1 : SBC du dernier exercice lue sous ses balises (``tagged``) ; relue sur le tableau des flux ou rendue null
    parce que negative, la SBC trimestrielle n'est pas confirmee (meme principe que ``capex_confirmed``)."""
    return row.sbc_method in (None, "tagged") and "sbc" not in row.negative


def quarterly_or_none(cf: px.CompanyFacts, rows: Sequence[f10.FinancialYear], *, t: date,
                      ticker: str) -> qt.QuarterlyBlock | None:
    """Quarterly block; any unexpected error gives None and a log line, never a failed report (REGISTER 0.1.6,
    point 9). When the last fiscal year's revenue method is ``proven_total`` or ``statement_total`` (0.1.38), the
    quarterly revenue is read from that one tag only (REGISTER 0.1.13, B7): the source tag of the year. A
    ``statement_total`` on an extension element (tag "prefix:Name", never in the company facts) gives no tag: the
    usual quarterly chain is kept."""
    try:
        last = rows[-1]
        tag = last.sources["revenue"].tag if last.revenue_method in rv.TOTALS else None
        if last.revenue_method == rv.STATEMENT_TOTAL and (qt.TAXONOMY, tag) not in cf.facts:
            tag = None          # 0.1.38: an extension tag ("prefix:Name") is not in companyfacts; the usual chain stays
        return qt.quarterly_block(
            cf, fiscal_years=fiscal_years(rows), t=t, last_annual_form=last.original_form,
            annual_shares_latest_basis={r.fiscal_year_end: r["diluted_shares_latest_basis"]
                                        for r in rows}, revenue_tag=tag,
            capex_confirmed=capex_confirmed(last),
            capex_tag=last.sources["capex"].tag if "capex" in last.sources else None,
            sbc_confirmed=sbc_confirmed(last))
    except Exception as exc:  # noqa: BLE001 - bloc facultatif : on degrade, on journalise
        log.warning("quarterly block not computed for %s: %s: %s", ticker, type(exc).__name__, exc)
        return None


async def issuer_family(ticker: str, cf: px.CompanyFacts, as_of: date | None) -> str | None:
    """Famille de l'emetteur (S31.1) ; toute erreur de lecture du profil ou de detection -> None, journal ticker et type
    (un simple avis ne fait jamais echouer l'outil)."""
    try:
        profile = await service.company_profile(ticker)
        return ffam.detect_family(cf, profile.get("sic"), as_of=as_of)
    except Exception as exc:  # noqa: BLE001 - avis facultatif : on degrade, on journalise
        log.warning("family detection failed for %s: %s", ticker, type(exc).__name__)
        return None


# Exercices corriges en meme temps : assez pour que l'analyse d'un depot couvre l'attente d'un autre. Le rythme et le
# nombre de requetes simultanees vers la SEC restent ceux du provider (une file unique, ``_MIN_INTERVAL``).
ROWS_AT_ONCE = 4


async def corrected_rows(rows: Sequence[f10.FinancialYear],
                         correct: Callable[[f10.FinancialYear, S43Reads], Awaitable[None]]) -> list[f10.FinancialYear]:
    """``correct`` sur une copie de chaque exercice, ``ROWS_AT_ONCE`` a la fois ; memes resultats que l'un apres l'autre.

    Un seul lien existe entre exercices : apres la premiere panne SEC d'une lecture S43, celles des exercices SUIVANTS
    sont sautees (S43ter.3.7). Les resultats sont donc pris dans l'ordre ; a cet exercice, les suivants, deja commences
    ou non, sont abandonnes puis repris de leur etat d'origine avec ces lectures sautees. Une erreur qui remonte est celle du premier
    exercice en erreur ; aucune tache ne survit a l'appel."""
    out: list[f10.FinancialYear] = []
    failed = False
    with provider.outage_scope():                     # une panne vue par un exercice vaut pour tous (S43, regles de dette)
        while len(out) < len(rows):
            done, failed = await _corrected_until_failure(rows[len(out):], correct, failed)
            out += done
    return out


async def _corrected_until_failure(rows: Sequence[f10.FinancialYear], correct, failed: bool) -> tuple[list[f10.FinancialYear], bool]:
    """Exercices corriges, dans l'ordre, jusqu'a celui de la premiere panne S43 compris (tous si ``failed`` l'etait deja)."""
    gate = asyncio.Semaphore(ROWS_AT_ONCE)
    tasks: list[asyncio.Task] = []

    async def one(i: int, row: f10.FinancialYear) -> tuple[f10.FinancialYear, bool]:
        def drop_later() -> None:                     # leur reponse serait jetee : ne plus rien demander a la SEC
            for later in tasks[i + 1:]:
                later.cancel()

        async with gate:
            reads, work = S43Reads(failed, drop_later), copy.deepcopy(row)
            await correct(work, reads)
            return work, reads.failed

    tasks.extend(asyncio.create_task(one(i, row)) for i, row in enumerate(rows))
    done: list[f10.FinancialYear] = []
    try:
        for task in tasks:
            row, now_failed = await task
            done.append(row)
            if now_failed and not failed:
                return done, True
        return done, failed
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def company_report(ticker: str, *, years: int = 10, as_of: date | None = None,
                         amendment5: bool = True, proven_tags: bool = True,
                         balance_structure: bool = True, capex_structure: bool = True) -> CompanyReport:
    with provider.outage_scope(), raw_files.scope():  # pannes et fichiers bruts de la reponse : en memoire, pour elle seulement
        return await _company_report(ticker, years=years, as_of=as_of, amendment5=amendment5, proven_tags=proven_tags,
                                     balance_structure=balance_structure, capex_structure=capex_structure)


async def _company_report(ticker: str, *, years: int, as_of: date | None, amendment5: bool, proven_tags: bool,
                          balance_structure: bool, capex_structure: bool) -> CompanyReport:
    ident = await service.resolve_ticker(ticker)
    cik = ident["cik_padded"]
    cf = await company_facts(cik)
    # 1 exercice de plus : bilan d'ouverture du premier ROIC (REGISTER, capital moyen), puis
    # MEDIAN_HISTORY_EXTRA exercices de mediane (companyfacts seulement, sans instance).
    # Conflit de balises (A6.2) dans un exercice de mediane : repli sur years + 1 (0.1.1), note.
    history_note = None
    try:
        rows_all = f10.build_financials(cf, years=years + MEDIAN_HISTORY_EXTRA + 1, as_of=as_of,
                                        amendment5=amendment5, proven_tags=proven_tags)
    except px.XbrlError as exc:
        if not px.is_conflict(exc):
            raise
        rows_all = f10.build_financials(cf, years=years + 1, as_of=as_of, amendment5=amendment5,
                                        proven_tags=proven_tags)
        history_note = HISTORY_NOTE
    # S44.5.3: every fiscal year that enters a computation (CapEx median, t-1 and t-2 of the scores, capex_surge),
    # displayed or not, gets the same corrections; a given fiscal year therefore has the same values whatever ``years``
    # is. 0.1.13 rules off (``proven_tags`` false: reproduction of H2, H3, H4): window only, as before
    async def correct(row: f10.FinancialYear, reads: S43Reads) -> None:
        if proven_tags:
            await revenue_from_statement(cf, ident["cik"], row)               # 0.1.38 R1: before anything reads revenue
            await securities_on_balance_sheet(cf, ident["cik"], row, reads)   # S43.3: before any re-read of cash
            await refuse_note_cash(ident["cik"], row, reads)                              # S53.5 P1: before B5
            await cash_from_total(cf, ident["cik"], row)
        await zero_when_absent_in_instance(cf, ident["cik"], row, structure=balance_structure)
        if proven_tags:
            await refuse_securities_inside_cash(ident["cik"], row, reads)                 # S53.5 P2: after the instance zero
        if proven_tags and capex_structure:
            await capex_from_cash_flow_structure(ident["cik"], row)
            await capex_from_investing_lines(ident["cik"], row, reads)        # S44.2: after the S22/S23 review
        if proven_tags:
            await sbc_from_cash_flow_structure(ident["cik"], row, reads)        # S43.2
        if amendment5:
            await amendment5_from_instance(cf, ident["cik"], row)
        if proven_tags:
            await prove_debt_in_filing(cf, ident["cik"], row)          # S29.11, S44.1

    # historique des depots lu pendant les corrections (aucun lien entre eux) ; ses erreurs remontent a leur place d'avant
    filings = asyncio.create_task(history.filing_history(cik, window_start(rows_all[-years:])))
    try:
        kept = 0 if proven_tags else max(0, len(rows_all) - (years + 1))
        rows_all = [*rows_all[:kept], *await corrected_rows(rows_all[kept:], correct)]
        rows_ext = rows_all[-(years + 1):]
        rows = rows_ext[-years:]
        earlier = tuple(rows_all[:-years])
        await complete_last_year_from_instance(ident["cik"], rows[-1])
        hist = await filings
    finally:
        filings.cancel()
        await asyncio.gather(filings, return_exceptions=True)
    # fenetre 8-K bornee a la date d'analyse : rien apres as_of n'est lu (Point-in-Time)
    # Emetteur etranger (20-F) : il ne depose pas de 8-K ; une absence d'item 4.01/4.02
    # n'y prouve rien -> historique traite comme incomplet (statut unknown).
    foreign = rows[-1].original_form in px.FOREIGN_FORMS
    flags = rf.red_flags(rows, history=earlier, filings=hist.filings,
                         filings_history_complete=hist.complete and not foreign,
                         filings_until=as_of or date.today())
    opening = rows_ext[0] if len(rows_ext) > years else None
    buffett = bm.buffett_report(rows, opening=opening, history=earlier)
    t = as_of or date.today()
    found = latest_10q(hist.filings, last_annual_filed=rows[-1].original_filing_date,
                       last_fiscal_year_end=rows[-1].fiscal_year_end, t=t)
    quarterly = quarterly_or_none(cf, (*earlier, *rows), t=t, ticker=ident["ticker"])
    family = await issuer_family(ident["ticker"], cf, as_of)
    return CompanyReport(ident["ticker"], ident["name"], cik, rows, buffett, flags, hist.pages_read, earlier,
                         history_note, found, latest_10q_reason(found, rows[-1].original_form), quarterly, family)


# ------------------------------------------------------------------ valorisation (Phase 2)

@dataclass(frozen=True)
class ValuationReport:
    company: CompanyReport
    t: date
    price_day: date | None
    raw_close: float | None
    shares: float | None
    shares_filed: date | None
    split_factor: float | None
    market_cap: float | None
    market_cap_reason: str | None
    dgs10: tuple[float, date] | None
    rf: float | None
    epv: object
    oe0: object
    oe_yield: object
    implied_growth: object
    # Voie de la capitalisation : "alpaca" (cours brut lu), "user_market_cap", "user_price" ou
    # "none" (aucun cours : cle absente ou actions inconnues). La valeur peut rester None (raison).
    market_cap_source: str = "none"
    # Base des actions : toujours les actions diluees du dernier 10-K (shares / shares_filed).
    # En mode price, la page de garde n'est qu'une garde (fraicheur, split) : cover_*.
    shares_basis: str = "diluted_last_10k"
    cover_shares: float | None = None
    cover_shares_filed: date | None = None
    cover_shares_basis: str | None = None          # S30.2 : cover_page ou sum_of_classes
    # Avertissements du calcul lui-meme (ex. share_count_unchecked) ; l'outil MCP y ajoute les siens.
    warnings: tuple[str, ...] = ()
    # S46.5 : titre cote sous le ticker (``ordinary``, ``ads``, ``unknown``) ; None : regles 0.1.13 coupees (non lu).
    listing_basis: str | None = None


# Sans page de garde utilisable (absente, ou une valeur par classe), le mode price calcule quand
# meme sur les actions diluees du 10-K, gardes non faites : REGISTER "Serveur MCP 0.1.4".
SHARE_COUNT_UNCHECKED = "share_count_unchecked"
# Controle de split du mode price par les cours Alpaca (REGISTER "Serveur MCP 0.1.12", point 1) :
# raison d'une capitalisation absente (facteur different de 1) et avertissement du controle non fait.
SPLIT_SINCE_LAST_10K = "split_since_last_10k"
SPLIT_UNCHECKED = "split_unchecked"
# Duree totale laissee a la lecture Alpaca du controle de split (mode price), nouveaux essais
# compris : une panne ne doit pas bloquer une valorisation au cours fourni (REGISTER 0.1.12).
SPLIT_CHECK_TIMEOUT_SECONDS = 20


# Gardes du mode ``price`` et controle de la page de garde du mode Alpaca : une seule definition, dans
# ``quant/share_check`` (REGISTER 0.1.22, S30). Noms gardes ici pour les appelants existants.
SPLIT_GUARD_RATIO = share_check.SPLIT_GUARD_RATIO
COVER_MAX_AGE_DAYS = share_check.COVER_MAX_AGE_DAYS
COVER_GAP_RATIO = share_check.COVER_GAP_RATIO
COVER_SHARES_GAP = "cover_shares_gap"
# Duree de lecture laissee au document XBRL des classes (S30.9.2), attente d'un tour dans la file SEC non comptee ;
# au-dela : reponse de la 0.1.20.
CLASS_READ_TIMEOUT_SECONDS = 20


async def read_class_sum(ticker: str, cik: int, accession: str) -> share_check.ClassSum | None:
    """Somme des classes du document XBRL du depot ``accession`` (S30.1), ou ``None``. Toute erreur ou lenteur
    donne ``None`` (journal : ticker et type, sans message) : jamais un echec de l'outil (S30.9.2)."""
    try:
        facts = await request_queue.bounded(instance.fetch_instance(cik, accession), CLASS_READ_TIMEOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001 - la lecture du document ne fait jamais echouer l'outil
        log.warning("class sum skipped for %s: %s", ticker, type(exc).__name__)
        return None
    return share_check.sum_of_classes(facts) if facts else None


ABSENCE_READ_TIMEOUT_SECONDS = 20


async def prove_absent(ticker: str, cik: int, accession: str, names: Sequence[str],
                       ends: Collection[date]) -> dict[str, bool | None]:
    """Preuve d'absence (S31.4, S31.12.1) de chaque champ de ``names`` (cles de ``ffam.ABSENT_PREFIXES``) dans le document
    XBRL du depot ``accession`` : True (aucun fait non nul), False (un fait non nul d'un concept de meme famille), None
    (inconnu : document illisible, absent, vide ou plus de 20 s de lecture). Jamais d'erreur (journal : ticker et type)."""
    unknown: dict[str, bool | None] = dict.fromkeys(names)
    try:
        facts = await request_queue.bounded(instance.fetch_instance(cik, accession), ABSENCE_READ_TIMEOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001 - la lecture du document ne fait jamais echouer l'outil
        log.warning("absence proof skipped for %s: %s", ticker, type(exc).__name__)
        return unknown
    if not facts:
        return unknown
    return {n: ffam.absent_in_instance(facts, ffam.ABSENT_PREFIXES[n][0], ends, flow=ffam.ABSENT_PREFIXES[n][1])
            for n in names}


@dataclass(frozen=True)
class FamilyBlock:
    """Chiffres bruts d'une famille de financieres pour le dernier exercice connu (S31). ``figures`` vide pour ``financial_other``."""
    family: str
    fiscal_year_end: date
    accession: str
    figures: dict[str, ffam.Figure]


UNKNOWN_SUFFIX = "_unknown"


async def family_block(ticker: str, cik: int, cf: px.CompanyFacts, family: str | None, as_of: date | None) -> FamilyBlock | None:
    """Chiffres de la famille lus dans companyfacts (dernier 10-K connu a ``as_of`` et son comparatif), puis, SEULEMENT si un
    poste manque sans preuve (raison ``<champ>_unknown``), la preuve d'absence lue dans le document XBRL (S31.4). None hors
    famille ou sans 10-K lisible. Jamais d'erreur reseau : la preuve inconnue laisse la raison."""
    if family is None:
        return None
    found = ffam.last_annual(cf, as_of)
    if found is None:
        return None
    accession, end = found
    prior = ffam.prior_year_end(cf, accession, end)
    figures = ffam.family_figures(family, cf, end, accession, prior, {})
    if figures is None:
        return FamilyBlock(family, end, accession, {})
    wanted = ({f.reason[:-len(UNKNOWN_SUFFIX)] for f in figures.values() if f.reason and f.reason.endswith(UNKNOWN_SUFFIX)}
              & ffam.ABSENT_PREFIXES.keys())
    if wanted:
        ends = tuple(d for d in (end, prior) if d is not None)
        absent = await prove_absent(ticker, cik, accession, sorted(wanted), ends)
        figures = ffam.family_figures(family, cf, end, accession, prior, absent)
    return FamilyBlock(family, end, accession, figures)


async def read_share_check(company: CompanyReport, t: date, report_shares: float | None, *,
                           strict: bool) -> share_check.ShareCheck:
    """Un seul controle du nombre d'actions pour les modes ``price`` (``strict`` : une erreur de lecture des faits
    autre qu'un conflit remonte, comme en 0.1.20) et Alpaca (jamais d'echec). Page de garde simple lue dans
    companyfacts ; le document XBRL du depot le plus recent connu a ``t`` (10-Q le plus recent, sinon 10-K du dernier
    exercice) n'est lu que si elle manque, est en conflit ou est perimee (S30.2). ``report_shares`` : base de split voulue."""
    last = company.rows[-1]
    try:
        cover = px.latest_cover_shares(await company_facts(company.cik_padded), as_of=t)
    except (px.XbrlError, EdgarError) as exc:
        if strict and not (isinstance(exc, px.XbrlError) and px.is_conflict(exc)):
            raise
        if not strict:
            log.warning("cover read skipped for %s: %s", company.ticker, type(exc).__name__)
        cover = None
    if report_shares is None or report_shares <= 0:
        return share_check.ShareCheck(share_check.UNCHECKED, cover.value, cover.filed, share_check.COVER_PAGE) \
            if cover is not None else share_check.ShareCheck(share_check.UNCHECKED)
    k_filed = last.original_filing_date
    classes, classes_filed = None, None
    if cover is None or (cover.value > 0 and not share_check.is_fresh(cover.filed, k_filed, t)):
        q = company.latest_10q
        accession, classes_filed = (q.accession, q.filed) if q is not None else (last.original.accession, k_filed)
        classes = await read_class_sum(company.ticker, int(company.cik_padded), accession)
    return share_check.check_shares(cover, classes, classes_filed, report_shares, last_10k_filed=k_filed, t=t)


def check_user_value(market_cap: float | None, price: float | None) -> None:
    """Au plus une valeur fournie, finie et > 0 ; sinon ``ValueError`` (message pour l'appelant)."""
    if market_cap is not None and price is not None:
        raise ValueError("give market_cap or price, not both.")
    for name, value in (("market_cap", market_cap), ("price", price)):
        if value is not None and not (math.isfinite(value) and value > 0):
            raise ValueError(f"{name} must be a finite number greater than 0, got {value!r}.")


IMPLAUSIBLE_CAP_USD = 1_000_000.0               # REGISTER 0.1.17, S19.3
IMPLAUSIBLE_MARKET_CAP = "implausible_market_cap"


def name_suspect_shares(cap, sh):
    """REGISTER 0.1.17, S20.3 : actions ecartees pour leur echelle -> cette raison, pas ``missing_shares``."""
    from value_machine.providers.prices import pit
    from value_machine.quant import share_scale

    if cap.reason == "missing_shares" and sh is not None and sh.method == share_scale.SUSPECT:
        return pit.MarketCap(None, reason=share_scale.SUSPECT)
    return cap


def guard_implausible_cap(cap, source: str, revenue: float | None):
    """REGISTER 0.1.17, S19.3 : capitalisation calculee < 1 M$ pour un emetteur a plus de 1 M$ de CA -> None,
    raison ``implausible_market_cap``. Un ``market_cap`` donne par l'utilisateur passe tel quel."""
    from value_machine.providers.prices import pit

    if (source != "user_market_cap" and cap.value is not None and cap.value < IMPLAUSIBLE_CAP_USD
            and revenue is not None and revenue > IMPLAUSIBLE_CAP_USD):
        return pit.MarketCap(None, cap.price_day, cap.split_factor, IMPLAUSIBLE_MARKET_CAP)
    return cap


def market_cap_from_price(price: float, check: share_check.ShareCheck, report_shares: float | None) -> tuple[float | None, str | None]:
    """Cours fourni x actions diluees du dernier 10-K (``report_shares``, definition gelee), sous le verdict de
    ``share_check.check_shares`` : ``stale`` -> ``stale_shares``, ``mismatch`` -> ``possible_split_use_market_cap``
    (garde ``SPLIT_GUARD_RATIO``), ``invalid`` -> ``missing_shares``. ``unchecked`` : ``(cours x actions,
    SHARE_COUNT_UNCHECKED)``, valeur calculee mais gardes non confirmees (REGISTER 0.1.4) ; actions du 10-K inconnues
    -> ``missing_shares``."""
    if report_shares is None or report_shares <= 0:
        return None, "missing_shares"
    refusals = {share_check.STALE: "stale_shares", share_check.MISMATCH: "possible_split_use_market_cap",
                share_check.INVALID: "missing_shares"}
    if check.status in refusals:
        return None, refusals[check.status]
    return price * report_shares, SHARE_COUNT_UNCHECKED if check.status == share_check.UNCHECKED else None


def price_auth_reason() -> str:
    """Raison d'une capitalisation absente apres ``PriceAuthError`` : les deux cles Alpaca posees
    -> ``price_credentials_refused`` (revoquees, autre compte, hors abonnement) ; sinon
    ``missing_price_credentials``."""
    from value_machine import credentials
    from value_machine.providers.prices import alpaca

    have = credentials.configured()
    if have[alpaca.KEY_ENV] and have[alpaca.SECRET_ENV]:
        return "price_credentials_refused"
    return "missing_price_credentials"


async def split_factor_since(ticker: str, shares_filed: date, t: date) -> float | None:
    """Facteur de split Alpaca dans ]``shares_filed``, T] (meme lecture que le mode Alpaca : fenetre
    ``shares_filed - 10 j`` a T, cache partage). ``None`` si le controle n'est pas fait : cles
    absentes ou refusees, toute erreur de la lecture (journal : ticker et type, sans message),
    lecture de plus de ``SPLIT_CHECK_TIMEOUT_SECONDS`` (abandonnee), serie vide, sans seance au
    plus tard le jour du depot, ou sans seance a 7 jours ou moins de T."""
    from value_machine.providers.prices import alpaca, pit

    try:
        bars = await asyncio.wait_for(alpaca.fetch_bars(ticker, shares_filed - timedelta(days=10), t),
                                      timeout=SPLIT_CHECK_TIMEOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001 - une erreur Alpaca ne fait jamais echouer le mode price
        log.warning("split check skipped for %s: %s", ticker, type(exc).__name__)
        return None
    bar = pit.bar_at(bars, t)
    if not bars or bars[0].day > shares_filed or bar is None:
        return None
    return pit.split_factor_between(bars, shares_filed, bar.day)


LISTING_READ_TIMEOUT_SECONDS = 20


async def read_listing(company: CompanyReport) -> tuple[lb.Listing, tuple[str, ...]]:
    """REGISTER S46.1 a S46.4 : base de cotation lue dans la page de garde du dernier depot annuel retenu, et ses
    avertissements. Lecture en echec (erreur, lenteur, XML illisible) : ``listing_basis_unchecked`` ; page sans titre :
    le meme pour un 20-F seulement."""
    last = company.rows[-1]
    origin = last.original or last.sources["revenue"]
    try:
        cover = await request_queue.bounded(instance.fetch_cover(int(company.cik_padded), origin.accession),
                                            LISTING_READ_TIMEOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001 - la page de garde ne fait jamais echouer l'outil
        log.warning("listing basis not read for %s: %s", company.ticker, type(exc).__name__)
        cover = None
    found = lb.judge(cover, company.ticker)
    if found.possible_ads:
        return found, (lb.POSSIBLE_ADS,)
    unchecked = cover is None or (not found.titled and last.original_form in px.FOREIGN_FORMS)
    return found, (lb.UNCHECKED,) if unchecked else ()


async def valuation_report(ticker: str, *, years: int = 10, as_of: date | None = None,
                           missing_prices_ok: bool = False, market_cap: float | None = None,
                           price: float | None = None, proven_tags: bool = True) -> ValuationReport:
    """Valorisation a la date T (= ``as_of`` ou aujourd'hui), tout Point-in-Time :
    comptes deposes <= T, cours brut de la derniere seance <= T, DGS10 publie avant T.

    ``missing_prices_ok`` : sans cle de prix ou cles refusees (``PriceAuthError``), capitalisation
    et cours restent inconnus (raison ``price_auth_reason()``) et le reste est calcule. Defaut :
    l'erreur remonte.

    ``market_cap`` ou ``price`` (au plus un, fini et > 0, valant a T) remplace le cours Alpaca.
    ``market_cap`` : Alpaca n'est jamais appele. ``price`` : capitalisation = cours x actions
    diluees du dernier 10-K ; le dernier ``dei:EntityCommonStockSharesOutstanding`` depose <= T
    (``cover_shares``) ne sert que de garde. None avec raison ``stale_shares`` si ce depot precede
    le 10-K du dernier exercice ou date de plus de ``COVER_MAX_AGE_DAYS`` avant T ;
    ``possible_split_use_market_cap`` si ce nombre et les actions du dernier 10-K sont dans un
    rapport >= ``SPLIT_GUARD_RATIO``. Ces gardes passent en premier et n'appellent pas Alpaca.
    Sans page de garde utilisable (aucune, ou une valeur par classe : emetteurs a plusieurs
    classes) : capitalisation calculee sur les actions diluees du 10-K et ``SHARE_COUNT_UNCHECKED``.
    Quand une capitalisation reste calculee, Alpaca est lu pour les seuls splits (REGISTER 0.1.12,
    point 1 ; ``split_factor_since``) : facteur different de 1 depuis le depot des actions du
    10-K -> None avec raison ``SPLIT_SINCE_LAST_10K`` (``split_factor`` rendu) ; controle non fait
    -> capitalisation inchangee et ``SPLIT_UNCHECKED`` apres ``SHARE_COUNT_UNCHECKED`` ; jamais
    d'echec de l'outil pour une erreur Alpaca dans ce mode.
    ``market_cap_source`` reste ``"user_price"`` (ou ``"user_market_cap"``) meme si la
    capitalisation est None ; la raison dit pourquoi.
    Titre ADS relie au ticker (S46, ``read_listing``) : capitalisation calculee None, ``ads_listing``."""
    from value_machine.providers.fred import service as fred
    from value_machine.providers.prices import alpaca, pit
    from value_machine.quant import valuation as v

    check_user_value(market_cap, price)
    t = as_of or date.today()
    company = await company_report(ticker, years=years, as_of=as_of, proven_tags=proven_tags)
    last = company.rows[-1]
    sh = last.shares
    shares = sh.value if sh is not None else None
    shares_filed = sh.filed if sh is not None else None
    cap = pit.MarketCap(None, reason="missing_shares")
    calc_warnings: tuple[str, ...] = ()
    bar = None
    source = "none"
    cover_shares: float | None = None
    cover_shares_filed: date | None = None
    cover_basis: str | None = None
    if market_cap is not None:
        cap, source = pit.MarketCap(market_cap), "user_market_cap"
    elif price is not None:
        source = "user_price"
        check = await read_share_check(company, t, sh.value if sh is not None else None, strict=True)
        cover_shares, cover_shares_filed, cover_basis = check.cover_shares, check.cover_filed, check.basis
        value, reason = market_cap_from_price(price, check, sh.value if sh is not None else None)
        if reason == SHARE_COUNT_UNCHECKED:
            cap, calc_warnings = pit.MarketCap(value), (SHARE_COUNT_UNCHECKED,)
        else:
            cap = pit.MarketCap(value, reason=reason)
        if value is not None:
            factor = (await split_factor_since(company.ticker, shares_filed, t)
                      if shares_filed is not None else None)
            if factor is None:
                calc_warnings = (*calc_warnings, SPLIT_UNCHECKED)
            elif factor != 1.0:
                cap = pit.MarketCap(None, split_factor=factor, reason=SPLIT_SINCE_LAST_10K)
            else:
                cap = pit.MarketCap(value, split_factor=factor, reason=cap.reason)
            if cap.value is not None and check.status == share_check.GAP:
                calc_warnings = (*calc_warnings, COVER_SHARES_GAP)
    elif shares is not None and shares_filed is not None:
        try:
            bars = await alpaca.fetch_bars(company.ticker, shares_filed - timedelta(days=10), t)
        except alpaca.PriceAuthError:
            if not missing_prices_ok:
                raise
            cap = pit.MarketCap(None, reason=price_auth_reason())
        else:
            cap = pit.market_cap_at(bars, t, shares, shares_filed)
            bar = pit.bar_at(bars, t)
            source = "alpaca"
            if cap.value is not None:
                # REGISTER 0.1.20, S28.2 et 0.1.22, S30 : meme controle, en lecture seule ; une erreur ne fait jamais
                # echouer le mode Alpaca. La capitalisation Alpaca est sur la base de split de T : comparer a la meme base.
                check = await read_share_check(company, t, shares * (cap.split_factor or 1.0), strict=False)
                cover_shares, cover_shares_filed, cover_basis = check.cover_shares, check.cover_filed, check.basis
                # pas de borne haute ici : une page de garde simple >= 1,2 x avertit aussi (comme en 0.1.20)
                if check.status == share_check.GAP or (check.status == share_check.MISMATCH
                                                       and check.ratio >= COVER_GAP_RATIO):
                    calc_warnings = (*calc_warnings, COVER_SHARES_GAP)
    # REGISTER 0.1.17, S19.3 : une capitalisation calculee sous 1 M$ pour un emetteur a plus de 1 M$ de CA
    # est une echelle fausse (actions ou cours) ; seul un market_cap donne par l'utilisateur passe tel quel.
    cap = guard_implausible_cap(name_suspect_shares(cap, sh), source, last["revenue"])
    listing = lb.Listing(None)
    if proven_tags:                                  # S46 ; market_cap fourni : valeur telle quelle (S46.5)
        listing, listing_warnings = await read_listing(company)
        calc_warnings = (*calc_warnings, *listing_warnings)
        if listing.basis == lb.ADS and source != "user_market_cap":
            cap = pit.MarketCap(None, cap.price_day, cap.split_factor, lb.ADS_LISTING)     # remplace toute raison
    dgs10 = await fred.observation_before("DGS10", t)
    rf = v.risk_free(dgs10[0] if dgs10 else None).value
    oe0 = v.owner_earnings_base(company.rows, company.history)
    return ValuationReport(
        company, t, bar.day if bar else None, bar.raw_close if bar else None, shares, shares_filed,
        cap.split_factor, cap.value, cap.reason, dgs10, rf,
        v.epv(company.rows, rf) if rf is not None else v.EPV(None, None, "missing_dgs10"),
        oe0, v.owner_earnings_yield(oe0.value, cap.value, rf), v.reverse_dcf(oe0.value, cap.value),
        market_cap_source=source, cover_shares=cover_shares, cover_shares_filed=cover_shares_filed,
        cover_shares_basis=cover_basis, warnings=calc_warnings, listing_basis=listing.basis,
    )
