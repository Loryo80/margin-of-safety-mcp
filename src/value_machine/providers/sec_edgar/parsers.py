"""Defensive XML/JSON -> dict. Raise :data:`ErrorCode.PARSE_FAILED` on structural
surprises; never silently return empty.

**The line between "structure missing" and "content empty" is drawn deliberately,
and it is the most important thing in this module.** A silent empty list is the
single most dangerous value this package can return: "this insider bought nothing"
and "we could not read the filing" are opposite facts that look identical once a
reader sees ``[]``, and the reader will confidently report the first. So:

  * a missing or unexpected ROOT element, or a filing whose identity fields are
    absent, RAISES — the document is not what we think it is;
  * a well-formed document that genuinely contains zero rows RETURNS an empty
    collection, and the caller reports the count explicitly.

Two SEC-specific traps are handled here rather than in the service layer, because
they are properties of the DOCUMENT FORMAT and a caller cannot be expected to know
them:

**1. Namespaces are not stable across filers.** 13F information tables are
namespaced and different filing agents use different prefixes (``ns1:``, ``n1:``,
none at all); Form 4 ownership documents are usually unnamespaced but not always.
Every lookup here therefore matches on the LOCAL name via :func:`_local`. Matching
on a hardcoded prefix works against whichever filer you tested and fails silently
against the next one — returning, of course, an empty list.

**2. 13F dollar values changed units.** For filings made before 2023-01-03 the
``value`` column is in THOUSANDS of dollars; from that date it is whole dollars
(the Form 13F amendments adopted in 2022). A parser that ignores this reports a
$400M position as $400,000 — a number that is wrong by 1000x, entirely plausible,
and would never raise. This module deliberately returns the RAW value and leaves
the units conversion to :mod:`.service`, which knows the filing date; see
``_THIRTEEN_F_WHOLE_DOLLARS_FROM`` (and ``_thirteen_f_unit``: some filers kept thousands after 2023, REGISTER S38.1). Splitting it that way keeps the parser dumb, but
the trap is documented in both places because getting it wrong is invisible.
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from html.parser import HTMLParser
from typing import Any
from xml.etree import ElementTree

from .errors import EdgarError, ErrorCode

# Form 4 transaction codes, with the distinction that actually matters to a reader.
# An open-market PURCHASE (P) is the signal every "insider buying" headline claims to
# describe; an option EXERCISE (M) or a tax-withholding disposal (F) is compensation
# machinery that a summarized feed routinely reports as a "buy" or a "sell". Keeping
# the code on every row is the main reason to read Form 4 rather than a scrape of it.
TRANSACTION_CODES: dict[str, str] = {
    "P": "open-market or private purchase",
    "S": "open-market or private sale",
    "A": "grant, award or other acquisition from the issuer",
    "D": "disposition to the issuer",
    "F": "shares withheld to satisfy tax on vesting",
    "M": "exercise or conversion of a derivative security",
    "C": "conversion of a derivative security",
    "E": "expiration of a short derivative position",
    "H": "expiration (or cancellation) of a long derivative position",
    "G": "bona fide gift",
    "I": "discretionary transaction",
    "J": "other (explained in a footnote)",
    "K": "equity swap or similar instrument",
    "L": "small acquisition",
    "U": "disposition pursuant to a tender of shares",
    "V": "transaction voluntarily reported earlier than required",
    "W": "acquisition or disposition by will or the laws of descent",
    "X": "exercise of an in-the-money or at-the-money derivative security",
    "Z": "deposit into or withdrawal from a voting trust",
}

# The subset a reader should treat as a genuine directional signal. Everything else
# is compensation plumbing or an administrative event. Exposed so the service layer
# and its consumers share one definition rather than each inventing their own.
OPEN_MARKET_CODES = frozenset({"P", "S"})


def _local(tag: str) -> str:
    """Strip any XML namespace, returning the bare local name.

    ``{http://www.sec.gov/edgar/document/thirteenf/informationtable}infoTable``
    becomes ``infoTable``. See this module's header for why prefix-based matching is
    a silent-failure generator on SEC documents.
    """
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _iter_named(node: ElementTree.Element, name: str) -> Iterator[ElementTree.Element]:
    """Yield every descendant whose LOCAL name is ``name`` (at any depth)."""
    for child in node.iter():
        if _local(child.tag) == name:
            yield child


def _first(node: ElementTree.Element | None, *path: str) -> ElementTree.Element | None:
    """Walk ``path`` by local name, one level at a time, returning the first match.

    Level-by-level rather than "first descendant with this name" on purpose: a Form 4
    ``value`` element appears inside a dozen different parents, and a depth-first
    search for it would happily return the wrong one.
    """
    current = node
    for name in path:
        if current is None:
            return None
        current = next(
            (c for c in current if _local(c.tag) == name), None
        )
    return current


def _text(node: ElementTree.Element | None, *path: str) -> str | None:
    """Text of the element at ``path``, stripped; ``None`` if absent or blank."""
    found = _first(node, *path) if path else node
    if found is None or found.text is None:
        return None
    text = found.text.strip()
    return text or None


def _value_text(node: ElementTree.Element | None, *path: str) -> str | None:
    """Text of ``path``, transparently unwrapping SEC's ``<value>`` indirection.

    Ownership documents wrap almost every leaf as ``<transactionShares><value>100
    </value></transactionShares>`` — but NOT all of them, and not consistently across
    filing agents. Trying ``<value>`` first and falling back to the element's own text
    handles both without the caller having to know which shape a given filer used.
    """
    found = _first(node, *path) if path else node
    if found is None:
        return None
    inner = _text(found, "value")
    return inner if inner is not None else _text(found)


def _to_float(raw: str | None) -> float | None:
    """Parse a numeric leaf, tolerating the comma-grouped and parenthesised-negative
    forms filing agents emit. Returns ``None`` rather than raising: a single
    unparseable number must degrade to "unknown" on that field, never take down the
    whole filing."""
    if raw is None:
        return None
    cleaned = raw.replace(",", "").replace("$", "").strip()
    negative = cleaned.startswith("(") and cleaned.endswith(")")
    if negative:
        cleaned = cleaned[1:-1]
    try:
        parsed = float(cleaned)
    except ValueError:
        return None
    return -parsed if negative else parsed


def _to_int(raw: str | None) -> int | None:
    parsed = _to_float(raw)
    return None if parsed is None else int(parsed)


def _root(xml_text: str, expected: Iterable[str], what: str) -> ElementTree.Element:
    """Parse ``xml_text`` and assert the root's local name is one of ``expected``.

    This is the structural check the module header promises. SEC serves a human-
    readable HTML error page with HTTP 200 in some failure modes, so "it parsed" is
    not evidence it is the document we asked for.
    """
    try:
        root = ElementTree.fromstring(xml_text)
    except ElementTree.ParseError as exc:
        raise EdgarError(
            ErrorCode.PARSE_FAILED,
            f"{what}: the document is not well-formed XML ({exc}). SEC sometimes "
            "serves an HTML notice with HTTP 200, so this usually means the "
            "requested document is not where we looked.",
        ) from exc
    name = _local(root.tag)
    if name not in set(expected):
        raise EdgarError(
            ErrorCode.PARSE_FAILED,
            f"{what}: expected a <{'|'.join(sorted(expected))}> root element, got "
            f"<{name}>. The document format has changed or the wrong file was fetched.",
        )
    return root


# ---------------------------------------------------------------------------------
# company_tickers.json  ->  {TICKER: {"cik": int, "name": str}}
# ---------------------------------------------------------------------------------

def parse_ticker_map(payload: str) -> dict[str, dict[str, Any]]:
    """Parse SEC's ticker->CIK index.

    The file is a JSON OBJECT keyed by a meaningless row ordinal, not an array —
    ``{"0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."}, ...}`` —
    so it must be read by ``.values()``. Indexing it as a list yields nothing and
    raises nothing.
    """
    try:
        raw = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise EdgarError(
            ErrorCode.PARSE_FAILED, f"SEC ticker map is not valid JSON: {exc}"
        ) from exc
    if not isinstance(raw, dict):
        raise EdgarError(
            ErrorCode.PARSE_FAILED,
            f"SEC ticker map should be a JSON object keyed by row ordinal, got "
            f"{type(raw).__name__}.",
        )

    mapping: dict[str, dict[str, Any]] = {}
    for row in raw.values():
        if not isinstance(row, dict):
            continue
        ticker = str(row.get("ticker", "")).strip().upper()
        cik = row.get("cik_str")
        if not ticker or cik is None:
            continue
        mapping[ticker] = {"cik": int(cik), "name": str(row.get("title", "")).strip()}

    if not mapping:
        # Structural, not empty-content: SEC's map always has thousands of rows, so
        # zero means the shape changed under us.
        raise EdgarError(
            ErrorCode.PARSE_FAILED,
            "SEC ticker map parsed to zero entries. The file always contains "
            "thousands of issuers, so this is a format change, not an empty result.",
        )
    return mapping


# ---------------------------------------------------------------------------------
# submissions/CIK##########.json  ->  a flat list of filing dicts
# ---------------------------------------------------------------------------------

def _filing_rows(recent: dict[str, Any], *, where: str) -> list[dict[str, Any]]:
    """Zip SEC's column-wise filing arrays back into rows (lengths checked)."""
    columns = [
        "accessionNumber", "filingDate", "reportDate", "form",
        "primaryDocument", "primaryDocDescription", "items", "size",
    ]
    present = {c: recent.get(c) for c in columns if isinstance(recent.get(c), list)}
    if "accessionNumber" not in present or "form" not in present:
        # Nothing usable without these two: the accession is the document's address
        # and the form is what makes a row selectable.
        raise EdgarError(
            ErrorCode.PARSE_FAILED,
            f"{where} has no `accessionNumber`/`form` arrays; the submissions "
            "format has changed.",
        )

    count = len(present["accessionNumber"])
    ragged = {k: len(v) for k, v in present.items() if len(v) != count}
    if ragged:
        raise EdgarError(
            ErrorCode.PARSE_FAILED,
            f"{where} columns disagree on length (accessionNumber={count}, "
            f"{ragged}). Zipping ragged columns would silently mis-pair filings with "
            "their dates, so this refuses rather than guessing.",
        )

    filings: list[dict[str, Any]] = []
    for i in range(count):
        def col(name: str) -> Any:
            values = present.get(name)
            return values[i] if values is not None else None

        filings.append({
            "accession": col("accessionNumber"),
            "form": col("form"),
            "filing_date": col("filingDate"),
            "report_date": col("reportDate") or None,
            "primary_document": col("primaryDocument"),
            "description": col("primaryDocDescription") or None,
            # 8-K item codes, e.g. "2.02,9.01" — the difference between an earnings
            # release and a CEO departure, free, without reading the document.
            "items": col("items") or None,
            "size_bytes": col("size"),
        })

    return filings


