"""Outil ``vm_company_sheet`` (lot 1, REGISTER "D1 - Fiche durable") : la reponse annuelle de ``vm_financials``
gardee par societe et par dernier depot annuel, relue seulement quand un nouveau depot annuel arrive.

Cle (``store.company_sheet.SheetKey``) : CIK, numero du dernier depot annuel depose au plus tard a la date
(``store.annual_index.latest_annual``), nombre d'exercices, version du serveur. Aucun second calcul : la fiche est
``tools_numbers.financials_forms``, la fonction de ``vm_financials``.

Blocs gardes : ``rows``, ``buffett``, ``flags``, ``capital_allocation``, ``trends``, ``scores`` (forme detaillee), plus
l'identite, les trous d'historique et les avertissements annuels. Jamais gardes : ``quarterly``, ``latest_10q``,
``financial``. Ce qui depend de la seule date (``stale_annual_figures``, ``years_note``) est recalcule a chaque reponse.

Garde de stockage : une fiche n'est gardee que si le dernier depot annuel lu par ``vm_financials`` (numero de depot le
plus recent des sources des lignes detaillees) est celui de la cle ; sinon elle est servie ``read`` avec
l'avertissement ``SHEET_NOT_STORED`` et n'est pas gardee.

Erreurs gardees par (CIK, depot, version) : seules les erreurs de ``RETRY_AFTER_NEW_FILING`` (non transitoires), jamais
relues pour ce depot. Une panne amont (``UPSTREAM_ERROR``, reseau ou 5xx, a reessayer) n'est jamais gardee : l'appel
suivant relit, et rend la fiche si la SEC repond. Les autres erreurs (delai, file, erreur interne) ne sont pas gardees.

Outil ``vm_prefilter`` (lot 1 tache 6) : tri de volume sur les ventes annuelles des FSDS (``store.fsds``, regles A, B,
C dans sa docstring), ``pass`` / ``fail`` / ``unknown`` contre deux seuils obligatoires. Trimestres FSDS de ``as_of``
moins 3 ans a ``as_of`` telecharges dans l'appel s'ils manquent (du plus ancien au plus recent) ; le trimestre en cours,
ou un 404 sur un trimestre fini depuis au plus ``PUBLISH_GRACE_DAYS`` jours, est rendu ``not_published`` (pas note,
redemande au prochain appel) ; un 404 plus ancien est une erreur. Au-dela de ``BUDGET_S``, erreur ``TIME_BUDGET``
(retryable, ``quarters_left``) : la lecture d'un trimestre commencee va a son terme, reste notee et son zip est
efface (``fsds.load_quarter``) ; un zip reste est efface au prochain appel.
Regle E (decision du controleur, revue de la tache 6) : quand ``not_published`` n'est pas vide, une ligne ``fail`` dont
l'exercice suivant (``fiscal_year_end`` + 12 mois) finit au plus tard a la fin du dernier trimestre non publie devient
``unknown`` / ``fsds_quarter_not_published`` (son rapport annuel suivant est peut-etre dans ce trimestre) ; ``pass``
reste ``pass``.
"""
from __future__ import annotations

import asyncio
import hashlib
import math
import time
from datetime import date
from typing import Annotated, Any

from mcp.server import MCPServer
from pydantic import Field

import value_machine
from value_machine import disk_cache
from value_machine.mcp import params
from value_machine.mcp import tools_numbers as tn
from value_machine.mcp.errors import (
    envelope,
    mask,
    payload_for,
    to_tool_error,
    tool_errors,
)
from value_machine.mcp.params import AsOf, as_of_date, invalid, read_only
from value_machine.mcp.serialize import compact_json, fit, json_text
from value_machine.providers.sec_edgar import datasets, service
from value_machine.providers.sec_edgar.datasets import ANNUAL_FORMS, AnnualFiling
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode
from value_machine.providers.sec_edgar.instance import cache_dir
from value_machine.store import annual_index, company_sheet, fsds
from value_machine.store.company_sheet import (
    RETRY_AFTER_NEW_FILING,
    SheetKey,
)

