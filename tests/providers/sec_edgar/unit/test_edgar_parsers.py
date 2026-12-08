"""Parser tests. Every one of these is a bug that would otherwise be SILENT —
an empty list, a wrong-by-1000x number, or a mis-paired row. None of them raise
on their own, which is the whole reason the parser has to.
"""
from __future__ import annotations

import json

import pytest

from value_machine.providers.sec_edgar import parsers
from value_machine.providers.sec_edgar.errors import ErrorCode, EdgarError


# ---------------------------------------------------------------- ticker map

def test_ticker_map_is_read_by_values_not_as_a_list(fixture):
    mapping = parsers.parse_ticker_map(fixture("company_tickers.json"))
    assert mapping["AAPL"]["cik"] == 320193
    assert mapping["NVDA"]["name"] == "NVIDIA CORP"
    # SEC writes share classes with a hyphen; the map is the authority on that.
    assert "BRK-B" in mapping


def test_ticker_map_rejects_a_shape_change_rather_than_returning_empty():
    """Zero entries means the format changed, not that SEC has no issuers.

    This is the module's central rule: an empty result that should be impossible must
    raise, because `{}` reads downstream as "this ticker does not file".
    """
    with pytest.raises(EdgarError) as exc:
        parsers.parse_ticker_map(json.dumps({"0": {"no_ticker_here": 1}}))
    assert exc.value.code is ErrorCode.PARSE_FAILED


def test_ticker_map_rejects_a_json_array():
    with pytest.raises(EdgarError) as exc:
        parsers.parse_ticker_map(json.dumps([{"cik_str": 1, "ticker": "X"}]))
    assert exc.value.code is ErrorCode.PARSE_FAILED


# ---------------------------------------------------------------- submissions

def test_submissions_zips_parallel_columns_into_rows(fixture):
    parsed = parsers.parse_submissions(fixture("submissions_nvda.json"))
    assert parsed["cik"] == 1045810
    assert len(parsed["filings"]) == 4
    first = parsed["filings"][0]
    assert first["form"] == "4"
    assert first["accession"] == "0001045810-26-000210"
    assert first["filing_date"] == "2026-07-16"
    # The 8-K's item codes survive — 2.02 is results of operations.
    assert parsed["filings"][2]["items"] == "2.02,9.01"
    # `filings.files` present => there is history this call did not fetch.
    assert parsed["older_filings_available"] is True


def test_submissions_refuses_ragged_columns(fixture):
    """A short column would silently mis-pair every filing after it with the wrong date.

    This is the highest-consequence parse bug in the package: nothing raises, every
    row still looks well-formed, and a Form 4 gets stamped with another filing's date.
    """
    raw = json.loads(fixture("submissions_nvda.json"))
    raw["filings"]["recent"]["filingDate"].pop()  # one short
    with pytest.raises(EdgarError) as exc:
        parsers.parse_submissions(json.dumps(raw))
    assert exc.value.code is ErrorCode.PARSE_FAILED
    assert "ragged" in exc.value.message.lower() or "disagree" in exc.value.message.lower()


def test_submissions_without_accession_or_form_raises(fixture):
    raw = json.loads(fixture("submissions_nvda.json"))
    del raw["filings"]["recent"]["accessionNumber"]
    with pytest.raises(EdgarError):
        parsers.parse_submissions(json.dumps(raw))


def test_submissions_empty_but_well_formed_returns_no_rows():
    """Empty CONTENT is not a structural surprise — a new registrant has filed little."""
    payload = json.dumps({
        "cik": 1, "name": "NEWCO",
        "filings": {"recent": {"accessionNumber": [], "form": []}},
    })
    parsed = parsers.parse_submissions(payload)
    assert parsed["filings"] == []
    assert parsed["older_filings_available"] is False


# ---------------------------------------------------------------- Form 4

def test_form4_parses_owner_role_and_every_table(fixture):
    doc = parsers.parse_ownership_document(fixture("form4.xml"))
    assert doc["issuer_ticker"] == "NVDA"
    assert doc["form_type"] == "4"
    owner = doc["owners"][0]
    assert owner["name"] == "DOE JANE"
    assert owner["is_officer"] is True
    assert owner["is_director"] is False
    assert owner["officer_title"] == "Chief Financial Officer"
    # Both tables: 2 non-derivative + 1 derivative. Reading only the non-derivative
    # half shows a tax-withholding disposal with no visible cause.
    assert len(doc["transactions"]) == 3
    assert sum(1 for t in doc["transactions"] if t["is_derivative"]) == 1