def parse_submissions(payload: str) -> dict[str, Any]:
    """Parse a company's submissions index into identity + a flat filing list.

    SEC stores ``filings.recent`` COLUMN-WISE: a dict of equal-length parallel
    arrays, not a list of records. Zipping them back into rows is this function's
    entire job, and the equal-length assumption is checked rather than trusted —
    a short column would otherwise silently truncate every filing after it.
    """
    try:
        raw = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise EdgarError(
            ErrorCode.PARSE_FAILED, f"Submissions JSON is not valid JSON: {exc}"
        ) from exc
    if not isinstance(raw, dict) or "cik" not in raw:
        raise EdgarError(
            ErrorCode.PARSE_FAILED,
            "Submissions JSON is missing its `cik` field — this is not a submissions "
            "document.",
        )

    recent = (raw.get("filings") or {}).get("recent") or {}
    if not isinstance(recent, dict):
        raise EdgarError(
            ErrorCode.PARSE_FAILED,
            f"filings.recent should be an object of parallel arrays, got "
            f"{type(recent).__name__}.",
        )

    filings = _filing_rows(recent, where="filings.recent")

    return {
        "cik": int(raw["cik"]),
        "name": raw.get("name"),
        "tickers": raw.get("tickers") or [],
        # SEC's Standard Industrial Classification — the regulator's own industry
        # label, a sanity check against a vendor's sector tag. Kept as SEC serves it
        # (a string, e.g. "3674"); an empty string is normalised to None.
        "sic": (str(raw["sic"]) if raw.get("sic") not in (None, "") else None),
        "sic_description": raw.get("sicDescription") or None,
        # Listing venues as SEC serves them (one per ticker, so duplicates are possible),
        # and the fiscal year end as SEC's MMDD string ("1231", "0131"); absent -> None.
        "exchanges": list(raw.get("exchanges") or []),
        "fiscal_year_end": raw.get("fiscalYearEnd") or None,
        "filings": filings,
        # `filings.files` holds OLDER filings in separate paginated documents. We do
        # not fetch them, and we say so rather than letting the caller assume the
        # recent window is the whole history.
        "older_filings_available": bool((raw.get("filings") or {}).get("files")),
        # The paginated older documents themselves: name + declared count + date range,
        # so a caller that needs a complete history can fetch and verify each page.
        # Kept as served; validated by history.filing_history, the only reader.
        "older_files": (raw.get("filings") or {}).get("files") or [],
    }


