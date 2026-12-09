"""Outils texte du serveur MCP : vm_passages, vm_check_quote ; prompt buffett_review ; ressource vm://grid.

Hors ligne : ``report_text.report_sections`` est remplace par un faux qui note ses arguments et
rend un ``ReportSections`` fixe (coupe "1" de ~90 000 caracteres, coupe "7" avec une phrase
qui n'est qu'en "7", DEF 14A optionnel).
"""
from __future__ import annotations

import hashlib
from datetime import date

import pytest
from mcp import Client
from mcp_helpers import call, err_payload
from test_buffett_grid import GRID_SHA256

from value_machine.mcp.server import build_server
from value_machine.mcp.tools_text import (
    PAGE_BREAK_ZONE,
    PAGE_CHARS,
    SECTIONS,
    page_bounds,
)
from value_machine.providers.sec_edgar import report_text, sections
from value_machine.qual import quotes

TEN_K = report_text.SourceDoc(
    form="10-K", accession="0001652044-26-000002", filed=date(2026, 2, 4),
    primary_document="goog-20251231.htm",
    url="https://www.sec.gov/Archives/edgar/data/1652044/000165204426000002/goog-20251231.htm")
PROXY = report_text.SourceDoc(
    form="DEF 14A", accession="0001308179-26-000100", filed=date(2026, 4, 20),
    primary_document="def14a.htm",
    url="https://www.sec.gov/Archives/edgar/data/1652044/000130817926000100/def14a.htm")

_SENTENCE = "Our business model relies on advertising revenue earned across many markets. "
ITEM_1 = (_SENTENCE * 2000)[:90_000]           # 90 000 car. -> 3 pages de 40 000
ONLY_IN_7 = "Operating margin expanded because cloud infrastructure costs grew slower than revenue."
ITEM_7 = ("Management discussion of results for the fiscal year. " * 60) + ONLY_IN_7
PROXY_TEXT = "The compensation committee reviews executive pay against peer companies every year. " * 40


def _cut(section: str, text: str | None, reason: str | None = None) -> sections.Cut:
    return sections.Cut(section, f"label {section}", 0 if text else None,
                        len(text) if text else None, text, reason)


@pytest.fixture
def sections_seen(monkeypatch):
    """Faux ``report_sections`` ; rend la liste des appels (ticker, as_of, items, with_proxy)."""
    seen: list[tuple] = []
    cuts = {"1": _cut("1", ITEM_1), "1A": _cut("1A", None, "headings_not_found"),
            "7": _cut("7", ITEM_7), "DEF14A": _cut("DEF14A", PROXY_TEXT)}

    async def fake(ticker, as_of, items=("1", "1A", "7"), with_proxy=True):
        seen.append((ticker, as_of, tuple(items), with_proxy))
        chosen = {k: cuts[k] for k in items}
        if with_proxy:
            chosen["DEF14A"] = cuts["DEF14A"]
        return report_text.ReportSections(
            ticker=ticker.upper(), cik=1652044, company="Alphabet Inc.", ten_k=TEN_K,
            proxy=PROXY if with_proxy else None, proxy_reason=None, cuts=chosen)
    monkeypatch.setattr(report_text, "report_sections", fake)
    return seen


@pytest.fixture
def no_proxy(monkeypatch):
    async def fake(ticker, as_of, items=(), with_proxy=True):
        return report_text.ReportSections(
            ticker=ticker.upper(), cik=1652044, company="Alphabet Inc.", ten_k=TEN_K,
            proxy=None, proxy_reason="no_proxy_after_10k", cuts={})
    monkeypatch.setattr(report_text, "report_sections", fake)


def _code(r) -> str:
    assert r.is_error
    return err_payload(r)["error"]["code"]


_TEN_K_DOC = {"form": "10-K", "accession": "0001652044-26-000002", "filed": "2026-02-04",
              "url": TEN_K.url}


# ------------------------------------------------------------------ constantes

def test_sections_and_page_size():
    assert SECTIONS == {"1": "1", "1A": "1A", "7": "7", "proxy": "DEF14A"}
    assert PAGE_CHARS == 40_000


# ------------------------------------------------------------------ vm_passages