MAX_TICKERS = 25
AT_ONCE = 3                       # societes lues en meme temps, comme vm_screen
BUDGET_S = 150.0                  # au-dela, les tickers non lus ou en cours sortent time_budget (delai d'un client MCP)
MIN_YEARS, MAX_YEARS, DEFAULT_YEARS = 3, 10, 5
clock = time.monotonic            # remplacable en test

STATES = ("reused", "read", "error", "time_budget")
KEPT_BLOCKS = ("rows", "buffett", "flags", "capital_allocation", "trends", "scores")
NEVER_KEPT = ("quarterly", "latest_10q", "latest_10q_reason", "financial", "years_note")
STORED_ERRORS = RETRY_AFTER_NEW_FILING          # jamais UPSTREAM_ERROR : une panne passe, elle ne se garde pas
SHEET_NOT_STORED = "sheet_not_stored_filing_mismatch"
NO_INDEXED_FILING = "no_annual_filing_in_index"
ANNUAL_ONLY = "annual_figures_only"
BUDGET_MESSAGE = ("Time budget of this call spent before this ticker was fully read; call vm_company_sheet again with "
                  "the remaining tickers (what was read is kept).")
KEPT_ERROR_MESSAGE = ("{code} recorded for this annual filing by this server version; not read again until a new "
                      "annual filing or a new server version.")
HINT = "ask for fewer tickers; the complete sheets are in file."


def _server_version() -> str:
    return value_machine.__version__


def _tickers(raw: list[str], limit: int = MAX_TICKERS) -> list[str]:
    """Majuscules, ``BRK.B`` -> ``BRK-B``, sans doublon, ordre alphabetique (comme vm_screen)."""
    cleaned = [t.strip().upper().replace(".", "-") for t in raw]
    if not cleaned or not all(cleaned):
        raise invalid("tickers must be a non-empty list of ticker symbols.")
    unique = sorted(set(cleaned))
    if len(unique) > limit:
        raise invalid(f"at most {limit} tickers per call, got {len(unique)}.")
    return unique


def _years(years: int) -> int:
    if not MIN_YEARS <= years <= MAX_YEARS:
        raise invalid(f"years must be between {MIN_YEARS} and {MAX_YEARS}, got {years}.")
    return years


def _filing(f: AnnualFiling | None) -> dict[str, Any] | None:
    return None if f is None else {"form": f.form, "filed": f.filed.isoformat(), "accession": f.accession}


def used_accession(detailed: dict[str, Any]) -> str | None:
    """Numero du depot annuel le plus recent (date de depot, puis numero) parmi les sources des lignes detaillees."""
    best: tuple[str, str] | None = None
    for row in detailed.get("rows") or ():
        for fact in (*(row.get("sources") or {}).values(), row.get("original")):
            if isinstance(fact, dict) and fact.get("form") in ANNUAL_FORMS and fact.get("accession"):
                cand = (str(fact.get("filed") or ""), fact["accession"])
                best = cand if best is None or cand > best else best
    return None if best is None else best[1]


def sheet_of(forms: tn.FinancialsForms) -> dict[str, Any]:
    """Fiche gardee : lignes concises (``fiscal_years``) et forme detaillee sans les blocs jamais gardes ni ce qui
    depend de la date seule."""
    if forms.only is not None:      # BDC sans chiffre d'affaires annuel : aucune ligne, donc jamais gardee (garde)
        return {"fiscal_years": [], "detailed": {k: v for k, v in forms.only.items()
                                                 if k not in NEVER_KEPT and k != "disclaimer"}}
    detailed = {k: v for k, v in forms.detailed.items() if k not in NEVER_KEPT}
    detailed["warnings"] = [w for w in forms.detailed.get("warnings", []) if w != tn.STALE_ANNUAL]
    return {"fiscal_years": forms.concise["rows"], "detailed": detailed}


