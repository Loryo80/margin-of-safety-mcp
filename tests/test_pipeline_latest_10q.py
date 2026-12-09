"""Signal latest_10q : 10-Q depose apres le dernier depot annuel, point-in-time (REGISTER 0.1.5, point 3)."""
from __future__ import annotations

import gzip
from datetime import date, timedelta
from pathlib import Path

from value_machine import pipeline
from value_machine.pipeline import (NO_10Q_FOREIGN, NO_10Q_NONE, QuarterlyFiling, latest_10q,
                                    latest_10q_reason)
from value_machine.providers.sec_edgar import history
from value_machine.providers.sec_edgar.parsers import parse_submissions

ANNUAL = date(2025, 2, 10)
FY_END = date(2024, 12, 31)
T = date(2025, 9, 1)


def q(accession, filed, report=None, form="10-Q", with_report_key=True):
    row = {"accession": accession, "form": form, "filing_date": filed.isoformat()}
    if with_report_key:
        row["report_date"] = report.isoformat() if report else None
    return row


def find(rows, t=T, annual=ANNUAL, fy_end=FY_END):
    return latest_10q(rows, last_annual_filed=annual, last_fiscal_year_end=fy_end, t=t)


def test_picks_most_recent_10q():
    a = q("a", date(2025, 4, 25), date(2025, 3, 31))
    b = q("b", date(2025, 7, 25), date(2025, 6, 30))
    for rows in ([a, b], [b, a]):
        found = find(rows)
        assert found == QuarterlyFiling("10-Q", date(2025, 7, 25), date(2025, 6, 30), "b")


def test_ignores_filing_after_t():
    assert find([q("a", T + timedelta(days=1), date(2025, 6, 30))]) is None
    assert find([q("a", T, date(2025, 6, 30))]).accession == "a"


def test_ignores_10q_filed_on_or_before_last_annual():
    assert find([q("a", ANNUAL, date(2025, 3, 31))]) is None
    assert find([q("a", ANNUAL + timedelta(days=1), date(2025, 3, 31))]).accession == "a"


def test_ignores_late_10q_of_prior_year():
    assert find([q("a", ANNUAL + timedelta(days=5), FY_END)]) is None
    assert find([q("a", ANNUAL + timedelta(days=5), FY_END - timedelta(days=90))]) is None
    assert find([q("a", ANNUAL + timedelta(days=5), FY_END + timedelta(days=1))]).accession == "a"


def test_missing_report_date_falls_back_to_filing_rule():
    for row in (q("a", date(2025, 4, 25), None), q("a", date(2025, 4, 25), with_report_key=False)):
        found = find([row])
        assert found is not None and found.period_end is None and found.accession == "a"


def test_only_exact_form_10q():
    rows = [q("a", date(2025, 4, 25), date(2025, 3, 31), form=f)
            for f in ("10-Q/A", "10-K", "8-K", "10-QT")]
    assert find(rows) is None


def test_reason():
    found = QuarterlyFiling("10-Q", date(2025, 4, 25), None, "a")
    assert latest_10q_reason(found, "10-K") is None
    assert latest_10q_reason(None, "20-F") == NO_10Q_FOREIGN == "foreign_annual_filer"
    assert latest_10q_reason(None, "20-F/A") == NO_10Q_FOREIGN
    assert latest_10q_reason(None, "10-K") == NO_10Q_NONE == "none_filed_after_last_annual"


# ------------------------------------------------------------- vraies donnees SEC

FIXTURES = Path(__file__).parent / "providers" / "sec_edgar" / "fixtures"


def sec_filings(name):
    text = gzip.decompress((FIXTURES / f"submissions_{name}_full.json.gz").read_bytes()).decode("utf-8")
    return parse_submissions(text)["filings"]


def test_nvda_real_filings():
    rows = sec_filings("nvda")
    kw = dict(last_annual_filed=date(2026, 2, 25), last_fiscal_year_end=date(2026, 1, 25))
    f = latest_10q(rows, t=date(2026, 9, 1), **kw)
    assert (f.accession, f.filed, f.period_end) == ("0001045810-26-000075", date(2026, 8, 26),
                                                    date(2026, 7, 26))
    assert latest_10q(rows, t=date(2026, 6, 1), **kw).accession == "0001045810-26-000052"
    assert latest_10q(rows, t=date(2026, 3, 1), **kw) is None


def test_nvda_prior_year_real_filings():
    f = latest_10q(sec_filings("nvda"), last_annual_filed=date(2025, 2, 26),
                   last_fiscal_year_end=date(2025, 1, 26), t=date(2025, 12, 1))
    assert f.accession == "0001045810-25-000230"


def test_asml_files_no_10q():
    rows = sec_filings("asml")
    for t in (date(2025, 6, 1), date(2026, 3, 1), date(2026, 12, 1)):
        assert latest_10q(rows, last_annual_filed=date(2025, 3, 5),
                          last_fiscal_year_end=date(2024, 12, 31), t=t) is None
    assert latest_10q_reason(None, "20-F") == NO_10Q_FOREIGN


# ------------------------------------------------------------- integration company_report

async def test_company_report_carries_latest_10q(googl_offline, monkeypatch):
    rows = (
        {"accession": "x1", "form": "8-K", "filing_date": "2025-03-01", "items": "4.01"},
        q("y1", date(2025, 4, 25), date(2025, 3, 31)),
        q("y2", date(2025, 7, 25), date(2025, 6, 30)),
    )

    async def hist(cik, since):
        return history.FilingHistory(cik, since, rows, True, ("p-001.json",))

    monkeypatch.setattr(history, "filing_history", hist)
    rep = await pipeline.company_report("GOOGL", as_of=date(2025, 6, 30))
    assert rep.rows[-1].fiscal_year_end == date(2024, 12, 31)
    assert rep.latest_10q.filed == date(2025, 4, 25)
    assert rep.latest_10q.accession == "y1"
    assert rep.latest_10q_reason is None


async def test_company_report_without_10q_says_why(googl_offline):
    rep = await pipeline.company_report("GOOGL", as_of=date(2025, 6, 30))
    assert rep.latest_10q is None
    assert rep.latest_10q_reason == NO_10Q_NONE


def test_malformed_report_date_treated_as_absent():
    row = q("a", date(2025, 4, 25), None)
    row["report_date"] = "2025-03-00"
    found = find([row])
    assert found is not None and found.period_end is None and found.accession == "a"


def test_same_filed_date_choice_is_order_independent():
    a = q("a", date(2025, 7, 25), date(2025, 6, 30))
    b = q("b", date(2025, 7, 25), date(2025, 3, 31))
    results = [find([a, b]), find([b, a])]
    assert results[0] == results[1]
    assert results[0].period_end == date(2025, 6, 30)