def test_form4_keeps_the_transaction_code_and_flags_open_market(fixture):
    """The code is the entire reason to read Form 4 instead of a scrape of it."""
    doc = parsers.parse_ownership_document(fixture("form4.xml"))
    by_code = {t["code"]: t for t in doc["transactions"]}

    purchase = by_code["P"]
    assert purchase["is_open_market"] is True
    assert purchase["shares"] == 1000
    assert purchase["price_per_share"] == 206.43
    assert purchase["value_usd"] == 206430.0
    assert purchase["acquired_or_disposed"] == "A"

    # F is tax withholding and M is an option exercise. Both move shares; neither is
    # anyone choosing to trade at the market price.
    assert by_code["F"]["is_open_market"] is False
    assert by_code["M"]["is_open_market"] is False
    assert "tax" in by_code["F"]["code_meaning"]
    assert "exercise" in by_code["M"]["code_meaning"]


def test_form4_value_is_none_rather_than_zero_when_price_is_absent():
    """A grant has no price. Multiplying by a missing price to get 0.0 would report a
    real share movement as a $0 event — plausible, wrong, and never flagged."""
    xml = """<ownershipDocument>
      <documentType>4</documentType>
      <issuer><issuerTradingSymbol>X</issuerTradingSymbol></issuer>
      <nonDerivativeTable><nonDerivativeTransaction>
        <securityTitle><value>Common</value></securityTitle>
        <transactionCoding><transactionCode>A</transactionCode></transactionCoding>
        <transactionAmounts><transactionShares><value>500</value></transactionShares></transactionAmounts>
      </nonDerivativeTransaction></nonDerivativeTable>
    </ownershipDocument>"""
    doc = parsers.parse_ownership_document(xml)
    row = doc["transactions"][0]
    assert row["shares"] == 500
    assert row["price_per_share"] is None
    assert row["value_usd"] is None


def test_form4_rejects_a_non_ownership_root():
    """SEC serves an HTML notice with HTTP 200 in some failure modes, and the XSL-
    rendered Form 4 path returns HTML too — 'it parsed' is not 'it is the document'."""
    with pytest.raises(EdgarError) as exc:
        parsers.parse_ownership_document("<html><body>Not found</body></html>")
    assert exc.value.code is ErrorCode.PARSE_FAILED


def test_form4_without_an_issuer_raises():
    with pytest.raises(EdgarError):
        parsers.parse_ownership_document(
            "<ownershipDocument><documentType>4</documentType></ownershipDocument>"
        )


def test_form4_malformed_xml_raises_parse_failed():
    with pytest.raises(EdgarError) as exc:
        parsers.parse_ownership_document("<ownershipDocument><unclosed>")
    assert exc.value.code is ErrorCode.PARSE_FAILED


def test_unrecognized_transaction_code_is_named_not_dropped():
    """An unknown code must survive with a visible label. Silently dropping the row
    would under-report the filing; silently labelling it 'purchase' would be worse."""
    xml = """<ownershipDocument>
      <documentType>4</documentType>
      <issuer><issuerTradingSymbol>X</issuerTradingSymbol></issuer>
      <nonDerivativeTable><nonDerivativeTransaction>
        <transactionCoding><transactionCode>Q</transactionCode></transactionCoding>
        <transactionAmounts><transactionShares><value>1</value></transactionShares></transactionAmounts>
      </nonDerivativeTransaction></nonDerivativeTable>
    </ownershipDocument>"""
    row = parsers.parse_ownership_document(xml)["transactions"][0]
    assert row["code"] == "Q"
    assert row["code_meaning"] == "unrecognized transaction code"
    assert row["is_open_market"] is False


# ---------------------------------------------------------------- 13F info table

def test_information_table_matches_on_local_name_not_prefix(fixture):
    """The fixture uses an `ns1:` prefix deliberately. A prefix-matching parser
    returns [] against a filer that uses a different one — and returns it silently."""
    rows = parsers.parse_information_table(fixture("form13f_infotable.xml"))
    assert len(rows) == 2
    apple = rows[0]
    assert apple["issuer"] == "APPLE INC"
    assert apple["cusip"] == "037833100"
    assert apple["shares"] == 5000
    assert apple["voting_sole"] == 5000


def test_information_table_returns_value_raw_not_value_usd(fixture):
    """The field NAME is the guard. `value` means thousands or dollars depending on
    the filing date, which this document does not contain — so a parser that emitted
    `value_usd` here would be lying half the time, by a factor of 1000."""
    rows = parsers.parse_information_table(fixture("form13f_infotable.xml"))
    assert rows[0]["value_raw"] == 1500000
    assert "value_usd" not in rows[0]


