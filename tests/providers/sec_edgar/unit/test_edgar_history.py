"""history.filing_history : historique complet (pages d'archives lues et verifiees)."""
from __future__ import annotations

import asyncio
import json
from datetime import date

import pytest

from value_machine.providers.sec_edgar import history
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode

CIK = "0000000042"


def cols(rows):
    return {"accessionNumber": [r[0] for r in rows], "filingDate": [r[1] for r in rows],
            "form": [r[2] for r in rows], "items": [r[3] for r in rows]}


def index(recent, files):
    return json.dumps({"cik": 42, "name": "X", "filings": {"recent": cols(recent), "files": files}})


RECENT = [("a3", "2024-05-01", "8-K", "2.02"), ("a2", "2023-11-01", "10-K", "")]
OLD = [("a1", "2021-03-01", "8-K", "4.01"), ("a0", "2016-01-10", "8-K", "4.02")]
FILE = {"name": f"CIK{CIK}-submissions-001.json", "filingCount": 2,
        "filingFrom": "2016-01-10", "filingTo": "2021-03-01"}


def run(since):
    return asyncio.run(history.filing_history(CIK, since))


def test_older_pages_are_read_when_they_overlap_the_window(patched_fetch):
    calls = patched_fetch({f"CIK{CIK}.json": index(RECENT, [FILE]), "submissions-001": json.dumps(cols(OLD))})
    h = run(date(2017, 1, 1))
    assert [f["accession"] for f in h.filings] == ["a3", "a2", "a1"]        # a0 avant la fenetre
    assert h.complete and h.pages_read == (FILE["name"],)
    assert ("data", f"submissions/{FILE['name']}") in calls


def test_pages_entirely_before_the_window_are_not_fetched(patched_fetch):
    calls = patched_fetch({f"CIK{CIK}.json": index(RECENT, [FILE])})
    h = run(date(2021, 3, 2))
    assert [f["accession"] for f in h.filings] == ["a3", "a2"]
    assert h.pages_read == () and len(calls) == 1


def test_window_start_is_inclusive_for_pages_and_rows(patched_fetch):
    patched_fetch({f"CIK{CIK}.json": index(RECENT, [FILE]), "submissions-001": json.dumps(cols(OLD))})
    assert [f["accession"] for f in run(date(2021, 3, 1)).filings] == ["a3", "a2", "a1"]


def test_a_short_page_is_an_error_not_a_clean_history(patched_fetch):
    patched_fetch({f"CIK{CIK}.json": index(RECENT, [FILE]), "submissions-001": json.dumps(cols(OLD[:1]))})
    with pytest.raises(EdgarError) as e:
        run(date(2017, 1, 1))
    assert e.value.code is ErrorCode.PARSE_FAILED


def test_an_unreadable_page_propagates(patched_fetch):
    patched_fetch({f"CIK{CIK}.json": index(RECENT, [FILE]),
                   "submissions-001": EdgarError(ErrorCode.UPSTREAM_ERROR, "boom")})
    with pytest.raises(EdgarError):
        run(date(2017, 1, 1))


@pytest.mark.parametrize("bad", [{"name": "x"}, {"name": "x", "filingCount": "n", "filingFrom": "a",
                                                 "filingTo": "b"}, "not-a-dict"])
def test_a_malformed_files_entry_is_an_error(patched_fetch, bad):
    patched_fetch({f"CIK{CIK}.json": index(RECENT, [bad])})
    with pytest.raises(EdgarError) as e:
        run(date(2017, 1, 1))
    assert e.value.code is ErrorCode.PARSE_FAILED


def test_duplicates_across_pages_are_kept_once(patched_fetch):
    dup = {**FILE, "filingCount": 3}
    patched_fetch({f"CIK{CIK}.json": index(RECENT, [dup]),
                   "submissions-001": json.dumps(cols([RECENT[1], *OLD]))})
    assert [f["accession"] for f in run(date(2017, 1, 1)).filings] == ["a3", "a2", "a1"]


def test_a_bad_filing_date_is_an_error(patched_fetch):
    patched_fetch({f"CIK{CIK}.json": index([("z", "2024-13-01", "8-K", "")], [])})
    with pytest.raises(EdgarError):
        run(date(2017, 1, 1))


def test_a_bad_filing_date_in_an_older_page_is_an_error(patched_fetch):
    patched_fetch({f"CIK{CIK}.json": index(RECENT, [FILE]),
                   "submissions-001": json.dumps(cols([OLD[0], ("a0", "", "8-K", "4.02")]))})
    with pytest.raises(EdgarError):
        run(date(2017, 1, 1))