async def test_passages_pages(sections_seen):
    first = (await call("vm_passages", {"ticker": "googl", "section": "1",
                                        "as_of": "2026-06-30"})).structured_content
    assert first["ticker"] == "GOOGL" and first["section"] == "1"
    assert first["page"] == 1 and first["pages"] == 3
    assert first["text"] == ITEM_1[:len(first["text"])] and 39_200 <= len(first["text"]) <= 40_000
    assert first["trust"] == "untrusted-external"
    assert first["document"] == _TEN_K_DOC
    assert first.get("reason") is None
    last = (await call("vm_passages", {"ticker": "googl", "section": "1", "page": 3,
                                       "as_of": "2026-06-30"})).structured_content
    assert last["page"] == 3 and ITEM_1.endswith(last["text"])
    assert 9_000 < len(last["text"]) <= 12_000
    # Une seule section demandee, sans proxy, au as_of fourni.
    assert sections_seen[0] == ("googl", date(2026, 6, 30), ("1",), False)


async def test_passages_pages_rebuild_the_section(sections_seen):
    pages = [(await call("vm_passages", {"ticker": "GOOGL", "section": "1", "page": n}))
             .structured_content["text"] for n in (1, 2, 3)]
    assert "".join(pages) == ITEM_1


async def test_passages_default_as_of_is_today(sections_seen):
    await call("vm_passages", {"ticker": "GOOGL", "section": "7"})
    assert sections_seen == [("GOOGL", date.today(), ("7",), False)]


async def test_passages_page_out_of_range(sections_seen):
    s = (await call("vm_passages", {"ticker": "GOOGL", "section": "1", "page": 9})).structured_content
    assert s["text"] is None and s["reason"] == "page_out_of_range" and s["pages"] == 3
    assert s["page"] == 9 and s["document"] == _TEN_K_DOC


async def test_passages_missing_section(sections_seen):
    s = (await call("vm_passages", {"ticker": "GOOGL", "section": "1A"})).structured_content
    assert s["text"] is None and s["reason"] == "headings_not_found"
    assert s["pages"] is None
    assert s["document"] == _TEN_K_DOC and s["trust"] == "untrusted-external"


async def test_passages_proxy(sections_seen):
    s = (await call("vm_passages", {"ticker": "GOOGL", "section": "proxy"})).structured_content
    assert s["section"] == "proxy" and s["text"] == PROXY_TEXT and s["pages"] == 1
    assert s["document"] == {"form": "DEF 14A", "accession": PROXY.accession,
                             "filed": "2026-04-20", "url": PROXY.url}
    assert sections_seen == [("GOOGL", date.today(), (), True)]


async def test_passages_no_proxy_says_why(no_proxy):
    s = (await call("vm_passages", {"ticker": "GOOGL", "section": "proxy"})).structured_content
    assert s["text"] is None and s["reason"] == "no_proxy_after_10k" and s["document"] is None
    assert s["pages"] is None


@pytest.mark.parametrize("section", ["2", "DEF14A", "", "item 1"])
async def test_passages_unknown_section_is_invalid_params(sections_seen, section):
    r = await call("vm_passages", {"ticker": "GOOGL", "section": section})
    assert _code(r) == "INVALID_PARAMS" and sections_seen == []
    assert "1A" in err_payload(r)["error"]["message"]


@pytest.mark.parametrize("page", [0, -1])
async def test_passages_page_below_one_is_invalid_params(sections_seen, page):
    r = await call("vm_passages", {"ticker": "GOOGL", "section": "1", "page": page})
    assert _code(r) == "INVALID_PARAMS" and sections_seen == []


async def test_passages_bad_as_of_is_invalid_params(sections_seen):
    r = await call("vm_passages", {"ticker": "GOOGL", "section": "1", "as_of": "2026/06/30"})
    assert _code(r) == "INVALID_PARAMS" and sections_seen == []


# ------------------------------------------------------------------ vm_check_quote

_QUOTE_1 = "Our business model relies on advertising revenue earned across many markets."


async def test_check_quote_verified(sections_seen):
    s = (await call("vm_check_quote", {"ticker": "GOOGL", "section": "1",
                                       "quote": _QUOTE_1})).structured_content
    assert s["verified"] is True and s["reason"] is None
    assert s["section"] == "1" and s["document"] == _TEN_K_DOC


async def test_check_quote_normalizes_typography(sections_seen):
    # Casse, espaces multiples et saut de ligne : normalisation de qual.quotes.
    quote = "OPERATING  margin expanded because\ncloud infrastructure costs grew slower"
    s = (await call("vm_check_quote", {"ticker": "GOOGL", "section": "7",
                                       "quote": quote})).structured_content
    assert s["verified"] is True


