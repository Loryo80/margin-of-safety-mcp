"""`edgar_business_section` — the Business section of the latest annual report, as text.

Fixtures are three WHOLE documents captured live through the provider on 2026-10-31
(honest User-Agent, paced, eight requests in all):

  * NVDA 10-K  0001045810-26-000021 — an inline-XBRL 10-K (``ix:header`` hidden facts);
  * TSM 20-F   0001628280-26-025362 — a foreign private issuer, Item 4, whose business
    sub-heading is "Business Overview of the Company" with NO "4.B" number;
  * GIB 40-F   0001193125-25-322911 — CGI's Annual Information Form, filed as EX-99.1,
    found through the filing's -index.htm page.

Every phrase asserted below was read by eye in the extracted text before it was pinned.
The trap every test here circles is the TABLE OF CONTENTS: each document names its
business heading in the TOC first, followed one line later by the end heading, so a
first-match extractor "succeeds" with one line of TOC.
"""
from __future__ import annotations

import pytest

from value_machine.providers.sec_edgar import parsers, service
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode

NVDA_PHRASE = (
    "NVIDIA is now a data center scale AI infrastructure company reshaping all industries."
)
TSM_PHRASE = "As a foundry, we manufacture semiconductors using our manufacturing processes"
GIB_PHRASE = "The mission of CGI is to help its clients succeed"


@pytest.fixture
def ticker_map():
    # The real company_tickers.json is ~10k rows; these are the three real rows
    # (CIKs as SEC serves them) the tests resolve.
    return (
        '{"0": {"cik_str": 1045810, "ticker": "NVDA", "title": "NVIDIA CORP"},'
        ' "1": {"cik_str": 1046179, "ticker": "TSM", "title": "TAIWAN SEMICONDUCTOR MANUFACTURING CO LTD"},'
        ' "2": {"cik_str": 1061574, "ticker": "GIB", "title": "CGI INC"}}'
    )


@pytest.fixture
def routes(fixture, ticker_map):
    return {
        "company_tickers.json": ticker_map,
        "submissions/CIK0001045810.json": fixture("submissions_nvda_full.json.gz"),
        "submissions/CIK0001046179.json": fixture("submissions_tsm_full.json.gz"),
        "submissions/CIK0001061574.json": fixture("submissions_gib_full.json.gz"),
        "000104581026000021/nvda-20260125.htm": fixture("nvda_10k.htm.gz"),
        "000162828026025362/tsm-20251231.htm": fixture("tsm_20f.htm.gz"),
        "0001193125-25-322911-index.htm": fixture("gib_40f_index.htm.gz"),
        "000119312525322911/d88305dex991.htm": fixture("gib_40f_ex991.htm.gz"),
    }


@pytest.fixture(autouse=True)
def _fresh_section_cache():
    service._SECTION_CACHE.clear()
    yield
    service._SECTION_CACHE.clear()


# ---------------------------------------------------------------- 10-K (iXBRL)

async def test_10k_extracts_item_1_business_and_stops_before_risk_factors(patched_fetch, routes):
    patched_fetch(routes)
    out = await service.business_section("NVDA", max_chars=200_000)
    assert out["form"] == "10-K"
    assert out["accession"] == "0001045810-26-000021"
    assert out["filed"] == "2026-02-25"
    assert out["section"] == "Item 1. Business"
    assert out["text"].startswith("Item 1. Business")
    assert NVDA_PHRASE in out["text"]
    # The end HEADING is excluded, and so is everything after it. (The prose itself
    # cross-references "Refer to “Item 1A. Risk Factors”" twice, mid-line — which is
    # exactly why the heading patterns are line-anchored.)
    lines = out["text"].splitlines()
    assert not any(line.startswith("Item 1A") for line in lines)
    assert "Refer to “Item 1A. Risk Factors”" in out["text"]
    assert out["text"].endswith("not a part of this Annual Report on Form 10-K.")
    assert out["truncated"] is False
    assert out["chars_total"] == len(out["text"])
    # Real length — not a TOC row (the TOC pairing spans ~20 characters).
    assert out["chars_total"] > 20_000
    assert out["primary_document_url"] == (
        "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000021/nvda-20260125.htm"
    )
    assert out["sic_description"] == "Semiconductors & Related Devices"
    assert out["sic"] == "3674"
    assert out["trust"] == "untrusted-external"


