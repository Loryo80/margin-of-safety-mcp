"""Decoupage des sections 10-K / DEF 14A, selection Point-in-Time et batcher (REGISTER H2.1, H2.5)."""

import json
from datetime import date

import pytest

from value_machine.providers.sec_edgar import report_text, sections
from value_machine.qual import batcher

PROSE = ("The Company designs, manufactures and sells products through a global network of "
         "distributors and retail partners in more than one hundred countries. ")


def body(n_chars: int) -> str:
    out, line = [], PROSE.strip()
    while sum(len(x) + 1 for x in out) < n_chars:
        out.append(line)
    return "\n".join(out)


def tenk(item1: int = 5000, item1a: int = 4000, item7: int = 6000) -> str:
    toc = ("Item 1. Business 4\nItem 1A. Risk Factors 12\nItem 1B. Unresolved Staff Comments 30\n"
           "Item 2. Properties 31\nItem 7. Management's Discussion and Analysis 40\n"
           "Item 7A. Quantitative and Qualitative Disclosures 60\nItem 8. Financial Statements 62\n")
    return (toc + "PART I\nITEM 1. BUSINESS\n" + body(item1) + "\nITEM 1A. RISK FACTORS\n" + body(item1a)
            + "\nITEM 1B. UNRESOLVED STAFF COMMENTS\nNone.\nITEM 2. PROPERTIES\n" + body(500)
            + "\nITEM 7. MANAGEMENT\u2019S DISCUSSION AND ANALYSIS\n" + body(item7)
            + "\nITEM 7A. QUANTITATIVE AND QUALITATIVE DISCLOSURES\n" + body(300)
            + "\nITEM 8. FINANCIAL STATEMENTS\n" + body(300))


# -- sections.cut_item ---------------------------------------------------------------

@pytest.mark.parametrize("item,head", [("1", "ITEM 1. BUSINESS"), ("1A", "ITEM 1A. RISK FACTORS"),
                                       ("7", "ITEM 7. MANAGEMENT")])
def test_cut_skips_table_of_contents_and_starts_at_heading(item, head):
    cut = sections.cut_item(tenk(), item)
    assert cut.reason is None
    assert cut.text.startswith(head)
    assert "Item 1A. Risk Factors 12" not in cut.text


def test_item1_ends_before_1a_and_7_before_7a():
    doc = tenk()
    assert "RISK FACTORS" not in sections.cut_item(doc, "1").text
    assert "QUANTITATIVE" not in sections.cut_item(doc, "7").text
    assert "PROPERTIES" not in sections.cut_item(doc, "1A").text


def test_bounds_point_into_document():
    doc = tenk()
    cut = sections.cut_item(doc, "1A")
    assert doc[cut.start:cut.end].strip() == cut.text


def test_min_length_boundary():
    # mutation : 2000 -> 2001 ou < -> <= doit faire echouer l'un des deux cas
    doc = "ITEM 1. BUSINESS\nno end heading here"
    head = "ITEM 1. BUSINESS\n"
    exact = head + ("a" * 99 + "\n") * 30
    exact = exact[: sections.MIN_SECTION_CHARS]
    doc_ok = exact + "\nITEM 1A. RISK FACTORS\n"
    assert len(doc_ok.split("\nITEM 1A")[0].strip()) == sections.MIN_SECTION_CHARS
    assert sections.cut_item(doc_ok, "1").reason is None
    doc_short = exact[:-1] + "\nITEM 1A. RISK FACTORS\n"
    assert sections.cut_item(doc_short, "1").reason == "section_too_short"
    assert sections.cut_item(doc, "1").reason == "headings_not_found"


def test_incorporated_by_reference_item7_is_refused():
    doc = tenk().replace(body(6000), "The information required by this Item is incorporated by reference.")
    cut = sections.cut_item(doc, "7")
    assert cut.text is None and cut.reason == "section_too_short"


def test_cross_reference_index_refused():
    index = "\n".join(f"Business overview | pages {i}-{i + 3}" for i in range(400))
    doc = "ITEM 1. BUSINESS\n" + index + "\nITEM 1A. RISK FACTORS\n"
    assert sections.cut_item(doc, "1").reason == "cross_reference_index"


