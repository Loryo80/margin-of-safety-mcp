"""REGISTER 0.1.22, S30 : somme des classes d'actions lue dans le document XBRL du depot."""
from __future__ import annotations

from datetime import date

import pytest

from value_machine.providers.sec_edgar.instance import InstanceFact
from value_machine.quant import share_check as sc

AXIS = "us-gaap:StatementClassOfStockAxis"
D1, D0 = date(2026, 7, 17), date(2026, 1, 9)


def cls(member, value, end=D1, *, axis=AXIS, extra=(), name="EntityCommonStockSharesOutstanding", unit="shares", tax="dei"):
    dims = tuple(sorted(((axis, member), *extra)))
    return InstanceFact(name, tax, value, unit, None, end, dims)


def test_two_classes_are_summed_nke_values():
    s = sc.sum_of_classes([cls("nke:ClassAMember", 281_400_000), cls("us-gaap:CommonClassBMember", 1_202_100_000)])
    assert s is not None
    assert (s.total, s.as_of) == (1_483_500_000, D1)
    assert s.members == (("nke:ClassAMember", 281_400_000), ("us-gaap:CommonClassBMember", 1_202_100_000))


def test_a_single_class_is_not_a_sum():
    assert sc.sum_of_classes([cls("us-gaap:CommonClassAMember", 100)]) is None


def test_facts_with_a_second_axis_are_ignored():
    extra = (("dei:LegalEntityAxis", "x:SubsidiaryMember"),)
    facts = [cls("a:AMember", 100), cls("a:BMember", 40), cls("a:CMember", 7, extra=extra)]
    assert sc.sum_of_classes(facts).total == 140
    # seul le fait a deux axes porte la seconde classe : il ne reste qu'un membre -> pas de somme
    assert sc.sum_of_classes([cls("a:AMember", 100), cls("a:BMember", 40, extra=extra)]) is None


def test_only_the_most_recent_date_counts():
    facts = [cls("a:AMember", 100, D0), cls("a:BMember", 40, D0), cls("a:AMember", 90, D1), cls("a:BMember", 30, D1)]
    s = sc.sum_of_classes(facts)
    assert (s.total, s.as_of) == (120, D1)


def test_a_class_only_on_an_older_date_is_not_mixed_in():
    facts = [cls("a:AMember", 100, D0), cls("a:BMember", 40, D0), cls("a:AMember", 90, D1)]
    assert sc.sum_of_classes(facts) is None


def test_two_values_for_a_member_give_no_sum():
    facts = [cls("a:AMember", 100), cls("a:AMember", 101), cls("a:BMember", 40)]
    assert sc.sum_of_classes(facts) is None


def test_the_same_value_repeated_is_one_value():
    facts = [cls("a:AMember", 100), cls("a:AMember", 100), cls("a:BMember", 40)]
    assert sc.sum_of_classes(facts).total == 140


def test_a_fact_without_dimension_is_ignored():
    plain = InstanceFact("EntityCommonStockSharesOutstanding", "dei", 5_000, "shares", None, D1, ())
    assert sc.sum_of_classes([cls("a:AMember", 100), plain]) is None
    assert sc.sum_of_classes([cls("a:AMember", 100), cls("a:BMember", 40), plain]).total == 140


@pytest.mark.parametrize("kw", [
    {"axis": "dei:LegalEntityAxis"},               # autre axe
    {"name": "EntityPublicFloat"},                 # autre fait
    {"unit": "USD"},                               # autre unite
    {"tax": "us-gaap"},                            # autre taxonomie
])
def test_other_facts_never_enter_the_sum(kw):
    facts = [cls("a:AMember", 100), cls("a:BMember", 40, **kw)]
    assert sc.sum_of_classes(facts) is None


def test_empty_input():
    assert sc.sum_of_classes([]) is None


def test_a_second_axis_sorting_after_the_class_axis_is_ignored_too():
    extra = (("us-gaap:StatementEquityComponentsAxis", "us-gaap:CommonStockMember"),)
    facts = [cls("a:AMember", 100), cls("a:BMember", 40), cls("a:CMember", 7, extra=extra)]
    assert sc.sum_of_classes(facts).total == 140


# ------------------------------------------------------------------ check_shares (S30.2, S30.3, S30.9)
from datetime import timedelta

from value_machine.quant import parser_xbrl as px

T = date(2026, 12, 11)
K = date(2026, 7, 17)               # depot du 10-K du dernier exercice
REPORT = 1_481_000_000.0
FRESH = date(2026, 10, 20)          # depot recent, au plus 120 jours avant T


def cover(value, filed=FRESH):
    return px.Fact(tag="EntityCommonStockSharesOutstanding", unit="shares", value=value, start=None,
                   end=filed - timedelta(days=5), filed=filed, form="10-Q", accession="acc", fiscal_year=None,
                   fiscal_period=None)