def parse_older_files(files: Any) -> list[dict[str, Any]]:
    if not isinstance(files, list):
        raise EdgarError(ErrorCode.PARSE_FAILED, "filings.files should be a list.")
    out = []
    for f in files:
        try:
            out.append({"name": str(f["name"]), "filing_count": int(f["filingCount"]),
                        "filing_from": str(f["filingFrom"]), "filing_to": str(f["filingTo"])})
        except (KeyError, TypeError, ValueError) as exc:
            raise EdgarError(
                ErrorCode.PARSE_FAILED, f"filings.files entry is malformed ({exc!r}): {f!r}"
            ) from exc
    return out


def parse_submissions_page(payload: str, *, expected_count: int) -> list[dict[str, Any]]:
    """Parse one OLDER submissions page (``CIK##########-submissions-NNN.json``).

    The page is the same column-wise arrays as ``filings.recent``, at top level. Its row
    count must equal the ``filingCount`` the index declared: a short page would make an
    absence of filings look like a clean history.
    """
    try:
        raw = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise EdgarError(ErrorCode.PARSE_FAILED, f"Submissions page is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise EdgarError(ErrorCode.PARSE_FAILED, "Submissions page should be an object of parallel arrays.")
    rows = _filing_rows(raw, where="submissions page")
    if len(rows) != expected_count:
        raise EdgarError(
            ErrorCode.PARSE_FAILED,
            f"Submissions page holds {len(rows)} filings, the index declared {expected_count}.",
        )
    return rows


# ---------------------------------------------------------------------------------
# Form 3/4/5 ownership document XML
# ---------------------------------------------------------------------------------

def _owner_role(owner: ElementTree.Element) -> dict[str, Any]:
    rel = _first(owner, "reportingOwnerRelationship")
    def flag(name: str) -> bool:
        raw = _value_text(rel, name) if rel is not None else None
        return str(raw).strip() in {"1", "true", "True"}
    return {
        "name": _value_text(_first(owner, "reportingOwnerId"), "rptOwnerName"),
        "cik": _value_text(_first(owner, "reportingOwnerId"), "rptOwnerCik"),
        "is_director": flag("isDirector"),
        "is_officer": flag("isOfficer"),
        "is_ten_percent_owner": flag("isTenPercentOwner"),
        "officer_title": _value_text(rel, "officerTitle") if rel is not None else None,
    }


def _transaction(node: ElementTree.Element, *, derivative: bool) -> dict[str, Any]:
    coding = _first(node, "transactionCoding")
    amounts = _first(node, "transactionAmounts")
    post = _first(node, "postTransactionAmounts")

    code = _value_text(coding, "transactionCode") if coding is not None else None
    shares = _to_float(_value_text(amounts, "transactionShares") if amounts is not None else None)
    price = _to_float(
        _value_text(amounts, "transactionPricePerShare") if amounts is not None else None
    )
    acquired_disposed = (
        _value_text(amounts, "transactionAcquiredDisposedCode") if amounts is not None else None
    )

    return {
        "security": _value_text(node, "securityTitle"),
        "date": _value_text(node, "transactionDate"),
        "code": code,
        "code_meaning": TRANSACTION_CODES.get(code or "", "unrecognized transaction code"),
        # A/D is the direction as FILED. Never infer direction from the code alone —
        # `M` (option exercise) acquires shares while its paired `F` or `S` disposes
        # of them, and a reader who assumes "M means bought" double-counts.
        "acquired_or_disposed": acquired_disposed,
        "shares": shares,
        "price_per_share": price,
        # Only meaningful when both legs are present; a grant (A) has no price, and
        # multiplying by a None price to get 0 would understate the row silently.
        "value_usd": round(shares * price, 2) if (shares is not None and price) else None,
        "shares_owned_after": _to_float(
            _value_text(post, "sharesOwnedFollowingTransaction") if post is not None else None
        ),
        "is_derivative": derivative,
        "is_open_market": code in OPEN_MARKET_CODES,
        # The HOLDING LINE this row moves. One owner can report several (direct, by trust, by
        # LLC...), each with its own "owned after"; a fraction sold is only meaningful per line.
        **_ownership_nature(node),
        # Footnote ids referenced anywhere in the row (resolved to a 10b5-1 flag by the caller).
        "_footnote_ids": sorted({c.get("id") for c in _iter_named(node, "footnoteId") if c.get("id")}),
    }


def _ownership_nature(node: ElementTree.Element) -> dict[str, Any]:
    nature = _first(node, "ownershipNature")
    return {
        "direct_or_indirect": _value_text(nature, "directOrIndirectOwnership") if nature is not None else None,
        "nature_of_ownership": _value_text(nature, "natureOfOwnership") if nature is not None else None,
    }


_PLAN = re.compile(r"10b5\s*-\s*1", re.IGNORECASE)
# A negation earlier in the SAME clause ("not made pursuant to", "No Rule 10b5-1 plan", "None of
# these sales ... under") turns a mention into a denial (review M1, 2026-11-10).
_NEGATION = re.compile(r"\b(?:not|no|none|never|neither|nor)\b|n't\b", re.IGNORECASE)


def _plan_mentions(text: str) -> tuple[bool, bool]:
    """(affirmed, denied): whether the footnote names a 10b5-1 plan in a clause with no
    negation before the mention, and whether it names one in a negated clause."""
    affirmed = denied = False
    for m in _PLAN.finditer(text or ""):
        clause = re.split(r"[.;:]\s", text[:m.start()])[-1]
        if _NEGATION.search(clause):
            denied = True
        else:
            affirmed = True
    return affirmed, denied


def _holding(node: ElementTree.Element, *, derivative: bool) -> dict[str, Any]:
    post = _first(node, "postTransactionAmounts")
    return {
        "security": _value_text(node, "securityTitle"),
        "shares_owned": _to_float(
            _value_text(post, "sharesOwnedFollowingTransaction") if post is not None else None),
        **_ownership_nature(node),
        "is_derivative": derivative,
    }


def parse_ownership_document(xml_text: str) -> dict[str, Any]:
    """Parse a Form 3/4/5 ownership XML document.

    Returns issuer, every reporting owner with their role, and every transaction on
    BOTH the non-derivative and derivative tables — each carrying its raw transaction
    code. Derivative rows are kept rather than dropped: an option exercise followed by
    a same-day sale is one economic event across two tables, and reading only the
    non-derivative half shows the sale without its cause.
    """
    root = _root(xml_text, {"ownershipDocument"}, "Form 3/4/5 ownership document")

    issuer = _first(root, "issuer")
    if issuer is None:
        raise EdgarError(
            ErrorCode.PARSE_FAILED,
            "Ownership document has no <issuer> element — required on every Form "
            "3/4/5, so this document is not what it claims to be.",
        )

    owners = [_owner_role(o) for o in root if _local(o.tag) == "reportingOwner"]

    transactions: list[dict[str, Any]] = []
    holdings: list[dict[str, Any]] = []
    # Exact local names per table, NOT a suffix match. `nonDerivativeTransaction`
    # ends with `...DerivativeTransaction` too, so a suffix test either double-counts
    # across tables or — as the first cut of this did — silently matches nothing
    # because of the leading letter's case. Both failures return an empty list.
    for table, element, derivative in (
        ("nonDerivativeTable", "nonDerivativeTransaction", False),
        ("derivativeTable", "derivativeTransaction", True),
    ):
        section = _first(root, table)
        if section is None:
            continue
        for node in section:
            if _local(node.tag) == element:
                transactions.append(_transaction(node, derivative=derivative))
            elif _local(node.tag) in ("nonDerivativeHolding", "derivativeHolding"):
                holdings.append(_holding(node, derivative=derivative))

    # Rule 10b5-1 (a sale scheduled in advance by a written plan, not a decision taken now).
    # A row is planned when a footnote it references names the rule. The form-level checkbox
    # (aff10b5One, schema X0508+) only says "at least one row is"; when no footnote says which,
    # every row of the form is read as planned. Absent checkbox = unknown (None), not "no".
    raw_aff = _text(root, "aff10b5One")
    aff = None if raw_aff is None else raw_aff in {"1", "true", "True"}
    notes = {n.get("id"): "".join(n.itertext()) for n in _iter_named(root, "footnote") if n.get("id")}
    mentions = {i: _plan_mentions(text) for i, text in notes.items()}
    planned_ids = {i for i, (yes, _) in mentions.items() if yes}
    # a row whose own footnote DENIES a plan is unplanned even under the form-level checkbox
    denied_ids = {i for i, (yes, no) in mentions.items() if no and not yes}
    by_footnote = [bool(planned_ids.intersection(t["_footnote_ids"])) for t in transactions]
    for t, flagged in zip(transactions, by_footnote):
        denied = bool(denied_ids.intersection(t["_footnote_ids"]))
        t["is_10b5_1_plan"] = flagged or (bool(aff) and not any(by_footnote) and not denied)
        del t["_footnote_ids"]

    return {
        "form_type": _value_text(root, "documentType"),
        "period_of_report": _value_text(root, "periodOfReport"),
        "issuer_name": _value_text(issuer, "issuerName"),
        "issuer_ticker": _value_text(issuer, "issuerTradingSymbol"),
        "issuer_cik": _value_text(issuer, "issuerCik"),
        "owners": owners,
        # An empty list here is CONTENT, not structure: a Form 3 is holdings-only and
        # legitimately reports no transactions. The caller surfaces the count.
        "transactions": transactions,
        "holdings": holdings,
        "aff_10b5_1": aff,
    }


# ---------------------------------------------------------------------------------
# 13F-HR cover page XML (primary_doc.xml)
# ---------------------------------------------------------------------------------

def parse_13f_cover(xml_text: str) -> dict[str, Any]:
    """Read the three cover-page fields that say what a 13F filing DOES to its quarter.

    A 13F-HR/A either RESTATES the quarter (its table replaces the original's) or adds
    NEW HOLDINGS (its rows are added to the original's). Only the cover page says
    which; the form type alone does not. ``amendment_type`` is returned as filed
    (``"RESTATEMENT"``, ``"NEW HOLDINGS"``) or ``None`` when absent — the caller
    decides what an amendment without a type means, this parser does not guess.
    """
    root = _root(xml_text, {"edgarSubmission"}, "13F cover page")
    cover = _first(root, "formData", "coverPage")
    raw_flag = (_text(cover, "isAmendment") or "").lower()
    amendment_type = _text(cover, "amendmentInfo", "amendmentType")
    return {
        "is_amendment": raw_flag in {"true", "1", "y", "yes"},
        "amendment_type": amendment_type.upper() if amendment_type else None,
        "report_type": _text(cover, "reportType"),
    }


# ---------------------------------------------------------------------------------
# 13F-HR information table XML
# ---------------------------------------------------------------------------------

def parse_information_table(xml_text: str) -> list[dict[str, Any]]:
    """Parse a 13F-HR information table into one row per reported position.

    ``value_raw`` is returned VERBATIM and is deliberately not converted here: its
    units depend on the FILING DATE, which this document does not contain. See the
    module header and ``service._thirteen_f_value_usd``. Returning a field named
    ``value_raw`` rather than ``value_usd`` is the point — a name that promises
    dollars while holding thousands is exactly how the 1000x error ships.
    """
    root = _root(
        xml_text,
        # Filers submit either the bare table or one wrapped in an XML declaration
        # with a different root; both local names are seen in practice.
        {"informationTable", "informationtable"},
        "13F information table",
    )

    rows: list[dict[str, Any]] = []
    for node in _iter_named(root, "infoTable"):
        shares_node = _first(node, "shrsOrPrnAmt")
        voting = _first(node, "votingAuthority")
        rows.append({
            "issuer": _text(node, "nameOfIssuer"),
            "class": _text(node, "titleOfClass"),
            # CUSIP is the join key across quarters — an issuer's NAME is spelled
            # inconsistently between filings ("ALPHABET INC" / "Alphabet Inc.") and
            # comparing on it manufactures phantom adds and exits every quarter.
            "cusip": (_text(node, "cusip") or "").upper() or None,
            "value_raw": _to_int(_text(node, "value")),
            "shares": _to_int(_text(shares_node, "sshPrnamt") if shares_node is not None else None),
            "shares_type": _text(shares_node, "sshPrnamtType") if shares_node is not None else None,
            "put_call": _text(node, "putCall"),
            "investment_discretion": _text(node, "investmentDiscretion"),
            "voting_sole": _to_int(_text(voting, "Sole") if voting is not None else None),
        })

    if not rows:
        raise EdgarError(
            ErrorCode.PARSE_FAILED,
            "13F information table parsed to zero positions. A 13F-HR with no "
            "holdings is not a real filing (a fund with nothing to report files a "
            "13F-NT instead), so this is a format problem rather than an empty book.",
        )
    return rows


# ---------------------------------------------------------------------------------
# XBRL companyconcept  ->  a dated series of as-reported values
# ---------------------------------------------------------------------------------

def parse_company_concept(payload: str) -> dict[str, Any]:
    """Parse an XBRL company-concept document into a dated series.

    Every observation keeps the ``form`` and ``filed`` date that reported it, which is
    the entire reason to read XBRL rather than a vendor's normalized fundamentals:
    you can tell an original 10-Q figure from a later restatement of the same period,
    and see which filing to go read.
    """
    try:
        raw = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise EdgarError(
            ErrorCode.PARSE_FAILED, f"XBRL concept is not valid JSON: {exc}"
        ) from exc
    if not isinstance(raw, dict) or "units" not in raw:
        raise EdgarError(
            ErrorCode.PARSE_FAILED,
            "XBRL concept document has no `units` object — not a companyconcept "
            "response.",
        )

    units = raw.get("units") or {}
    if not isinstance(units, dict):
        raise EdgarError(
            ErrorCode.PARSE_FAILED,
            f"XBRL `units` should be an object keyed by unit, got {type(units).__name__}.",
        )

    observations: list[dict[str, Any]] = []
    for unit, entries in units.items():
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict) or "val" not in entry:
                continue
            observations.append({
                "unit": unit,
                "value": entry.get("val"),
                "period_start": entry.get("start"),
                "period_end": entry.get("end"),
                "fiscal_year": entry.get("fy"),
                "fiscal_period": entry.get("fp"),
                "form": entry.get("form"),
                "filed": entry.get("filed"),
                "accession": entry.get("accn"),
            })

    observations.sort(key=lambda o: (o.get("period_end") or "", o.get("filed") or ""))
    return {
        "cik": raw.get("cik"),
        "taxonomy": raw.get("taxonomy"),
        "tag": raw.get("tag"),
        "label": raw.get("label"),
        "description": raw.get("description"),
        "units": sorted(units) if isinstance(units, dict) else [],
        "observations": observations,
    }