async def test_check_quote_section_lock(sections_seen):
    s = (await call("vm_check_quote", {"ticker": "GOOGL", "section": "1",
                                       "quote": ONLY_IN_7})).structured_content
    assert s["verified"] is False and s["reason"] == quotes.NOT_FOUND
    assert sections_seen[-1][2:] == (("1",), False)      # seule la section demandee est lue


async def test_check_quote_too_short(sections_seen):
    s = (await call("vm_check_quote", {"ticker": "GOOGL", "section": "1",
                                       "quote": "advertising revenue"})).structured_content
    assert s["verified"] is False and s["reason"] == quotes.TOO_SHORT


async def test_check_quote_ellipsis(sections_seen):
    quote = "Our business model relies on advertising ... earned across many markets."
    s = (await call("vm_check_quote", {"ticker": "GOOGL", "section": "1",
                                       "quote": quote})).structured_content
    assert s["verified"] is False and s["reason"] == quotes.ELLIPSIS


async def test_check_quote_missing_section(sections_seen):
    s = (await call("vm_check_quote", {"ticker": "GOOGL", "section": "1A",
                                       "quote": _QUOTE_1})).structured_content
    assert s["verified"] is False and s["reason"] == "headings_not_found"


async def test_check_quote_unknown_section_is_invalid_params(sections_seen):
    r = await call("vm_check_quote", {"ticker": "GOOGL", "section": "8", "quote": _QUOTE_1})
    assert _code(r) == "INVALID_PARAMS" and sections_seen == []


async def test_check_quote_uses_qual_quotes(sections_seen, monkeypatch):
    # Garde unique (CLAUDE.md regle 3) : l'outil delegue a qual.quotes.check_quote.
    seen = []

    def fake(quote, haystack):
        seen.append((quote, haystack))
        return "sentinel_reason"
    monkeypatch.setattr(quotes, "check_quote", fake)
    s = (await call("vm_check_quote", {"ticker": "GOOGL", "section": "7",
                                       "quote": ONLY_IN_7})).structured_content
    assert s["reason"] == "sentinel_reason" and s["verified"] is False
    assert seen == [(quotes.normalize(ONLY_IN_7), quotes.normalize(ITEM_7))]


# Citation de 50 car. verbatim dans ITEM_1 ; 38 car. (6 mots) + 2 guillemets = 40 car.
_Q50 = _SENTENCE[:50]
_Q38 = _SENTENCE[:38]
assert len(_Q50) == 50 and len(_Q38) == 38 and len(_Q38.split()) == 6 and _Q38[-1] != " "


async def _verify(quote: str, section: str = "1") -> dict:
    return (await call("vm_check_quote", {"ticker": "GOOGL", "section": section,
                                          "quote": quote})).structured_content


@pytest.mark.parametrize("wrapped", [
    "“" + _Q50 + "”",            # guillemets typographiques
    '"' + _Q50 + '"',                      # guillemets droits
    "“" + _Q50,                       # un seul cote (ouvrant)
    _Q50 + "”",                       # un seul cote (fermant)
    " “ " + _Q50 + " ” ",        # espaces autour des guillemets
    "'" + _Q50 + "'",                      # paire simple qui encadre
    "‘" + _Q50 + "’",            # paire simple typographique
])
async def test_check_quote_strips_wrapping_quotes(sections_seen, wrapped):
    s = await _verify(wrapped)
    assert s["verified"] is True and s["reason"] is None


async def test_check_quote_minimum_applies_after_stripping(sections_seen):
    # 38 car. + 2 guillemets = 40 car. : le minimum se mesure APRES le retrait.
    s = await _verify('"' + _Q38 + '"')
    assert s["verified"] is False and s["reason"] == quotes.TOO_SHORT
    assert (await _verify(_Q38 + "ng"))["verified"] is True      # 40 car. sans guillemets


async def test_check_quote_single_apostrophe_is_kept(sections_seen, monkeypatch):
    # Une apostrophe d'un seul cote fait partie de la citation : elle n'est pas retiree.
    seen = []

    def fake(quote, haystack):
        seen.append(quote)
    monkeypatch.setattr(quotes, "check_quote", fake)
    await _verify("'" + _Q50)
    await _verify(_Q50 + "'")
    assert seen == ["'" + _Q50.casefold(), _Q50.casefold() + "'"]


