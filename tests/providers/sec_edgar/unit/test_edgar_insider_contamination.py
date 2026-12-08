"""The insider-ratio contamination class, found live on AMT 2026-08-31.

A reading of AMT concluded `Refuted` on a **92:1** twelve-month
open-market sell/buy ratio. Recomputed from the primary source, that ratio is
roughly **1.2:1**, and the entire gap is three kinds of row that the summary
counted as discretionary open-market activity when none of them is:

  1. **A different security, filed by a non-insider.** 2,288,621 shares of
     "Class A Common Stock" at $69.75, reporting person "AMERICAN TOWER CORP
     /MA/", `owner_roles: []` — AMT filing as a large holder OF ANOTHER ISSUER,
     indexed under AMT's own CIK. AMT common never traded near $69.75 in the
     window. That ONE row was 87.3% of the sell dollars and 94.9% of the shares.
  2. **Exercise-and-sell.** Three officers exercised options at a $94.71 strike
     and sold the identical share count inside the SAME accession (Smith 34,341,
     Noel 41,209, Vondran 33,482). That is compensation being converted, not a
     decision to reduce exposure. $20.8M more.
  3. What survives is ~$2.46M sold against ~$1.99M bought.

**The bug is a CLASS, not an AMT instance** — the same computation runs
on every other name, and it is the `summary` block that readers use. The existing
`derivative_open_market_rows_excluded` counter had the right idea and the wrong
unit: it reports a COUNT, and a count of `1` is exactly what hid $159.6M here.
Every exclusion added below therefore reports **value as well as rows**.

Labelled the way `test_edgar_review_fixes.py` labels its own, and **measured rather
than asserted** — the first draft of this header called five of these CONTROL and
only two of them were, which is precisely the miscount that file's own header warns
about. Verified by running this file against the pre-fix `service.py`:

    REGRESSION - goes red pre-fix because the BEHAVIOUR was wrong. 6 tests.
    CONTROL    - passes pre-fix AND post-fix, so it proves the fix broke nothing.
                 Only 2 tests qualify, and neither references a new key.
    GUARD      - cannot run pre-fix at all, because it asserts a counter this fix
                 introduces. Its job is to stop a plausible WRONG fix, i.e.
                 over-exclusion. **It is not evidence the bug existed** - it is
                 evidence the remedy is bounded. 2 tests.

The GUARD tests matter more than usual here: a filter that eats legitimate rows
re-creates the identical defect pointing the other way, and an insider ratio that
under-reports selling manufactures a bullish cluster out of nothing.
"""
from __future__ import annotations

import pytest

from value_machine.providers.sec_edgar import service


def _row(**kw):
    base = {
        "security": "Common Stock", "date": "2026-06-01", "code": "P",
        "code_meaning": "open-market or private purchase", "acquired_or_disposed": "A",
        "shares": 1000, "price_per_share": 100.0, "value_usd": 100_000.0,
        "shares_owned_after": 5000, "is_derivative": False, "is_open_market": True,
        "owner": "SMITH JANE", "owner_roles": ["director"],
        "accession": "0000000000-26-000001", "filing_date": "2026-06-02",
    }
    base.update(kw)
    return base


# ----------------------------------------------------------- exercise-and-sell

def test_exercise_and_sell_rows_are_excluded_from_the_sell_totals():
    """REGRESSION. An `M` acquire and an `S` of the SAME size in the SAME accession
    is compensation conversion. Counting the sale while ignoring the exercise that
    supplied the shares reports a decision to reduce exposure that nobody made.

    Modelled on Vondran's 2026-03-04 filing: M 33,482 @ $94.71, then S rows
    15,084 + 16,625 + 1,773 = 33,482.
    """
    acc = "0001053507-26-000045"
    summary = service._insider_summary([
        _row(code="M", code_meaning="exercise", acquired_or_disposed="A", is_open_market=False,
             shares=33_482, price_per_share=94.71, value_usd=3_171_080.22, accession=acc),
        _row(code="S", acquired_or_disposed="D", shares=15_084,
             price_per_share=187.90, value_usd=2_834_283.60, accession=acc),
        _row(code="S", acquired_or_disposed="D", shares=16_625,
             price_per_share=188.82, value_usd=3_139_132.50, accession=acc),
        _row(code="S", acquired_or_disposed="D", shares=1_773,
             price_per_share=189.82, value_usd=336_550.86, accession=acc),
    ])
    assert summary["open_market_sells"] == 0
    assert summary["sell_shares"] == 0
    assert summary["sell_value_usd"] == pytest.approx(0.0)