def served(sheet: dict[str, Any], t: date | None) -> dict[str, Any]:
    """Fiche servie a la date ``t`` : avertissement de fraicheur et note des exercices recalcules (meme regle et meme
    place que dans vm_financials)."""
    detailed = dict(sheet["detailed"])
    rows = detailed.get("rows") or []
    last = date.fromisoformat(rows[-1]["fiscal_year_end"]) if rows else None
    warnings = list(detailed.get("warnings", []))
    tail = [ANNUAL_ONLY] if ANNUAL_ONLY in warnings else []
    detailed["warnings"] = [*(w for w in warnings if w != ANNUAL_ONLY), *tn.stale_warnings(last, t), *tail]
    returned, requested = detailed.get("years_returned"), detailed.get("years_requested")
    if isinstance(returned, int) and isinstance(requested, int) and returned < requested and rows:
        detailed["years_note"] = tn.years_note(returned, t)
    return detailed


def _row(ticker: str, state: str, *, cik: int | None = None, filing: AnnualFiling | None = None,
         sheet: dict[str, Any] | None = None, error: dict[str, Any] | None = None,
         warnings: list[str] | None = None) -> dict[str, Any]:
    return {"ticker": ticker, "cik": cik, "state": state, "annual_filing": _filing(filing),
            "fiscal_years": sheet["fiscal_years"] if sheet else [], "warnings": warnings or [],
            "error": error, "_sheet": sheet}


def _error(exc: BaseException) -> dict[str, Any]:
    error = payload_for(exc)["error"]
    return {**error, "message": mask(str(error.get("message", "")))}


async def _read(ticker: str, years: int, t: date | None) -> dict[str, Any]:
    return sheet_of(await tn.financials_forms(ticker, years, t))


async def company_row(ticker: str, years: int, t: date | None) -> dict[str, Any]:
    """Ligne d'un ticker : fiche gardee (``reused``), lue (``read``) ou erreur (``error``) ; une exception = erreur
    non gardee (l'appelant la rend)."""
    ident = await service.resolve_ticker(ticker)
    cik, version = int(ident["cik"]), _server_version()
    filing = await annual_index.latest_annual(cik, t or params.today())
    if filing is None:                            # aucun depot annuel dans l'index depuis 2009 : rien a garder
        return _row(ticker, "read", cik=cik, sheet=await _read(ticker, years, t), warnings=[NO_INDEXED_FILING])
    key = SheetKey(cik, filing.accession, years, version)
    # Index du trimestre de as_of pas regle (extrait partiel telecharge au plus tard le jour as_of) : un depot recent peut
    # y manquer ; ni fiche gardee ni erreur gardee n'est servie, on lit en entier (la garde de stockage decide du reste).
    settled = await annual_index.settled_through(t or params.today())
    if settled and (sheet := await company_sheet.get(key)) is not None:
        return _row(ticker, "reused", cik=cik, filing=filing, sheet=sheet)
    kept = await company_sheet.error(cik, filing.accession, version) if settled else None
    if kept is not None and kept.code in RETRY_AFTER_NEW_FILING:
        error = {"code": kept.code, "message": KEPT_ERROR_MESSAGE.format(code=kept.code), "retryable": False}
        return _row(ticker, "error", cik=cik, filing=filing, error=error)
    try:
        sheet = await _read(ticker, years, t)
    except Exception as exc:  # noqa: BLE001 - erreur rendue dans la ligne ; gardee si son code l'est
        error = _error(exc)
        if error["code"] in STORED_ERRORS:
            await company_sheet.put_error(cik, filing.accession, version, error["code"])
        return _row(ticker, "error", cik=cik, filing=filing, error=error)
    if used_accession(sheet["detailed"]) != filing.accession:      # garde de stockage (REGISTER D1)
        return _row(ticker, "read", cik=cik, filing=filing, sheet=sheet, warnings=[SHEET_NOT_STORED])
    await company_sheet.put(key, ticker, sheet)
    return _row(ticker, "read", cik=cik, filing=filing, sheet=sheet)