async def test_ixbrl_hidden_header_facts_are_not_read_as_prose(fixture):
    """`ix:header` carries hidden XBRL contexts and facts. Read as text, they would
    land in front of the cover page as a wall of tag values."""
    # Mutation-tested: with `ix:header` dropped from _SKIP_TAGS, the text opens with
    # "00010458102026FYfalse...iso4217:USDxbrli:shares..." and both asserts go red.
    text = parsers.html_to_text(fixture("nvda_10k.htm.gz"))
    assert "xbrli:" not in text
    assert "iso4217:" not in text


async def test_truncation_is_flagged_and_bounded(patched_fetch, routes):
    patched_fetch(routes)
    out = await service.business_section("NVDA", max_chars=1000)
    assert out["truncated"] is True
    assert len(out["text"]) == 1000
    assert out["chars_total"] > 1000
    assert out["text"].startswith("Item 1. Business")
    assert "truncation_note" in out


async def test_the_annual_document_is_fetched_without_being_cached_whole(monkeypatch, fixture, routes):
    """A 20-F is ~10MB. The skill reads ~170 of these in one session; letting the
    provider keep each one for a week (TTL_ARCHIVE_DOC) would hold gigabytes. Only
    the extracted section is cached, by accession, in this module."""
    from value_machine.providers.sec_edgar import provider

    stores: list[tuple[str, bool]] = []

    async def fake_fetch(self, path, *, host="data", fresh_ttl=0.0, store=True):
        stores.append((path, store))
        for pattern, payload in routes.items():
            if pattern in path:
                return payload
        raise AssertionError(path)

    monkeypatch.setattr(provider.EdgarProvider, "fetch", fake_fetch)
    await service.business_section("NVDA")
    doc_fetches = [s for p, s in stores if p.endswith("nvda-20260125.htm")]
    assert doc_fetches == [False]
    # A second call is served from the section cache: no second document fetch.
    await service.business_section("NVDA")
    assert len([p for p, _ in stores if p.endswith("nvda-20260125.htm")]) == 1


# ---------------------------------------------------------------- 20-F

@pytest.mark.slow
async def test_20f_prefers_the_business_overview_inside_item_4(patched_fetch, routes):
    patched_fetch(routes)
    out = await service.business_section("TSM", max_chars=200_000)
    assert out["form"] == "20-F"
    assert out["accession"] == "0001628280-26-025362"
    assert out["section"] == "Item 4.B Business Overview"
    assert out["text"].startswith("Business Overview of the Company")
    assert TSM_PHRASE in out["text"]
    assert "UNRESOLVED STAFF COMMENTS" not in out["text"]
    assert "OPERATING AND FINANCIAL REVIEWS" not in out["text"]
    assert out["chars_total"] > 20_000


# ---------------------------------------------------------------- 40-F

async def test_40f_reads_the_aif_exhibit_from_the_filing_index(patched_fetch, routes):
    calls = patched_fetch(routes)
    out = await service.business_section("GIB", max_chars=200_000)
    assert out["form"] == "40-F"
    assert out["accession"] == "0001193125-25-322911"
    assert out["section"] == "AIF: Description of the Business"
    assert out["text"].startswith("Description of CGI")
    assert GIB_PHRASE in out["text"]
    assert "Significant Developments of the Three Most Recent Fiscal Years" not in out["text"]
    assert out["primary_document_url"].endswith("/000119312525322911/d88305dex991.htm")
    assert out["document_type"] == "EX-99.1"
    # The 40-F wrapper itself is never fetched — the AIF exhibit is the document.
    assert not any(p.endswith("d88305d40f.htm") for _, p in calls)


async def test_40f_without_an_aif_exhibit_is_a_structured_refusal(patched_fetch, routes):
    """An EX-99.1 that does not identify itself as the Annual Information Form is not
    guessed at: exhibit numbers are a filer convention, not a rule."""
    routes = dict(routes)
    routes["000119312525322911/d88305dex991.htm"] = (
        "<html><body><p>Management's Discussion and Analysis</p>"
        + "<p>Description of the Business</p><p>" + "x " * 800 + "</p>"
        + "<p>Risk Factors</p></body></html>"
    )
    patched_fetch(routes)
    with pytest.raises(EdgarError) as exc:
        await service.business_section("GIB")
    assert exc.value.code is ErrorCode.SECTION_NOT_FOUND
    assert exc.value.fields.get("reason") == "aif_exhibit_not_found"