def test_the_excluded_exercise_and_sell_value_is_reported_not_just_counted():
    """REGRESSION, and the whole lesson of this file: a COUNT hid $159.6M on AMT.
    Every exclusion must publish the dollars it removed."""
    acc = "0001053507-26-000045"
    summary = service._insider_summary([
        _row(code="M", acquired_or_disposed="A", is_open_market=False,
             shares=1_000, price_per_share=94.71, value_usd=94_710.0, accession=acc),
        _row(code="S", acquired_or_disposed="D", shares=1_000,
             price_per_share=190.0, value_usd=190_000.0, accession=acc),
    ])
    assert summary["exercise_and_sell_rows_excluded"] == 1
    assert summary["exercise_and_sell_value_excluded_usd"] == pytest.approx(190_000.0)


def test_a_sale_larger_than_the_exercise_keeps_the_discretionary_excess():
    """GUARD against the over-correction (asserts a new counter, so it cannot run
    pre-fix; its sell_value assertion alone would pass either way). If an insider
    exercises 1,000 and sells 3,000, the extra 2,000 IS a discretionary decision
    and must survive.

    The rule is deliberately whole-row and greedy: a row that would overshoot the
    exercised quantity is NOT excluded. The error therefore points toward reporting
    MORE selling, which is the safe direction -- under-reporting sales is what
    manufactures a bullish cluster out of nothing.
    """
    acc = "0000000000-26-000009"
    summary = service._insider_summary([
        _row(code="M", acquired_or_disposed="A", is_open_market=False,
             shares=1_000, price_per_share=10.0, value_usd=10_000.0, accession=acc),
        _row(code="S", acquired_or_disposed="D", shares=3_000,
             price_per_share=100.0, value_usd=300_000.0, accession=acc),
    ])
    assert summary["open_market_sells"] == 1
    assert summary["sell_value_usd"] == pytest.approx(300_000.0)
    assert summary["exercise_and_sell_rows_excluded"] == 0


def test_a_sale_in_a_different_accession_is_not_netted_against_an_exercise():
    """CONTROL. Same insider, same size, DIFFERENT filings -- that is an exercise on
    one day and a decision to sell on another. Netting across accessions would erase
    genuine selling."""
    summary = service._insider_summary([
        _row(code="M", acquired_or_disposed="A", is_open_market=False, shares=1_000,
             value_usd=94_710.0, accession="0000000000-26-000001"),
        _row(code="S", acquired_or_disposed="D", shares=1_000,
             value_usd=190_000.0, accession="0000000000-26-000002"),
    ])
    assert summary["open_market_sells"] == 1
    assert summary["sell_value_usd"] == pytest.approx(190_000.0)


def test_a_derivative_exercise_leg_does_not_net_a_real_sale():
    """CONTROL. Form 4 records the option's own disposal as a DERIVATIVE `M` in the
    same accession. Only the NON-DERIVATIVE `M` acquire actually delivers shares, so
    counting the derivative leg would net away a sale twice over."""
    acc = "0000000000-26-000003"
    summary = service._insider_summary([
        _row(code="M", acquired_or_disposed="D", is_derivative=True, is_open_market=False,
             shares=1_000, value_usd=None, accession=acc),
        _row(code="S", acquired_or_disposed="D", shares=1_000,
             value_usd=190_000.0, accession=acc),
    ])
    assert summary["open_market_sells"] == 1
    assert summary["sell_value_usd"] == pytest.approx(190_000.0)


# ------------------------------------------------------- unattributed reporting person