def _out_path(t: date, years: int, names: list[str]):
    digest = hashlib.sha256(",".join(names).encode("ascii", "replace")).hexdigest()[:12]
    return cache_dir() / "store" / "out" / f"company_sheet_{t.isoformat()}_y{years}_{digest}.json"


def _write(path, payload: dict[str, Any]) -> None:
    if not disk_cache.write_atomic(path, json_text(payload).encode("utf-8")):
        raise OSError(f"cannot write {path.name} in the server cache")


# ------------------------------------------------------------------ vm_prefilter (lot 1 tache 6)
MAX_PREFILTER_TICKERS = 500
PREFILTER_STATES = ("pass", "fail", "unknown")
FSDS_YEARS_BACK = 3               # trimestres FSDS lus : de celui de as_of moins 3 ans a celui de as_of
PUBLISH_GRACE_DAYS = 90           # un 404 sur un trimestre fini depuis moins longtemps : pas encore publie
PREFILTER_BUDGET_MESSAGE = ("Time budget of this call spent while downloading SEC Financial Statement Data Sets; call "
                            "vm_prefilter again with the same arguments (quarters already read are kept).")
NOT_PUBLISHED_WARNING = ("fsds_quarters_not_published: filings made in these quarters are not seen yet; a company "
                         "may show an older fiscal year or unknown.")
PREFILTER_NOTE = ("Volume screen on revenue only, not a quality verdict; unknown is never a reject (read the company in "
                  "full). The retained figures are read in vm_financials.")


def _threshold(name: str, value: float | None, *, minimum: float | None = None) -> float:
    if value is None:
        raise invalid(f"{name} is required (the server holds no threshold of its own).")
    if not math.isfinite(value) or (minimum is not None and value < minimum):
        raise invalid(f"{name} must be a finite number{'' if minimum is None else f' >= {minimum}'}, got {value!r}.")
    return float(value)


def fsds_window(day: date) -> list[tuple[int, int]]:
    """Trimestres FSDS de celui de ``day`` moins ``FSDS_YEARS_BACK`` ans a celui de ``day``, du plus ancien au plus
    recent."""
    year, quarter = datasets.quarter_of(day)
    out, cur = [], (year - FSDS_YEARS_BACK, quarter)
    while cur <= (year, quarter):
        out.append(cur)
        cur = (cur[0] + 1, 1) if cur[1] == 4 else (cur[0], cur[1] + 1)
    return out


def _qname(year: int, quarter: int) -> str:
    return f"{year}q{quarter}"


async def _load_fsds(day: date, today: date, start: float) -> tuple[list[str], list[str]]:
    """Trimestres lus (deja notes ou telecharges) et non publies ; ``TIME_BUDGET`` au-dela de ``BUDGET_S``."""
    window = fsds_window(day)
    read, not_published = [], []
    for i, (year, quarter) in enumerate(window):
        end = datasets.quarter_end(year, quarter)
        if end >= today:                                  # trimestre en cours : pas de fichier FSDS
            not_published.append(_qname(year, quarter))
            continue
        if await fsds.is_recorded(year, quarter):
            fsds.drop_zip(year, quarter)                  # zip reste d'un appel interrompu
            read.append(_qname(year, quarter))
            continue
        left = BUDGET_S - (clock() - start)
        try:
            if left <= 0:
                raise TimeoutError
            async with asyncio.timeout(left):
                await fsds.load_quarter(year, quarter)
        except TimeoutError:
            rest = [_qname(y, q) for y, q in window[i:] if datasets.quarter_end(y, q) < today]
            raise to_tool_error(envelope("TIME_BUDGET", PREFILTER_BUDGET_MESSAGE, retryable=True,
                                         quarters_read=read, quarters_left=rest)) from None
        except EdgarError as exc:
            if exc.code == ErrorCode.NO_RESULTS and (today - end).days <= PUBLISH_GRACE_DAYS:
                not_published.append(_qname(year, quarter))
                continue
            raise
        read.append(_qname(year, quarter))
    return read, not_published