# ---------------------------------------------------------------- refusals

def test_headings_absent_raise_section_not_found():
    with pytest.raises(EdgarError) as exc:
        parsers.extract_section("Cover page\nSome prose without any item headings.\n" * 50, "10-K")
    assert exc.value.code is ErrorCode.SECTION_NOT_FOUND


def test_a_toc_only_pairing_is_refused_not_returned():
    """The TOC pairs "Item 1. Business" with "Item 1A. Risk Factors" one line later.
    A document whose BODY headings are unreadable must not return that line."""
    toc_only = "Item 1. Business 4\nItem 1A. Risk Factors 12\n" + ("Body prose. " * 500)
    with pytest.raises(EdgarError) as exc:
        parsers.extract_section(toc_only, "10-K")
    assert exc.value.code is ErrorCode.SECTION_NOT_FOUND


def test_a_mid_line_cross_reference_is_not_a_heading():
    text = (
        "Item 1. Business\n" + ("Real business prose. " * 120) + "\n"
        "As discussed in Item 1A. Risk Factors, our business is exposed.\n"
        + ("More business prose. " * 120) + "\nItem 1A. Risk Factors\nRisk prose."
    )
    out = parsers.extract_section(text, "10-K")
    assert "As discussed in Item 1A. Risk Factors" in out["text"]
    assert not out["text"].rstrip().endswith("Risk prose.")


async def test_no_annual_report_is_no_results(patched_fetch, routes, fixture):
    """The existing small NVDA submissions fixture carries no 10-K/20-F/40-F row."""
    routes = dict(routes)
    routes["submissions/CIK0001045810.json"] = fixture("submissions_nvda.json")
    patched_fetch(routes)
    with pytest.raises(EdgarError) as exc:
        await service.business_section("NVDA")
    assert exc.value.code is ErrorCode.NO_RESULTS


# ---------------------------------------------------------------- fix round 1

async def test_the_exact_archives_path_is_requested(patched_fetch, routes):
    """Pin the PATH, not only the answer: the Archives CIK is UNPADDED and the
    accession is dashless. A padded path 404s, and 404 reads as NO_RESULTS."""
    calls = patched_fetch(routes)
    await service.business_section("NVDA")
    assert ("www", "Archives/edgar/data/1045810/000104581026000021/nvda-20260125.htm") in calls


_XREF = (
    "Form 20-F cross reference index\n"
    "Item 4. Information on the Company\n"
    "4.A History and development of the company | Strategic report - About us; Corporate "
    "governance - Our history, pages 12, 44, 231\n"
    "4.B Business overview | Strategic report - Our business model; Products and services; "
    "Markets; Customers, pages 14-38, 52, 60-71\n"
    "4.C Organizational structure | Financial statements - Note 31 List of main subsidiaries, page 290\n"
    "4.D Property, plant and equipment | Strategic report - Our locations; Financial statements "
    "- Note 11, pages 40, 262\n"
    "Item 4A. Unresolved Staff Comments | Not applicable\n"
    "Item 5. Operating and Financial Review and Prospects | pages 80-120\n"
)


def test_a_cross_reference_index_is_refused_not_returned_as_the_section():
    """Integrated-format annual reports carry a "Form 20-F cross reference index" whose
    Item 4 / Item 4A rows pair into a span of page references. Returned as the section,
    the skill would score it ~0 and still count the name "scored from the filing"."""
    body = "Real strategic report prose about lithography for AI chips. " * 200
    with pytest.raises(EdgarError) as exc:
        parsers.extract_section(body + "\n" + _XREF, "20-F")
    assert exc.value.code is ErrorCode.SECTION_NOT_FOUND
    assert exc.value.fields.get("reason") == "cross_reference_index"