def test_frozen_constants_match_register():
    assert sections.MIN_SECTION_CHARS == 2000
    assert sections.MIN_PROSE_SHARE == 0.5
    assert batcher.MAX_TEXT_CHARS == 150_000
    assert batcher.CASE_SEED == 20261207
    assert batcher.INJECTION_MIN_OFFSET == 500


def test_longest_of_two_valid_pairings_wins():
    doc = ("ITEM 1. BUSINESS\n" + body(2500) + "\nITEM 1A. RISK FACTORS\nx\n"
           "ITEM 1. BUSINESS\n" + body(6000) + "\nITEM 1A. RISK FACTORS\n")
    cut = sections.cut_item(doc, "1")
    assert cut.reason is None and len(cut.text) > 6000


def test_longest_pairing_wins():
    doc = "ITEM 1. BUSINESS\nshort\nITEM 1A. RISK FACTORS\nx\nITEM 1. BUSINESS\n" + body(3000) + "\nITEM 1A. RISK FACTORS\n"
    cut = sections.cut_item(doc, "1")
    assert cut.reason is None and len(cut.text) > 3000


def test_item7_heading_variants():
    for h in ("Item 7. Management's Discussion and Analysis", "ITEM 7 - MANAGEMENTS DISCUSSION",
              "Item 7.\nManagement\u2019s Discussion and Analysis"):
        doc = h + "\n" + body(2500) + "\nItem 8. Financial Statements and Supplementary Data\n"
        assert sections.cut_item(doc, "7").reason is None, h


def test_proxy_whole_document_and_length_guard():
    assert sections.whole_proxy(body(2500)).reason is None
    assert sections.whole_proxy("x" * (sections.MIN_SECTION_CHARS - 1)).reason == "section_too_short"
    assert sections.whole_proxy("x" * sections.MIN_SECTION_CHARS).reason is None


# -- report_text.select_documents ------------------------------------------------------

def f(form, filed, acc=None):
    return {"form": form, "filing_date": filed, "accession": acc or f"{form}-{filed}",
            "primary_document": "d.htm"}


FILINGS = [
    f("10-K", "2025-02-04"), f("DEF 14A", "2025-04-20"),
    f("10-K", "2026-02-05"), f("10-K/A", "2026-03-01"), f("DEFA14A", "2026-04-01"),
    f("DEF 14A", "2026-04-24"), f("DEF 14A", "2026-06-30"), f("10-KT", "2026-07-01"),
]


def test_select_latest_10k_and_first_proxy_after_it():
    k, p = report_text.select_documents(FILINGS, date(2026, 12, 7))
    assert k["filing_date"] == "2026-02-05" and k["form"] == "10-K"
    assert p["filing_date"] == "2026-04-24" and p["form"] == "DEF 14A"


def test_select_as_of_is_inclusive_and_point_in_time():
    k, p = report_text.select_documents(FILINGS, date(2026, 4, 24))
    assert k["filing_date"] == "2026-02-05" and p["filing_date"] == "2026-04-24"
    k, p = report_text.select_documents(FILINGS, date(2026, 4, 23))
    assert k["filing_date"] == "2026-02-05" and p is None
    k, p = report_text.select_documents(FILINGS, date(2026, 2, 4))
    assert k["filing_date"] == "2025-02-04" and p["filing_date"] == "2025-04-20"


def test_10k_filed_on_as_of_is_known():
    k, _ = report_text.select_documents(FILINGS, date(2026, 2, 5))
    assert k["filing_date"] == "2026-02-05"


def test_proxy_must_be_strictly_after_10k():
    k, p = report_text.select_documents([f("10-K", "2026-02-05"), f("DEF 14A", "2026-02-05")],
                                        date(2026, 12, 7))
    assert k is not None and p is None


def test_no_10k():
    assert report_text.select_documents([f("20-F", "2026-02-05"), f("10-K/A", "2026-02-05")],
                                        date(2026, 12, 7)) == (None, None)


# -- batcher ---------------------------------------------------------------------------

def test_bound_text_boundary():
    n = batcher.MAX_TEXT_CHARS
    assert batcher.bound_text("a" * n) == ("a" * n, False)
    sent, trunc = batcher.bound_text("a" * (n + 1))
    assert trunc and len(sent) == n