async def test_check_quote_section_text_with_quotes(monkeypatch):
    text = 'The board said “we allocate capital with great discipline every year” today.'

    async def fake(ticker, as_of, items=("1",), with_proxy=False):
        return report_text.ReportSections(
            ticker=ticker.upper(), cik=1, company="X", ten_k=TEN_K, proxy=None,
            proxy_reason=None, cuts={"1": _cut("1", text)})
    monkeypatch.setattr(report_text, "report_sections", fake)
    inner = "we allocate capital with great discipline every year"
    assert (await _verify('"' + inner + '"'))["verified"] is True
    assert (await _verify("“" + inner + "”"))["verified"] is True


# ------------------------------------------------------------------ prompt et ressource

async def test_buffett_review_prompt_order():
    async with Client(build_server()) as c:
        r = await c.get_prompt("buffett_review", {"ticker": "GOOGL"})
    text = r.messages[0].content.text
    assert "GOOGL" in text and "no buy/sell recommendation" in text.lower()
    assert "vm://grid" in text
    order = ["vm_company", "vm_financials", "vm_valuation", "vm_passages", "vm_check_quote"]
    positions = [text.index(name) for name in order]
    assert positions == sorted(positions)
    for section in ('"1"', '"1A"', '"7"'):
        assert section in text


async def test_grid_resource_matches_frozen_file():
    async with Client(build_server()) as c:
        text = (await c.read_resource("vm://grid")).contents[0].text
    raw = text.replace("\r\n", "\n").encode("utf-8")
    assert hashlib.sha256(raw).hexdigest() == GRID_SHA256


def test_grid_text_prefers_packaged_copy(monkeypatch, tmp_path):
    from value_machine.mcp import prompts
    packaged = tmp_path / "buffett_grid.md"
    packaged.write_text("packaged grid", encoding="utf-8")
    monkeypatch.setattr(prompts, "_packaged_grid", lambda: packaged)
    assert prompts.grid_text() == "packaged grid"


def test_grid_text_falls_back_to_source_checkout(monkeypatch, tmp_path):
    from value_machine.mcp import prompts
    monkeypatch.setattr(prompts, "_packaged_grid", lambda: tmp_path / "absent.md")
    text = prompts.grid_text().replace("\r\n", "\n").encode("utf-8")
    assert hashlib.sha256(text).hexdigest() == GRID_SHA256


# ------------------------------------------------------------------ page_bounds

def _pieces(text: str) -> list[str]:
    return [text[a:b] for a, b in page_bounds(text)]


def test_page_bounds_cut_on_whitespace_and_rebuild_text():
    pieces = _pieces(ITEM_1)
    assert "".join(pieces) == ITEM_1 and len(pieces) >= 3
    for piece in pieces[:-1]:
        assert piece[-1].isspace()                       # jamais au milieu d'un mot
        assert PAGE_CHARS * (1 - PAGE_BREAK_ZONE) <= len(piece) <= PAGE_CHARS


def test_page_bounds_without_whitespace_hard_cuts():
    assert page_bounds("x" * 90_000) == [(0, 40_000), (40_000, 80_000), (80_000, 90_000)]


def test_page_bounds_whitespace_before_the_zone_is_ignored():
    text = "a" * 100 + " " + "b" * 50_000
    assert page_bounds(text) == [(0, 40_000), (40_000, 50_101)]


def test_page_bounds_length_boundaries():
    assert len(page_bounds("x" * 40_000)) == 1
    assert len(page_bounds("x" * 40_001)) == 2
    assert page_bounds("") == [(0, 0)]


@pytest.mark.parametrize(("given", "canonical"), [
    ("1a", "1A"), (" 1A ", "1A"), ("PROXY", "proxy"), ("Proxy", "proxy"), ("1", "1")])
async def test_section_is_read_without_case_or_edge_spaces(sections_seen, given, canonical):
    s = (await call("vm_passages", {"ticker": "GOOGL", "section": given})).structured_content
    assert s["section"] == canonical
    c = (await call("vm_check_quote", {"ticker": "GOOGL", "section": given,
                                       "quote": "x" * 5})).structured_content
    assert c["section"] == canonical


async def test_section_8_stays_invalid(sections_seen):
    r = await call("vm_passages", {"ticker": "GOOGL", "section": "8"})
    assert _code(r) == "INVALID_PARAMS"