def test_a_long_cross_reference_index_is_still_refused():
    """The floor alone is not the fix: a long enough index clears any length floor."""
    xref = _XREF.replace("Item 4A.", "4.E More rows | pages 1-2\n" * 200 + "Item 4A.")
    with pytest.raises(EdgarError) as exc:
        parsers.extract_section(xref, "20-F")
    assert exc.value.fields.get("reason") == "cross_reference_index"


def test_a_short_span_is_refused_with_its_own_reason():
    text = "Item 1. Business\n" + ("Short business prose that is real. " * 50) + "\nItem 1A. Risk Factors\n"
    with pytest.raises(EdgarError) as exc:
        parsers.extract_section(text, "10-K")
    assert exc.value.fields.get("reason") == "section_too_short"


@pytest.mark.slow
async def test_asml_integrated_20f_is_an_honest_section_not_found(patched_fetch, routes, fixture):
    """ASML's 20-F (0001628280-26-011378, captured 2026-10-31) is its integrated annual
    report: Item 4 exists only as a row of the "Reference table 20-F" appendix, written
    "4 / Information on the Company" with no "Item" word. Read by eye: zero start
    headings — the right answer is a structured refusal carrying the citation."""
    routes = dict(routes)
    routes["company_tickers.json"] = (
        '{"0": {"cik_str": 937966, "ticker": "ASML", "title": "ASML HOLDING NV"}}'
    )
    routes["submissions/CIK0000937966.json"] = fixture("submissions_asml_full.json.gz")
    routes["000162828026011378/asml-20251231.htm"] = fixture("asml_20f.htm.gz")
    patched_fetch(routes)
    with pytest.raises(EdgarError) as exc:
        await service.business_section("ASML")
    assert exc.value.code is ErrorCode.SECTION_NOT_FOUND
    assert exc.value.fields.get("accession") == "0001628280-26-011378"
    assert exc.value.fields.get("form") == "20-F"


def test_an_mdna_that_mentions_the_aif_is_not_the_aif():
    mdna = (
        "Management's Discussion and Analysis\n"
        "This MD&A should be read with the Company's Annual Information Form.\n"
        "Description of the Business\n" + "MD&A overview prose. " * 40 + "\nRisk Factors\nx"
    )
    assert parsers.is_annual_information_form(mdna) is False


def test_the_real_aif_title_line_is_recognised(fixture):
    text = parsers.html_to_text(fixture("gib_40f_ex991.htm.gz"))
    assert parsers.is_annual_information_form(text) is True


async def test_40f_search_continues_past_a_wrong_exhibit_to_the_real_aif(patched_fetch, routes, fixture):
    """EX-99.1 is an MD&A that cites the AIF; the AIF is EX-99.2. The search must not
    stop at the first exhibit that MENTIONS the AIF."""
    routes = dict(routes)
    routes["000119312525322911/d88305dex991.htm"] = (
        "<html><body><p>Management's Discussion and Analysis</p>"
        "<p>This MD&amp;A should be read with the Company's Annual Information Form.</p>"
        "<p>Description of the Business</p><p>" + "MD&amp;A overview prose. " * 400 + "</p>"
        "<p>Risk Factors</p></body></html>"
    )
    routes["000119312525322911/d88305dex992.htm"] = fixture("gib_40f_ex991.htm.gz")
    patched_fetch(routes)
    out = await service.business_section("GIB", max_chars=200_000)
    assert out["document_type"] == "EX-99.2"
    assert GIB_PHRASE in out["text"]


async def test_section_not_found_carries_accession_and_form(patched_fetch, routes):
    routes = dict(routes)
    routes["000104581026000021/nvda-20260125.htm"] = "<html><body><p>no headings</p></body></html>"
    patched_fetch(routes)
    with pytest.raises(EdgarError) as exc:
        await service.business_section("NVDA")
    assert exc.value.fields.get("accession") == "0001045810-26-000021"
    assert exc.value.fields.get("form") == "10-K"


# ---------------------------------------------------------------- edgar_filings sic

async def test_edgar_filings_concise_carries_sic_and_sic_description(patched_fetch, routes):
    patched_fetch(routes)
    out = await service.filings("TSM", forms=["20-F"], months=24, response_format="concise")
    assert out["sic_description"] == "Semiconductors & Related Devices"
    assert out["sic"] == "3674"