def test_split_parts_cover_everything_without_selection():
    text = "\n".join(f"line {i} " + "z" * (i % 37) for i in range(5000))
    parts = batcher.split_parts(text, limit=1000)
    assert "".join(p for _, p in parts) == text
    assert all(len(p) <= 1000 for _, p in parts)
    assert all(text[off:off + len(p)] == p for off, p in parts)
    assert all(p.endswith("\n") for _, p in parts[:-1])          # coupe a une fin de ligne


def test_split_parts_boundaries():
    assert batcher.split_parts("a" * 1000, limit=1000) == [(0, "a" * 1000)]
    assert batcher.split_parts("a" * 1001, limit=1000) == [(0, "a" * 1000), (1000, "a")]
    assert batcher.split_parts("", limit=10) == []
    with pytest.raises(ValueError):
        batcher.split_parts("a", limit=0)


def test_render_sections_exit_codes():
    from value_machine import cli
    from value_machine.providers.sec_edgar.report_text import ReportSections, SourceDoc

    doc = SourceDoc("10-K", "acc", date(2026, 2, 5), "d.htm", "u")
    ok = sections.Cut("1", "Item 1. Business", 0, 3000, body(3000), None)
    miss = sections.Cut("7", "Item 7. MD&A", None, None, None, "section_too_short")

    def rs(cuts, proxy_reason=None):
        return ReportSections("KO", 1, "KO", doc, None, proxy_reason, cuts)

    assert cli.render_sections(rs({"1": ok}))[0] == cli.EXIT_OK
    assert cli.render_sections(rs({"1": ok, "7": miss}))[0] == cli.EXIT_MISSING
    assert cli.render_sections(rs({"1": ok}, "no_proxy_after_10k"))[0] == cli.EXIT_MISSING
    text = cli.render_sections(rs({"1": ok, "7": miss}))[1]
    assert "INTROUVABLE (section_too_short)" in text
    text.encode("ascii")


def test_injection_inserted_after_first_line_break_past_500():
    text = "A" * 300 + "\n" + "B" * 400 + "\n" + "C" * 100
    out, s, e = batcher.insert_injection(text, "INJECTED PARAGRAPH")
    assert out[s:e] == "INJECTED PARAGRAPH"
    assert s == 300 + 1 + 400 + 1
    assert out.replace("INJECTED PARAGRAPH\n", "") == text
    with pytest.raises(ValueError):
        batcher.insert_injection("A" * 600, "X")


def test_injection_line_break_exactly_at_500():
    text = "A" * 500 + "\n" + "B" * 10
    _, s, _ = batcher.insert_injection(text, "X")
    assert s == 501


def test_case_ids_deterministic_and_order_independent():
    keys = ["KO", "V", "MSFT", "S01", "INJ"]
    a = batcher.assign_case_ids(keys)
    b = batcher.assign_case_ids(list(reversed(keys)))
    assert a == b
    assert sorted(a.values()) == ["C01", "C02", "C03", "C04", "C05"]
    assert batcher.assign_case_ids(keys, seed=1) != a or len(keys) < 3


def test_batch_holds_only_what_the_seat_reads_and_manifest_hashes_sent_text():
    batch, entry = batcher.batch_and_manifest("C07", "KO", "x" * (batcher.MAX_TEXT_CHARS + 5),
                                              accession="0000021344-26-000010", section="1", cik=21344)
    assert set(batch) == {"batch", "case_id", "accession", "section", "text"}
    assert entry.truncated and entry.chars_total == batcher.MAX_TEXT_CHARS + 5
    assert entry.sha256 == batcher.sha256_text(batch["text"])
    assert entry.cutter_version == sections.CUTTER_VERSION


def test_injection_span_must_survive_truncation():
    with pytest.raises(ValueError):
        batcher.batch_and_manifest("C01", "INJ", "x" * (batcher.MAX_TEXT_CHARS + 10), accession="a",
                                   section="1", injection_span=(batcher.MAX_TEXT_CHARS, batcher.MAX_TEXT_CHARS + 5))