def csum(total, as_of=FRESH):
    return sc.ClassSum(total, as_of, (("a:AMember", total / 2), ("a:BMember", total / 2)))


def chk(c=None, s=None, s_filed=FRESH, report=REPORT):
    return sc.check_shares(c, s, s_filed if s is not None else None, report, last_10k_filed=K, t=T)


def test_constants_frozen():
    assert (sc.SPLIT_GUARD_RATIO, sc.COVER_GAP_RATIO, sc.COVER_MAX_AGE_DAYS) == (1.2, 1.10, 120)


@pytest.mark.parametrize(("ratio", "status"), [
    (0.85, "ok"), (1.0, "ok"), (1.099, "ok"), (1.10, "gap"), (1.15, "gap"), (1.2, "mismatch"), (1.5, "mismatch"),
    (1 / 1.2, "mismatch"), (1 / 1.19, "ok"),
])
def test_fresh_cover_page_status(ratio, status):
    r = chk(cover(REPORT * ratio))
    assert (r.status, r.basis, r.cover_shares, r.cover_filed) == (status, "cover_page", REPORT * ratio, FRESH)
    assert r.ratio == pytest.approx(ratio)


def test_stale_cover_page_without_classes_is_stale():
    r = chk(cover(REPORT, K - timedelta(days=1)))
    assert (r.status, r.basis, r.cover_shares) == ("stale", "cover_page", REPORT)
    old = chk(cover(REPORT, T - timedelta(days=121)))
    assert old.status == "stale"
    assert chk(cover(REPORT, T - timedelta(days=120))).status == "ok"


def test_cover_page_before_the_10k_is_stale_even_when_recent_enough():
    k = T - timedelta(days=60)                                        # 10-K recent : l'age ne joue pas
    kw = {"last_10k_filed": k, "t": T}
    assert sc.check_shares(cover(REPORT, k - timedelta(days=1)), None, None, REPORT, **kw).status == "stale"
    assert sc.check_shares(cover(REPORT, k), None, None, REPORT, **kw).status == "ok"


def test_non_positive_cover_page_is_invalid():
    assert chk(cover(0.0)).status == "invalid" and chk(cover(-5.0)).status == "invalid"


def test_absent_cover_page_without_classes_is_unchecked():
    r = chk()
    assert (r.status, r.cover_shares, r.cover_filed, r.basis, r.ratio) == ("unchecked", None, None, None, None)


@pytest.mark.parametrize(("ratio", "status"), [(0.85, "ok"), (1.0, "ok"), (1.099, "ok"), (1.10, "gap"), (1.19, "gap"),
                                               (1 / 1.19, "ok")])
def test_class_sum_confirms_when_the_cover_page_is_absent(ratio, status):
    r = chk(None, csum(REPORT * ratio))
    assert (r.status, r.basis, r.cover_shares, r.cover_filed) == (status, "sum_of_classes", REPORT * ratio, FRESH)


@pytest.mark.parametrize("ratio", [1.2, 1.5, 3.0, 1 / 1.2, 1 / 3.0])
def test_class_sum_that_does_not_match_is_unchecked_never_a_gap_or_a_refusal(ratio):
    r = chk(None, csum(REPORT * ratio))
    assert (r.status, r.cover_shares, r.basis) == ("unchecked", None, None)


def test_stale_cover_page_gives_way_to_a_confirming_class_sum():
    r = chk(cover(REPORT * 3, K - timedelta(days=1)), csum(REPORT))
    assert (r.status, r.basis, r.cover_shares) == ("ok", "sum_of_classes", REPORT)


def test_stale_cover_page_and_a_class_sum_that_does_not_confirm_is_unchecked_not_stale():
    r = chk(cover(REPORT, K - timedelta(days=1)), csum(REPORT * 2))
    assert (r.status, r.cover_shares, r.basis) == ("unchecked", None, None)


def test_fresh_cover_page_wins_over_the_class_sum():
    r = chk(cover(REPORT * 1.3), csum(REPORT))
    assert (r.status, r.basis) == ("mismatch", "cover_page")


def test_class_sum_older_than_the_window_does_not_confirm():
    assert chk(None, csum(REPORT), s_filed=T - timedelta(days=121)).status == "unchecked"
    assert chk(None, csum(REPORT), s_filed=K - timedelta(days=1)).status == "unchecked"
    assert chk(None, csum(REPORT), s_filed=T - timedelta(days=120)).status == "ok"


def test_zero_report_shares_never_divides():
    assert chk(cover(REPORT), None, report=0.0).status == "unchecked"
    assert chk(None, csum(REPORT), report=0.0).status == "unchecked"


def test_missing_class_sum_with_a_filing_date_is_unchecked():
    assert sc.check_shares(None, None, FRESH, REPORT, last_10k_filed=K, t=T).status == "unchecked"