# ---------------------------------------------------------------------------------
# Annual-report HTML (10-K / 20-F / 40-F exhibit)  ->  plain text  ->  one section
# ---------------------------------------------------------------------------------
#
# stdlib `html.parser`, deliberately, for the reason the XML half of this module uses
# `xml.etree`: the job is "find two headings and keep the prose between them", which
# needs no DOM, and a C-extension parser would be a build dependency this server does
# not otherwise carry.
#
# **THE TABLE OF CONTENTS IS THE TRAP.** Every annual report names "Item 1. Business"
# at least twice — once in the TOC, once as the real heading — and the TOC occurrence
# comes FIRST, immediately followed by the TOC's "Item 1A. Risk Factors" line. A
# first-match extractor therefore returns one line of TOC and reports success. So the
# locator pairs every start heading with the first end heading after it and keeps the
# LONGEST span, and a span below `_MIN_SECTION_CHARS` is refused rather than returned.

_SKIP_TAGS = frozenset({"script", "style", "head", "title", "ix:header"})
# Tags that end a line. `td`/`th` deliberately do NOT: a TOC row is one `tr` whose
# cells read "Item 1." | "Business" | "4", and keeping it on ONE line is what lets the
# TOC row look like the short span it is instead of three unrelated fragments.
_BLOCK_TAGS = frozenset({
    "p", "div", "br", "tr", "li", "ul", "ol", "table", "section", "article",
    "h1", "h2", "h3", "h4", "h5", "h6", "hr", "blockquote", "dt", "dd", "center",
    "pre", "body",
})
_CELL_TAGS = frozenset({"td", "th"})