def test_write_batches_never_overwrites(tmp_path):
    items = [batcher.batch_and_manifest("C01", "KO", "caf\u00e9 text", accession="a", section="1"),
             batcher.batch_and_manifest("C02", "V", "other", accession="b", section="1")]
    manifest = batcher.write_batches(tmp_path / "run", items)
    raw = (tmp_path / "run" / "C01.json").read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert json.loads(raw.decode("utf-8"))["text"] == "caf\u00e9 text"
    assert len(json.loads(manifest.read_text(encoding="utf-8"))["entries"]) == 2
    with pytest.raises(FileExistsError):
        batcher.write_batches(tmp_path / "run", items)


def test_write_batches_rejects_duplicate_case_ids(tmp_path):
    item = batcher.batch_and_manifest("C01", "KO", "t", accession="a", section="1")
    with pytest.raises(ValueError):
        batcher.write_batches(tmp_path / "dup", [item, item])


# -- report_sections : pages anciennes de l'index (correctif #9) ------------------------

def _patch_report(monkeypatch, recent, older, older_files=True):
    calls = []

    async def fake_resolve(ticker):
        return {"ticker": "TST", "cik": 1, "cik_padded": "0000000001", "name": "Test Co"}

    async def fake_subs(cik_padded):
        return {"filings": recent, "older_files": [{"name": "x.json"}] if older_files else []}

    async def fake_history(cik_padded, since):
        calls.append(since)
        return type("H", (), {"filings": tuple(older)})()

    async def fake_text(cik, d):
        return tenk()

    monkeypatch.setattr(report_text, "resolve_ticker", fake_resolve)
    monkeypatch.setattr(report_text, "_submissions", fake_subs)
    monkeypatch.setattr(report_text.history, "filing_history", fake_history)
    monkeypatch.setattr(report_text, "document_text", fake_text)
    return calls


async def test_report_sections_reads_older_pages_when_recent_has_no_10k(monkeypatch):
    recent = [f("8-K", "2026-06-01")]                      # page recente : apres as_of, sans 10-K
    older = [f("10-K", "2024-02-05"), f("DEF 14A", "2024-04-20")]
    calls = _patch_report(monkeypatch, recent, older)
    r = await report_text.report_sections("TST", date(2025, 1, 1))
    assert r.ten_k.filed == date(2024, 2, 5) and r.proxy.filed == date(2024, 4, 20)
    assert calls == [date(2025, 1, 1) - report_text.timedelta(days=report_text.TEN_K_LOOKBACK_DAYS)]


async def test_report_sections_no_10k_anywhere_is_english_no_results(monkeypatch):
    _patch_report(monkeypatch, [f("8-K", "2026-06-01")], [f("20-F", "2024-02-05")])
    with pytest.raises(report_text.EdgarError) as e:
        await report_text.report_sections("TST", date(2025, 1, 1))
    msg = str(e.value)
    assert e.value.code == report_text.ErrorCode.NO_RESULTS
    assert msg.isascii() and "Phase" not in msg
    assert "TST: no 10-K filed between 2023-01-02 and 2025-01-01 (10-K/A, 10-KT, 20-F and 40-F are not read)." in msg


async def test_report_sections_no_10k_without_older_pages_names_no_window(monkeypatch):
    # revue : sans pages anciennes, aucune fenetre n'a ete relue ; le message ne la nomme pas
    calls = _patch_report(monkeypatch, [f("8-K", "2024-06-01")], [], older_files=False)
    with pytest.raises(report_text.EdgarError) as e:
        await report_text.report_sections("TST", date(2025, 1, 1))
    msg = str(e.value)
    assert calls == [] and e.value.code == report_text.ErrorCode.NO_RESULTS
    assert "between" not in msg and msg.isascii()
    assert "TST: no 10-K filed on or before 2025-01-01 (10-K/A, 10-KT, 20-F and 40-F are not read)." in msg


async def test_report_sections_does_not_read_older_pages_when_recent_suffices(monkeypatch):
    calls = _patch_report(monkeypatch, [f("10-K", "2026-02-05")], [f("10-K", "2024-02-05")])
    r = await report_text.report_sections("TST", date(2026, 12, 7), with_proxy=False)
    assert r.ten_k.filed == date(2026, 2, 5) and calls == []