def test_information_table_with_zero_positions_raises(fixture):
    """A 13F-HR with no holdings is not a real filing — a manager with nothing to
    report files a 13F-NT. So zero rows is a format problem, not an empty book."""
    empty = (
        '<informationTable xmlns="http://www.sec.gov/edgar/document/thirteenf/'
        'informationtable"></informationTable>'
    )
    with pytest.raises(EdgarError) as exc:
        parsers.parse_information_table(empty)
    assert exc.value.code is ErrorCode.PARSE_FAILED


def test_information_table_rejects_a_wrong_root():
    with pytest.raises(EdgarError):
        parsers.parse_information_table("<ownershipDocument/>")


# ---------------------------------------------------------------- XBRL

def test_company_concept_keeps_the_filing_that_reported_each_value(fixture):
    """The `form`/`filed`/`accession` triple is the reason to read XBRL rather than a
    vendor's normalized fundamentals: it distinguishes an original from a restatement."""
    parsed = parsers.parse_company_concept(fixture("companyconcept_revenues.json"))
    assert parsed["tag"] == "Revenues"
    assert parsed["units"] == ["USD"]
    assert len(parsed["observations"]) == 3
    latest = parsed["observations"][-1]
    assert latest["value"] == 44060000000
    assert latest["form"] == "10-Q"
    assert latest["filed"] == "2026-05-28"
    assert latest["accession"] == "0001045810-26-000180"


def test_company_concept_sorts_by_period_then_filing(fixture):
    parsed = parsers.parse_company_concept(fixture("companyconcept_revenues.json"))
    ends = [o["period_end"] for o in parsed["observations"]]
    assert ends == sorted(ends)


def test_company_concept_without_units_raises():
    with pytest.raises(EdgarError) as exc:
        parsers.parse_company_concept(json.dumps({"cik": 1, "tag": "Revenues"}))
    assert exc.value.code is ErrorCode.PARSE_FAILED


# ---------------------------------------------------------------- numeric leaves

@pytest.mark.parametrize(
    "raw,expected",
    [("1,234", 1234.0), ("$1,234.50", 1234.5), ("(500)", -500.0), ("", None),
     ("n/a", None), (None, None)],
)
def test_numeric_leaves_tolerate_filing_agent_formatting(raw, expected):
    assert parsers._to_float(raw) == expected


# --- holding lines and Rule 10b5-1 plans (2026-11-10: META read as officers dumping) ----------

def _f4(aff=None, rows="", holdings="", footnotes=""):
    aff_xml = f"<aff10b5One>{aff}</aff10b5One>" if aff is not None else ""
    return f"""<?xml version="1.0"?><ownershipDocument><schemaVersion>X0508</schemaVersion>
<documentType>4</documentType>{aff_xml}
<issuer><issuerCik>1</issuerCik><issuerName>X</issuerName><issuerTradingSymbol>X</issuerTradingSymbol></issuer>
<reportingOwner><reportingOwnerId><rptOwnerCik>2</rptOwnerCik><rptOwnerName>DOE JANE</rptOwnerName></reportingOwnerId>
<reportingOwnerRelationship><isOfficer>1</isOfficer></reportingOwnerRelationship></reportingOwner>
<nonDerivativeTable>{rows}{holdings}</nonDerivativeTable>
<footnotes>{footnotes}</footnotes></ownershipDocument>"""


def _sale(shares, after, di="D", nature=None, fn=None):
    nat = f"<natureOfOwnership><value>{nature}</value></natureOfOwnership>" if nature else ""
    ref = f'<footnoteId id="{fn}"/>' if fn else ""
    return f"""<nonDerivativeTransaction><securityTitle><value>Class A Common Stock</value></securityTitle>
<transactionDate><value>2026-10-01</value></transactionDate>
<transactionCoding><transactionFormType>4</transactionFormType><transactionCode>S</transactionCode>{ref}</transactionCoding>
<transactionAmounts><transactionShares><value>{shares}</value></transactionShares>
<transactionPricePerShare><value>10</value></transactionPricePerShare>
<transactionAcquiredDisposedCode><value>D</value></transactionAcquiredDisposedCode></transactionAmounts>
<postTransactionAmounts><sharesOwnedFollowingTransaction><value>{after}</value></sharesOwnedFollowingTransaction></postTransactionAmounts>
<ownershipNature><directOrIndirectOwnership><value>{di}</value></directOrIndirectOwnership>{nat}</ownershipNature>
</nonDerivativeTransaction>"""