class _TextExtractor(HTMLParser):
    """HTML -> lines of text. Inline XBRL needs nothing special EXCEPT `ix:header`,
    whose hidden facts (`ix:hidden`, contexts, units) would otherwise be read as prose:
    every other `ix:*` tag wraps visible text and is transparent here."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")
        elif tag in _CELL_TAGS:
            self.parts.append(" ")

    def handle_startendtag(self, tag: str, attrs: Any) -> None:
        if tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")
        elif tag in _CELL_TAGS:
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        # A newline INSIDE a text node is source formatting, not a break: filing
        # agents hard-wrap their HTML mid-sentence. Only block tags end a line.
        if not self._skip_depth:
            self.parts.append(data.replace("\r", " ").replace("\n", " "))


_RUNNING_HEADER = re.compile(r"^(table\s+of\s+contents|index)$", re.IGNORECASE)


def html_to_text(html: str) -> str:
    """Render a filing's HTML as whitespace-normalised text, one block per line.

    Runs of whitespace (including the non-breaking spaces filing agents use for
    layout) collapse to one space inside a line; empty lines and the "Table of
    Contents" back-links most agents repeat on every page are dropped.
    """
    extractor = _TextExtractor()
    try:
        extractor.feed(html)
        extractor.close()
    except Exception as exc:
        raise EdgarError(
            ErrorCode.PARSE_FAILED, f"Filing HTML could not be parsed: {exc}"
        ) from exc
    lines = []
    for raw_line in "".join(extractor.parts).splitlines():
        line = " ".join(raw_line.split())  # str.split() also splits on \xa0
        if line and not _RUNNING_HEADER.match(line):
            lines.append(line)
    return "\n".join(lines)


_D = r"[.:\-–—]?"  # the punctuation filers put after an item number, or none

# Each form's (start, end) heading patterns, line-anchored. Anchoring is load-bearing:
# prose cross-references ("see Item 1A, Risk Factors") occur mid-line; headings do not.
SECTION_PATTERNS: dict[str, dict[str, Any]] = {
    "10-K": {
        "label": "Item 1. Business",
        "start": re.compile(
            rf"^items?\s*1\s*(?:and\s*2\s*)?{_D}\s*(?:description\s+of\s+)?business\b",
            re.IGNORECASE | re.MULTILINE,
        ),
        # 1A is the normal end; 1B/1C/2 cover smaller reporting companies, which may
        # omit Risk Factors. Each must be followed by its own title so a stray "Item 2"
        # line inside a table cannot end the section.
        "end": re.compile(
            rf"^item\s*(?:1a\s*{_D}\s*risk\s+factors|1b\s*{_D}\s*unresolved"
            rf"|1c\s*{_D}\s*cybersecurity|2\s*{_D}\s*properties)\b",
            re.IGNORECASE | re.MULTILINE,
        ),
    },
    "20-F": {
        "label": "Item 4. Information on the Company",
        "start": re.compile(
            rf"^item\s*4\s*{_D}\s*information\s+on\s+the\s+company\b", re.IGNORECASE | re.MULTILINE
        ),
        "end": re.compile(
            rf"^item\s*(?:4\s*a\s*{_D}\s*unresolved|5\s*{_D}\s*operating\s+and\s+financial)\b",
            re.IGNORECASE | re.MULTILINE,
        ),
        # Item 4 opens with corporate history; the sub-heading that holds the business
        # description is "4.B Business Overview" — or "B.", "4.2", or no number at all
        # ("Business Overview of the Company", TSM 2025), by filing agent. Searched
        # only INSIDE the paired Item 4 span, so the TOC's copy can never match.
        "prefer": (
            "Item 4.B Business Overview",
            re.compile(
                r"^(?:(?:item\s*)?(?:4\s*\.?\s*)?(?:b|2)\s*[.):\-–—]?\s*)?"
                r"business\s+overview\b",
                re.IGNORECASE | re.MULTILINE,
            ),
        ),
    },
    # A 40-F wraps the Canadian Annual Information Form, filed as an exhibit. An AIF
    # has no item numbers a filer must use, only headings it must cover, so both
    # patterns match a WHOLE LINE: "Dividends" or "Risk Factors" can open an ordinary
    # paragraph, and ending the section on a paragraph would truncate it silently.
    # The end is the first of the AIF's usual next sections after the start.
    "40-F": {
        "label": "AIF: Description of the Business",
        "start": re.compile(
            # The numbering prefix uses ` ?`, not `\s*`: `\s` crosses the newline, and
            # a TOC page number on the previous line would then become the match start.
            r"^(?:\d+(?:\.\d+)* ?[.:\-–—]? ?)?description\s+of\s+"
            r"(?:the\s+|our\s+|[\w.&\- ]{1,40}?[’']s\s+)?business$",
            re.IGNORECASE | re.MULTILINE,
        ),
        "end": re.compile(
            r"^(?:\d+(?:\.\d+)* ?[.:\-–—]? ?)?(?:risk\s+factors"
            r"|forward[\s-]+looking\s+(?:information|statements)\s+and\s+risks\s+and\s+uncertainties"
            r"|risks\s+and\s+uncertainties|significant\s+developments\b[^\n]*"
            r"|general\s+development\s+of\s+(?:the\s+)?business|dividends(?:\s+and\s+distributions)?"
            r"|(?:description\s+of\s+)?capital\s+structure|legal\s+proceedings[^\n]*)$",
            re.IGNORECASE | re.MULTILINE,
        ),
    },
}

# Below this the "section" is a TOC row, a cross-reference or a stub, not a business
# description. Refusing is the point: a few lines returned as success is the exact
# silent no-op this package exists to avoid. The three real sections pinned in the
# tests run 36k-52k characters; 3,000 is far below any of them and far above a
# 20-F cross-reference index (~500 characters of page references).
_MIN_SECTION_CHARS = 3000

# A line is PROSE when it is long and carries no page-reference / table furniture.
# Integrated-format annual reports (ASML, many UK/EU filers) satisfy Form 20-F through
# a "cross reference index" whose Item 4 row and Item 4A row pair into a span made
# entirely of locators ("4.B Business overview | ... pages 14-38"). The length floor
# alone cannot catch a long index, so the span's share of prose is checked too.
_PROSE_LINE_MIN = 80
_PAGE_REF = re.compile(r"\bpages?\s+\d|\||\.{4,}|…{2,}|^\d{1,4}$", re.IGNORECASE)
_MIN_PROSE_SHARE = 0.5


def _prose_share(span: str) -> float:
    lines = span.splitlines()
    total = sum(len(line) for line in lines)
    if not total:
        return 0.0
    prose = sum(
        len(line) for line in lines
        if len(line) >= _PROSE_LINE_MIN and not _PAGE_REF.search(line)
    )
    return prose / total


def extract_section(text: str, form: str) -> dict[str, Any]:
    """Locate the business section of an annual report's text.

    Returns ``{"section": label, "text": span}``. Raises SECTION_NOT_FOUND — with a
    ``reason`` of ``headings_not_found``, ``section_too_short`` or
    ``cross_reference_index`` — when no start/end pairing yields a span of real
    PROSE. Never the whole document, never an empty string, never an index of page
    numbers: each would read as a successful extraction.
    """
    spec = SECTION_PATTERNS.get(form)
    if spec is None:
        raise EdgarError(ErrorCode.INVALID_PARAMS, f"No section patterns for form {form!r}.")
    starts = [m.start() for m in spec["start"].finditer(text)]
    ends = [m.start() for m in spec["end"].finditer(text)]
    pairs: list[tuple[int, int]] = []
    for s in starts:
        e = next((e for e in ends if e > s), None)
        if e is not None:
            pairs.append((s, e))
    # Longest first: the real section is the long pairing; the TOC and an index are
    # short or not prose. The first pairing that passes BOTH tests wins.
    pairs.sort(key=lambda p: p[1] - p[0], reverse=True)
    reason = "headings_not_found"
    best: tuple[int, int] | None = None
    for s, e in pairs:
        span = text[s:e]
        if len(span) < _MIN_SECTION_CHARS:
            reason = "section_too_short" if reason == "headings_not_found" else reason
            continue
        if _prose_share(span) < _MIN_PROSE_SHARE:
            reason = "cross_reference_index"
            continue
        best = (s, e)
        break
    if best is None and reason == "section_too_short" and pairs:
        # A short pairing that is ALSO index-shaped is named for what it is.
        s, e = pairs[0]
        if _prose_share(text[s:e]) < _MIN_PROSE_SHARE:
            reason = "cross_reference_index"
    if best is None:
        raise EdgarError(
            ErrorCode.SECTION_NOT_FOUND,
            f"Could not locate the {spec['label']!r} section of this {form} "
            f"(reason: {reason}): {len(starts)} start heading(s) and {len(ends)} end "
            f"heading(s) matched, and no pairing spans at least {_MIN_SECTION_CHARS:,} "
            "characters of prose (a table-of-contents row or a cross-reference index "
            "of page numbers is not the section). Nothing was returned rather than a "
            "guess.",
            reason=reason,
            start_headings=len(starts),
            end_headings=len(ends),
        )
    start, end = best
    label = spec["label"]
    prefer = spec.get("prefer")
    if prefer is not None:
        sub = prefer[1].search(text, start, end)
        if (sub is not None and end - sub.start() >= _MIN_SECTION_CHARS
                and _prose_share(text[sub.start():end]) >= _MIN_PROSE_SHARE):
            label, start = prefer[0], sub.start()
    return {"section": label, "text": text[start:end].strip()}


# The AIF's own title line, near the top: optionally preceded by a fiscal year, and
# STARTING the line. An MD&A that "should be read with the Company's Annual
# Information Form" mentions the title mid-sentence and must not pass.
_AIF_TITLE = re.compile(r"^(?:\d{4}\s+)?annual\s+information\s+form\b", re.IGNORECASE)
_AIF_TITLE_WITHIN_LINES = 40


def is_annual_information_form(text: str) -> bool:
    """True when a 40-F exhibit's opening identifies itself as the AIF.

    Exhibit NUMBERS are a filer convention, not a rule — CGI files its AIF as
    EX-99.1, others put the MD&A or the financial statements there. So an exhibit is
    accepted only when one of its first lines BEGINS with the title. A mere mention
    is not enough: MD&A exhibits routinely cite the AIF in their opening paragraph.
    """
    head = text.splitlines()[:_AIF_TITLE_WITHIN_LINES]
    return any(_AIF_TITLE.match(line) for line in head)


def parse_filing_index(html: str) -> list[dict[str, Any]]:
    """Parse an EDGAR ``<accession>-index.htm`` page into its document rows.

    Each row: ``{"seq", "description", "document", "type", "path"}``. ``path`` is the
    Archives path with SEC's inline-XBRL viewer prefix (``/ix?doc=``) removed — the
    viewer is a JavaScript app, not the document.
    """
    rows: list[dict[str, Any]] = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html, flags=re.DOTALL | re.IGNORECASE):
        cells = [
            " ".join(re.sub(r"<[^>]+>", " ", c).replace("&nbsp;", " ").split())
            for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, flags=re.DOTALL | re.IGNORECASE)
        ]
        href = re.search(r'href="([^"]+)"', tr, flags=re.IGNORECASE)
        if len(cells) < 4 or href is None:
            continue
        path = href.group(1)
        if path.lower().startswith("/ix?doc="):
            path = path[len("/ix?doc="):]
        rows.append({
            "seq": cells[0],
            "description": cells[1] or None,
            "document": cells[2].split(" ")[0] if cells[2] else None,
            "type": cells[3],
            "path": path.lstrip("/"),
        })
    if not rows:
        raise EdgarError(
            ErrorCode.PARSE_FAILED,
            "Filing index page has no document table — not an EDGAR -index.htm page.",
        )
    return rows