def _stale_fail(row: dict[str, Any], not_published: list[str]) -> dict[str, Any]:
    """Regle E : un ``fail`` dont l'exercice suivant (fin d'exercice + 12 mois) se termine au plus tard a la fin du
    dernier trimestre FSDS non publie devient ``unknown`` / ``fsds_quarter_not_published`` (son rapport annuel suivant
    peut s'y trouver). ``pass`` reste ``pass``."""
    if row["state"] != "fail" or not not_published or row["fiscal_year_end"] is None:
        return row
    last = max(datasets.quarter_end(int(q[:4]), int(q[5:])) for q in not_published)
    if fsds.next_fiscal_year_end(date.fromisoformat(row["fiscal_year_end"])) > last:
        return row
    return {**row, "state": "unknown", "reason": fsds.NOT_PUBLISHED}


def _prefilter_row(ticker: str, cik: int | None, pair: fsds.RevenuePair | None, min_revenue: float,
                   min_growth: float) -> dict[str, Any]:
    if cik is None or pair is None:
        return {"ticker": ticker, "cik": None, "state": "unknown", "revenue": None, "prior_revenue": None,
                "growth_pct": None, "fiscal_year_end": None, "accession": None, "reason": fsds.TICKER_UNKNOWN}
    state = fsds.decide(pair, min_revenue, min_growth)
    return {"ticker": ticker, "cik": cik, "state": state, "revenue": pair.latest, "prior_revenue": pair.prior,
            "growth_pct": fsds.growth_pct(pair),
            "fiscal_year_end": pair.fiscal_year_end.isoformat() if pair.fiscal_year_end else None,
            "accession": pair.accession, "reason": fsds.reason_of(pair) if state == "unknown" else None}