def _holding(owned, di="I", nature="By Trust"):
    return f"""<nonDerivativeHolding><securityTitle><value>Class A Common Stock</value></securityTitle>
<postTransactionAmounts><sharesOwnedFollowingTransaction><value>{owned}</value></sharesOwnedFollowingTransaction></postTransactionAmounts>
<ownershipNature><directOrIndirectOwnership><value>{di}</value></directOrIndirectOwnership>
<natureOfOwnership><value>{nature}</value></natureOfOwnership></ownershipNature></nonDerivativeHolding>"""


def test_form4_rows_carry_their_holding_line():
    doc = parsers.parse_ownership_document(_f4(rows=_sale(100, 0, di="I", nature="By LLC") + _sale(5, 900)))
    t = doc["transactions"]
    assert (t[0]["direct_or_indirect"], t[0]["nature_of_ownership"]) == ("I", "By LLC")
    assert (t[1]["direct_or_indirect"], t[1]["nature_of_ownership"]) == ("D", None)


def test_form4_holdings_without_a_transaction_are_parsed():
    doc = parsers.parse_ownership_document(_f4(rows=_sale(100, 0), holdings=_holding(5000)))
    assert doc["holdings"] == [{"security": "Class A Common Stock", "shares_owned": 5000.0,
                                "direct_or_indirect": "I", "nature_of_ownership": "By Trust",
                                "is_derivative": False}]


def test_a_sale_whose_footnote_names_a_10b5_1_plan_is_planned():
    fn = '<footnote id="F1">Sold pursuant to a Rule 10b5-1 trading plan adopted on May 1.</footnote>'
    doc = parsers.parse_ownership_document(
        _f4(aff=1, rows=_sale(100, 0, fn="F1") + _sale(5, 900), footnotes=fn))
    assert [r["is_10b5_1_plan"] for r in doc["transactions"]] == [True, False]
    assert doc["aff_10b5_1"] is True


def test_the_checkbox_alone_marks_every_sale_planned_when_no_footnote_says_which():
    doc = parsers.parse_ownership_document(_f4(aff=1, rows=_sale(100, 0) + _sale(5, 900)))
    assert [r["is_10b5_1_plan"] for r in doc["transactions"]] == [True, True]


def test_no_checkbox_no_footnote_is_not_planned_and_absent_is_unknown():
    assert parsers.parse_ownership_document(_f4(aff=0, rows=_sale(1, 1)))["transactions"][0]["is_10b5_1_plan"] is False
    doc = parsers.parse_ownership_document(_f4(rows=_sale(1, 1)))
    assert doc["aff_10b5_1"] is None and doc["transactions"][0]["is_10b5_1_plan"] is False


# review M1 (2026-11-10): a footnote that says a sale was NOT under a plan must not mark it planned
@pytest.mark.parametrize("text", [
    "These shares were not sold pursuant to a Rule 10b5-1 trading plan.",
    "The sale was not made pursuant to a 10b5-1 plan.",
    "No Rule 10b5-1 plan was in effect for this sale.",
    "None of these sales were effected under a Rule 10b5-1 plan.",
])
def test_a_negated_10b5_1_footnote_is_not_planned(text):
    fn = f'<footnote id="F1">{text}</footnote>'
    doc = parsers.parse_ownership_document(_f4(aff=0, rows=_sale(100, 0, fn="F1"), footnotes=fn))
    assert doc["transactions"][0]["is_10b5_1_plan"] is False


def test_a_row_whose_footnote_negates_the_plan_stays_unplanned_under_the_checkbox():
    fn = '<footnote id="F1">This sale was not made pursuant to a Rule 10b5-1 plan.</footnote>'
    doc = parsers.parse_ownership_document(
        _f4(aff=1, rows=_sale(100, 0, fn="F1") + _sale(5, 900), footnotes=fn))
    assert [r["is_10b5_1_plan"] for r in doc["transactions"]] == [False, True]


def test_a_footnote_with_an_affirmed_plan_beside_a_negation_is_planned():
    fn = ('<footnote id="F1">Sold pursuant to a Rule 10b5-1 trading plan adopted May 1. '
          'The reporting person did not sell any other shares.</footnote>')
    doc = parsers.parse_ownership_document(_f4(aff=0, rows=_sale(100, 0, fn="F1"), footnotes=fn))
    assert doc["transactions"][0]["is_10b5_1_plan"] is True