def test_a_row_whose_filer_has_no_identified_role_is_excluded_and_its_value_reported():
    """REGRESSION. The AMT row: `owner_roles` empty, i.e. the filing names no
    director, officer or 10% owner OF THIS ISSUER. It is not attributable to an
    insider at all, and 'not attributable' must never silently read as 'insider'."""
    summary = service._insider_summary([
        _row(code="S", acquired_or_disposed="D", value_usd=50_000.0),
        _row(code="S", acquired_or_disposed="D", owner="AMERICAN TOWER CORP /MA/",
             owner_roles=[], shares=2_288_621, price_per_share=69.75,
             value_usd=159_631_314.75, accession="0001193125-25-315966"),
    ])
    assert summary["open_market_sells"] == 1
    assert summary["sell_value_usd"] == pytest.approx(50_000.0)
    assert summary["unattributed_owner_rows_excluded"] == 1
    assert summary["unattributed_owner_value_excluded_usd"] == pytest.approx(159_631_314.75)


# ------------------------------------------------------- a second security under one CIK

def test_rows_on_a_non_dominant_security_are_excluded_and_reported():
    """REGRESSION. "Class A Common Stock" beside "Common Stock" is a DIFFERENT
    instrument. Summing their dollars reports one issuer's insider activity using
    another's prices.

    Keyed on the security STRING, never on price: a price-outlier test would fire on
    any name that legitimately tripled inside a 24-month window.
    """
    summary = service._insider_summary([
        _row(code="S", acquired_or_disposed="D", value_usd=50_000.0),
        _row(code="S", acquired_or_disposed="D", value_usd=50_000.0,
             accession="0000000000-26-000004"),
        _row(code="S", acquired_or_disposed="D", security="Class A Common Stock",
             owner="AMERICAN TOWER CORP /MA/", shares=2_288_621,
             price_per_share=69.75, value_usd=159_631_314.75,
             accession="0001193125-25-315966"),
    ])
    assert summary["open_market_sells"] == 2
    assert summary["sell_value_usd"] == pytest.approx(100_000.0)
    assert summary["off_security_rows_excluded"] == 1
    assert summary["off_security_value_excluded_usd"] == pytest.approx(159_631_314.75)


def test_a_single_security_window_excludes_nothing_on_the_security_axis():
    """GUARD. The common case -- every row on one security -- must be untouched.
    A 'dominant security' rule that excluded rows when there is only one kind would
    empty the summary entirely."""
    summary = service._insider_summary([
        _row(), _row(code="S", acquired_or_disposed="D", value_usd=50_000.0),
    ])
    assert summary["off_security_rows_excluded"] == 0
    assert summary["open_market_buys"] == 1
    assert summary["open_market_sells"] == 1


# ------------------------------------------------------- the whole-summary control

def test_an_ordinary_clean_window_is_completely_unaffected():
    """GUARD, and the most important one. Three ordinary purchases by three
    directors must produce exactly the numbers they did before this fix. A filter
    that quietly eats legitimate rows is the same defect pointing the other way."""
    summary = service._insider_summary([
        _row(owner="A", owner_roles=["director"], accession="a", value_usd=100_000.0),
        _row(owner="B", owner_roles=["officer"], accession="b", value_usd=200_000.0),
        _row(owner="C", owner_roles=["10% owner"], accession="c", value_usd=300_000.0),
    ])
    assert summary["open_market_buys"] == 3
    assert summary["distinct_buyers"] == 3
    assert summary["buy_value_usd"] == pytest.approx(600_000.0)
    assert summary["net_value_usd"] == pytest.approx(600_000.0)
    assert summary["exercise_and_sell_rows_excluded"] == 0
    assert summary["unattributed_owner_rows_excluded"] == 0
    assert summary["off_security_rows_excluded"] == 0


def test_the_basis_string_states_every_exclusion_it_now_applies():
    """The `basis` string is what a reader quotes when it reports the ratio. If the
    totals silently change and the promise does not, the reader cites a basis the
    code no longer honours."""
    summary = service._insider_summary([_row()])
    basis = summary["basis"].lower()
    assert "exercise-and-sell" in basis
    assert "role" in basis
    assert "security" in basis
