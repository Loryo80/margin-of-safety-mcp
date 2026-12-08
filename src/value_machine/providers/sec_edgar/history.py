"""Historique COMPLET des depots d'un emetteur depuis une date (value-machine).

La page "recent" des submissions SEC est tronquee (~1 000 depots ; Alphabet : seulement
depuis octobre 2023). Les depots plus anciens sont dans des pages paginees
(``filings.files``). Pour qu'une ABSENCE (ex. aucun 8-K item 4.01) soit un fait, il faut
lire toutes les pages qui recoupent la fenetre, et verifier que chacune contient
exactement le nombre de depots que l'index annonce.

``complete`` est vrai seulement si chaque page necessaire a ete lue et verifiee. Toute
erreur reseau ou de format remonte (EdgarError) : jamais un historique partiel presente
comme complet.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from value_machine.providers.sec_edgar import parsers, provider
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode


@dataclass(frozen=True)
class FilingHistory:
    cik_padded: str
    since: date
    filings: tuple[dict[str, Any], ...]     # depots dates >= since, plus recents d'abord
    complete: bool
    pages_read: tuple[str, ...]


def _check_dates(rows: list[dict[str, Any]], where: str) -> None:
    for r in rows:
        try:
            date.fromisoformat(str(r.get("filing_date")))
        except ValueError as exc:
            raise EdgarError(ErrorCode.PARSE_FAILED, f"{where}: filing_date invalide {r!r}") from exc


async def filing_history(cik_padded: str, since: date) -> FilingHistory:
    p = provider.get_provider()
    index = parsers.parse_submissions(await p.fetch(
        f"submissions/CIK{cik_padded}.json", host="data", fresh_ttl=provider.TTL_SUBMISSIONS,
    ))
    rows = list(index["filings"])
    _check_dates(rows, "filings.recent")
    pages_read = []
    for page in parsers.parse_older_files(index["older_files"]):
        if date.fromisoformat(page["filing_to"]) < since:
            continue                      # page entierement anterieure a la fenetre
        older = parsers.parse_submissions_page(
            await p.fetch(f"submissions/{page['name']}", host="data", fresh_ttl=provider.TTL_SUBMISSIONS),
            expected_count=page["filing_count"],
        )
        _check_dates(older, page["name"])
        rows.extend(older)
        pages_read.append(page["name"])

    seen: set[str] = set()
    kept = []
    for r in sorted(rows, key=lambda r: r["filing_date"], reverse=True):
        if r["accession"] in seen or date.fromisoformat(r["filing_date"]) < since:
            continue
        seen.add(r["accession"])
        kept.append(r)
    return FilingHistory(cik_padded, since, tuple(kept), True, tuple(pages_read))