def register_batch(server: MCPServer) -> None:
    """Outils vm_company_sheet et vm_prefilter."""

    @server.tool(**read_only("Revenue volume pre-filter over a list"))
    @tool_errors
    @compact_json
    async def vm_prefilter(
            tickers: Annotated[list[str], Field(
                description=f"1 to {MAX_PREFILTER_TICKERS} US-listed tickers, e.g. [\"MSFT\", \"KO\"].")],
            min_revenue_usd: Annotated[float | None, Field(
                description="Required. Minimum revenue of the latest fiscal year, in USD (>= 0).")] = None,
            min_growth_pct: Annotated[float | None, Field(
                description="Required. Minimum revenue growth over the previous fiscal year, in percent "
                            "(e.g. 5 for +5 %).")] = None,
            as_of: AsOf = None,
    ) -> dict[str, Any]:
        """Volume pre-filter on annual revenue read in the SEC Financial Statement Data Sets: for each ticker, state pass (latest revenue >= min_revenue_usd and growth over the previous fiscal year >= min_growth_pct), fail, or unknown (reason no_annual_filing_in_fsds, no_revenue_tag, no_prior_year, prior_not_positive when the previous revenue is zero or negative, ticker_unknown, or fsds_quarter_not_published: a fail whose next annual report may sit in a data set the SEC has not published yet). Both thresholds are required: the server holds none.
        This is a volume screen, not a proof of quality, and unknown is never a reject: read those companies in full. The retained figures are read in vm_financials. Only filings made on or before as_of are read (10-K, 10-K/A, 20-F, 40-F).
        The first call downloads the missing quarterly data sets (as_of minus 3 years to as_of, about 100 MB each, read once and kept as revenue rows only); past 150 s it answers TIME_BUDGET: call again with the same arguments. Before interpreting a field, call vm_guide topic prefilter.
        No recommendation."""
        names = _tickers(tickers, MAX_PREFILTER_TICKERS)
        min_revenue = _threshold("min_revenue_usd", min_revenue_usd, minimum=0.0)
        min_growth = _threshold("min_growth_pct", min_growth_pct)
        t = as_of_date(as_of)
        today = params.today()
        day = t or today
        start = clock()
        read, not_published = await _load_fsds(day, today, start)
        mapping = await service._ticker_map()
        ciks = {name: (int(mapping[name]["cik"]) if name in mapping else None) for name in names}
        found = await fsds.pairs(sorted({c for c in ciks.values() if c is not None}), day)
        rows = [_stale_fail(_prefilter_row(name, ciks[name], found.get(ciks[name]) if ciks[name] is not None
                                           else None, min_revenue, min_growth), not_published) for name in names]
        counts = {s: sum(1 for r in rows if r["state"] == s) for s in PREFILTER_STATES}
        out = {"as_of": day.isoformat(), "min_revenue_usd": min_revenue, "min_growth_pct": min_growth,
               "counts": counts, "rows": rows,
               "fsds_quarters": {"read": read, "not_published": not_published},
               "warnings": [NOT_PUBLISHED_WARNING] if not_published else [],
               "note": PREFILTER_NOTE, "disclaimer": tn.DISCLAIMER}
        return fit(out, hint="ask for fewer tickers.")

    @server.tool(**read_only("Kept annual sheets over a list"))
    @tool_errors
    @compact_json
    async def vm_company_sheet(
            tickers: Annotated[list[str], Field(
                description=f"1 to {MAX_TICKERS} US-listed tickers, e.g. [\"MSFT\", \"KO\"].")],
            as_of: AsOf = None,
            years: Annotated[int, Field(
                description=f"Number of fiscal years, {MIN_YEARS} to {MAX_YEARS}.")] = DEFAULT_YEARS,
    ) -> dict[str, Any]:
        """For a list of US-listed issuers, the annual answer of vm_financials (rows, buffett, flags, capital_allocation, trends, scores), kept per company and per latest annual filing (10-K, 20-F, 40-F and amendments) filed on or before as_of: it is read again only when a new annual filing appears or the server version changes, so two dates that see the same annual filing get the same sheet.
        One row per company, alphabetical: state reused (kept sheet), read (read now), error or time_budget (call again with those tickers); annual_filing is the filing that keys the sheet; fiscal_years are the concise yearly rows of vm_financials. file is the path of a JSON file with the complete sheets (detailed form).
        Not here: quarterly figures, the latest 10-Q and the financial block; for them call vm_financials, and vm_valuation for valuation figures. Before interpreting a field, call vm_guide topic company_sheet.
        No recommendation."""
        names, t, n = _tickers(tickers), as_of_date(as_of), _years(years)
        day = t or params.today()
        start, gate = clock(), asyncio.Semaphore(AT_ONCE)

        async def one(ticker: str) -> dict[str, Any]:
            async with gate:
                late = _row(ticker, "time_budget",
                            error={"code": "TIME_BUDGET", "message": BUDGET_MESSAGE, "retryable": True})
                left = BUDGET_S - (clock() - start)
                if left <= 0:
                    return late
                try:
                    async with asyncio.timeout(left) as limit:      # une lecture bloquee ne fait pas perdre les autres
                        return await company_row(ticker, n, t)
                except Exception as exc:  # noqa: BLE001 - un ticker en erreur ne fait pas tomber la liste
                    if limit.expired():
                        return late
                    return _row(ticker, "error", error=_error(exc))

        async with asyncio.TaskGroup() as group:          # appel annule : aucune lecture ne continue derriere
            tasks = [group.create_task(one(ticker)) for ticker in names]
        rows = [task.result() for task in tasks]
        path = _out_path(day, n, names)
        sheets = [{**{k: v for k, v in r.items() if k != "_sheet"},
                   "sheet": served(r["_sheet"], t) if r["_sheet"] else None} for r in rows]
        _write(path, {"as_of": day.isoformat(), "years": n, "server_version": _server_version(), "sheets": sheets})
        for r in rows:
            del r["_sheet"]
        counts = {s: sum(1 for r in rows if r["state"] == s) for s in STATES}
        out = {"as_of": day.isoformat(), "years": n, "counts": counts, "rows": rows, "file": str(path),
               "disclaimer": tn.DISCLAIMER}
        return fit(out, concise=lambda: {**out, "rows": [{**r, "fiscal_years": None} for r in rows],
                                         "fiscal_years_note": "fiscal_years left out for size; read them in file."},
                   hint=HINT)
