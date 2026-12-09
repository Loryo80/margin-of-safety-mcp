"""Textes d'un 10-K (Item 1, 1A, 7) et du DEF 14A suivant, Point-in-Time (REGISTER H2.1).

- 10-K : le dernier 10-K (jamais 10-K/A, 10-KT, 20-F) depose <= ``as_of`` ; c'est le
  depot d'origine de son exercice. Document principal (``primaryDocument``).
- DEF 14A : le PREMIER depose apres ce 10-K et <= ``as_of`` ; sinon absent (raison).
- Un depot est immuable : le texte du document (``parsers.html_to_text``) est garde sur
  disque, compresse, cle = accession + document + TEXT_VERSION. Le decoupage
  (``sections.py``) est refait a chaque appel (rapide, versionne a part).
- Section introuvable -> ``Cut.reason`` renseigne, texte None ; jamais une exception qui
  emporterait les autres sections, jamais un decoupage devine.
"""
from __future__ import annotations

import gzip
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from value_machine import disk_cache

from . import history, parsers, provider, sections
from .errors import EdgarError, ErrorCode
from .instance import cache_dir
from .service import _archive_dir, _parse_iso_date, _submissions, resolve_ticker

TEXT_VERSION = 1
TEN_K_FORMS = frozenset({"10-K"})
PROXY_FORMS = frozenset({"DEF 14A"})
TEN_K_LOOKBACK_DAYS = 730      # fenetre relue dans les pages anciennes si la page recente n'a pas de 10-K


@dataclass(frozen=True)
class SourceDoc:
    form: str
    accession: str
    filed: date
    primary_document: str
    url: str


@dataclass(frozen=True)
class ReportSections:
    ticker: str
    cik: int
    company: str | None
    ten_k: SourceDoc
    proxy: SourceDoc | None
    proxy_reason: str | None              # "no_proxy_after_10k" si absent
    cuts: dict[str, sections.Cut]         # "1", "1A", "7", "DEF14A"


def select_documents(filings: list[dict], as_of: date) -> tuple[dict | None, dict | None]:
    """(10-K, DEF 14A) selon la regle gelee. Pur, teste par mutation."""
    def filed(f):
        return _parse_iso_date(f.get("filing_date"))

    tenks = [f for f in filings
             if f.get("form") in TEN_K_FORMS and filed(f) is not None and filed(f) <= as_of]
    if not tenks:
        return None, None
    ten_k = max(tenks, key=lambda f: (filed(f), f.get("accession") or ""))
    k_date = filed(ten_k)
    proxies = [f for f in filings
               if f.get("form") in PROXY_FORMS and filed(f) is not None
               and k_date < filed(f) <= as_of]
    proxy = min(proxies, key=lambda f: (filed(f), f.get("accession") or "")) if proxies else None
    return ten_k, proxy


def _doc(cik: int, f: dict) -> SourceDoc:
    doc = f.get("primary_document")
    if not doc:
        raise EdgarError(ErrorCode.PARSE_FAILED, f"{f.get('form')} {f.get('accession')} sans primaryDocument.")
    directory = _archive_dir(cik, f["accession"])
    return SourceDoc(form=f["form"], accession=f["accession"], filed=_parse_iso_date(f["filing_date"]),
                     primary_document=doc, url=f"https://www.sec.gov/{directory}/{doc}")


def _text_path(cik: int, d: SourceDoc) -> Path:
    safe = d.primary_document.replace("/", "_")
    return cache_dir() / "sec_text" / str(cik) / f"{d.accession}-{safe}.v{TEXT_VERSION}.txt.gz"


async def document_text(cik: int, d: SourceDoc) -> str:
    path = _text_path(cik, d)
    if disk_cache.enabled() and path.is_file():
        try:
            return gzip.decompress(path.read_bytes()).decode("utf-8")
        except disk_cache.READ_ERRORS:
            pass                                       # corrompu : on refait
    html = await provider.get_provider().fetch(
        f"{_archive_dir(cik, d.accession)}/{d.primary_document}", host="www",
        fresh_ttl=provider.TTL_ARCHIVE_DOC, store=False)
    text = parsers.html_to_text(html)                 # valide AVANT d'ecrire le cache
    if disk_cache.enabled():
        disk_cache.write_atomic(path, gzip.compress(text.encode("utf-8"), mtime=0))
    return text


async def report_sections(ticker: str, as_of: date, items: tuple[str, ...] = ("1", "1A", "7"),
                          with_proxy: bool = True) -> ReportSections:
    identity = await resolve_ticker(ticker)
    subs = await _submissions(identity["cik_padded"])
    cik = identity["cik"]
    filings = subs["filings"]
    k, p = select_documents(filings, as_of)
    since = as_of - timedelta(days=TEN_K_LOOKBACK_DAYS)
    read_older = k is None and bool(subs.get("older_files"))
    if read_older:
        older = await history.filing_history(identity["cik_padded"], since)
        merged = {f["accession"]: f for f in (*filings, *older.filings)}
        k, p = select_documents(list(merged.values()), as_of)
    if k is None:
        # la fenetre n'est nommee que si les pages anciennes ont ete relues
        window = f"between {since} and {as_of}" if read_older else f"on or before {as_of}"
        raise EdgarError(ErrorCode.NO_RESULTS,
                         f"{identity['ticker']}: no 10-K filed {window} "
                         "(10-K/A, 10-KT, 20-F and 40-F are not read).")
    ten_k = _doc(cik, k)
    k_text = await document_text(cik, ten_k)
    cuts = {item: sections.cut_item(k_text, item) for item in items}
    proxy, proxy_reason = None, None
    if with_proxy:
        if p is None:
            proxy_reason = "no_proxy_after_10k"
        else:
            proxy = _doc(cik, p)
            cuts["DEF14A"] = sections.whole_proxy(await document_text(cik, proxy))
    return ReportSections(ticker=identity["ticker"], cik=cik, company=identity.get("name"),
                          ten_k=ten_k, proxy=proxy, proxy_reason=proxy_reason, cuts=cuts)
