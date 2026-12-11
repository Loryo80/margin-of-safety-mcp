"""MCP 0.1.17 (REGISTER S19.2, S19.3, S20) : echelle du nombre d'actions, exercice posterieur a son depot, capitalisation invraisemblable."""
from __future__ import annotations

from datetime import date

import pytest

from value_machine import pipeline
from value_machine.providers.prices import pit
from value_machine.quant import financials_10y as f10
from value_machine.quant import normalizer as nz
from value_machine.quant import parser_xbrl as px
from value_machine.quant import quarterly
from value_machine.quant import share_scale as ss

J = ss.judge


# ------------------------------------------------------------------ S20.2 table de decision

@pytest.mark.parametrize("sign", [1, -1])                   # perte : memes grandeurs
def test_mcd_is_rescaled(sign):
    v = J(716.4, net_income=sign * 8_563e6, eps=sign * 11.95, cover=712e6)
    assert v == ss.Verdict(716.4e6, "1e6", True)


@pytest.mark.parametrize(("k", "name"), [(-6, "1e-6"), (-3, "1e-3"), (3, "1e3"), (6, "1e6")])
def test_two_agreeing_proofs_rescale_each_way(k, name):
    tagged = 1e7 * 10.0 ** -k
    v = J(tagged, net_income=2e6, eps=0.2, cover=1.1e7)
    assert (v.scale, v.verified, v.suspect) == (name, True, False)
    assert v.value == pytest.approx(1e7)


KEEP = [
    (2e6, 2.0, 1.1e6, True),        # E = 0, C = 0
    (2e6, 2.0, None, True),         # E = 0 seule
    (None, None, 1.1e6, True),      # C = 0 seule
    (2e6, 2.0, 1.1e9, True),        # page de garde seule en cause
    (None, None, None, False),      # aucun avis
    (1.9e4, 0.019, None, False),    # BPA sous 0,02 $
    (-2e6, 2.0, None, True),        # signes opposes : grandeurs seulement
    (0.0, 2.0, None, False),
    (2e6, 0.0, None, False),
    (6e7, 2.0, None, False),        # rapport 30 : sans avis
    (None, None, 3e7, False),       # page de garde a 30x : sans avis
    (None, None, 0.0, False),
]


@pytest.mark.parametrize(("ni", "eps", "cover", "verified"), KEEP)
def test_the_tag_is_kept(ni, eps, cover, verified):
    assert J(1e6, net_income=ni, eps=eps, cover=cover) == ss.Verdict(1e6, None, verified)


@pytest.mark.parametrize(("ni", "eps", "cover"), [
    (None, None, 1e9),              # page de garde seule
    (2e9, 2.0, 1e6),                # resultat net / BPA contredit par la page de garde
    (2e9, 2.0, 1e12),               # deux echelles differentes
    (0.4e9, 0.4, None),             # |BPA| < 1 $ : preuve trop grossiere seule
    (2e9, 2.0, None),               # exacte, mais seule (S21.1)
    (2e9, 2.0, 3e7),                # page de garde sans avis
    (2e3, 2.0, None),               # 1/1000 sans page de garde : le resultat net peut etre en milliers
])
def test_an_unproven_scale_is_unknown(ni, eps, cover):
    assert J(1e6, net_income=ni, eps=eps, cover=cover) == ss.Verdict(None, None, False, True)


def test_the_windows():
    assert J(1e6, net_income=2e6 * 2.9, eps=2.0, cover=None).verified
    assert not J(1e6, net_income=2e6 * 3.1, eps=2.0, cover=None).verified
    assert J(1e6, net_income=2e6 / 2.9, eps=2.0, cover=None).verified
    assert not J(1e6, net_income=2e6 / 3.1, eps=2.0, cover=None).verified
    assert J(1e6, net_income=None, eps=None, cover=4.9e6).verified
    assert not J(1e6, net_income=None, eps=None, cover=5.1e6).verified
    assert J(1e6, net_income=None, eps=None, cover=1e6 / 4.9).verified
    assert not J(1e6, net_income=None, eps=None, cover=1e6 / 5.1).verified


def test_fitness_champs_one_share_is_never_multiplied():
    """20-F 2024 : 1 action imprimee, BPA en milliers, 15 000 000 en page de garde (fausse correction de S20)."""
    v = J(1.0, net_income=663_000, eps=663.0, cover=15_000_000)
    assert (v.value, v.suspect) == (None, True)


def test_smallest_usable_eps_and_non_positive_tag():
    assert J(1e6, net_income=2e4, eps=0.02, cover=None).verified
    assert J(0.0, net_income=2e6, eps=2.0, cover=1e6) == ss.Verdict(0.0, None, False)
    assert J(-5.0, net_income=2e6, eps=2.0, cover=1e6) == ss.Verdict(-5.0, None, False)


# ------------------------------------------------------------------ faits synthetiques

Y, F1, F2 = date(2023, 12, 31), date(2024, 2, 22), date(2025, 2, 22)


def _f(tag, value, *, accn="A1", filed=F1, end=Y, start=date(2023, 1, 1), unit="USD", tax="us-gaap", form="10-K"):
    return tax, px.Fact(tag=tag, unit=unit, value=value, start=start, end=end, filed=filed, accession=accn,
                        form=form, fiscal_year=end.year, fiscal_period="FY")


def _cf(*facts):
    out: dict = {}
    for tax, f in facts:
        out.setdefault((tax, f.tag), {}).setdefault(f.unit, []).append(f)
    return px.CompanyFacts(cik=1, name="X", facts=out)


def _filing(shares, ni, eps, cover=None, **kw):
    out = [_f(nz.DILUTED_SHARES_TAG, shares, unit="shares", **kw)] if shares is not None else []
    out += [_f("NetIncomeLoss", ni, **kw)] if ni is not None else []
    out += [_f(nz.EPS_DILUTED_TAG, eps, unit="USD/shares", **kw)] if eps is not None else []
    for c in cover or ():
        out.append(_f(px.COVER_SHARES_TAG, c, unit="shares", tax="dei", **{**kw, "end": date(2024, 1, 31), "start": None}))
    return out


def _year(cf):
    return nz.diluted_shares_by_year(cf, ends_to_filing={Y: ("A1", F1)})[Y]


def test_the_cover_of_the_same_filing_is_used():
    r = _year(_cf(*_filing(732.3, 8_468.8e6, 11.56, [721e6])))
    assert (r.value, r.method, r.raw_value, r.verified) == (732.3e6, "tagged_rescaled_1e6", 732.3, True)
    other = _filing(None, None, None, [721e6], accn="A9")
    r = _year(_cf(*_filing(732.3, None, None), *other))
    assert (r.value, r.method, r.verified) == (732.3, "tagged", False)         # autre depot : aucun avis


def test_one_cover_value_per_class_gives_no_opinion():
    cf = _cf(*_filing(1e6, None, None, [1e9, 2e9]))
    assert ss.cover_in_filing(cf, "A1") is None and _year(cf).value == 1e6
    old = _f(px.COVER_SHARES_TAG, 5.0, unit="shares", tax="dei", start=None, end=date(2020, 1, 1))
    assert ss.cover_in_filing(_cf(*_filing(None, None, None, [7.0]), old), "A1") == 7.0


def test_a_suspect_year_is_unknown_and_keeps_its_raw_value():
    r = _year(_cf(*_filing(1e6, None, None, [1e9])))
    assert (r.value, r.method, r.raw_value) == (None, ss.SUSPECT, 1e6)


def test_a_later_filing_replaces_a_suspect_tag_only_when_proven():
    first = _filing(1e6, None, None, [1e9])
    proven = _filing(1e9, None, None, [1.01e9], accn="A2", filed=F2)
    r = _year(_cf(*first, *proven))
    assert (r.value, r.method, r.filed) == (1e9, "tagged_later_filing", F2)
    r = _year(_cf(*first, *_filing(1e9, None, None, accn="A2", filed=F2)))
    assert (r.value, r.method) == (None, ss.SUSPECT)


def test_a_suspect_later_filing_keeps_its_reason_until_a_proven_one():
    """S21.2 : 10-K d'origine sans etiquette, suivant suspect."""
    bad = _filing(1e6, None, None, [1e9], accn="A2", filed=F2)
    r = _year(_cf(*bad))
    assert (r.value, r.method, r.raw_value, r.accession) == (None, ss.SUSPECT, 1e6, "A2")
    kw = dict(accn="A3", filed=date(2026, 2, 22))
    assert _year(_cf(*bad, *_filing(1e9, None, None, **kw))).method == ss.SUSPECT
    r = _year(_cf(*bad, *_filing(1e9, None, None, [1e9], **kw)))
    assert (r.value, r.method) == (1e9, "tagged_later_filing")


def test_a_later_filing_keeps_the_raw_value():
    later = _filing(98_471.0, -220e6, -2.2342, [1.0e8], accn="A2", filed=F2)
    r = _year(_cf(*_filing(None, None, None), *later))
    assert (r.value, r.method, r.raw_value) == (98_471_000.0, "tagged_rescaled_1e3_later_filing", 98_471.0)


def test_a_conflict_leaves_the_cover_as_the_only_proof():
    facts = [*_filing(1e6, 2e6, 2.0, [1.1e6]), _f("NetIncomeLoss", 3e6)]
    r = _year(_cf(*facts))
    assert (r.value, r.method, r.verified) == (1e6, "tagged", True)
    with pytest.raises(px.XbrlError):
        nz._shares_in_filing(_cf(*_filing(None, 2e6, 2.0), _f("NetIncomeLoss", 3e6)), Y, "A1", F1)


def test_a_conflict_in_a_later_filing_never_fails_a_suspect_issuer():
    later = [*_filing(None, 2e6, 2.0, accn="A2", filed=F2), _f("NetIncomeLoss", 3e6, accn="A2", filed=F2)]
    assert _year(_cf(*_filing(1e6, None, None, [1e9]), *later)).method == ss.SUSPECT


# ------------------------------------------------------------------ S20.3 trimestres

Q = {"start": date(2026, 7, 1), "end": date(2026, 9, 30), "filed": date(2026, 11, 6), "form": "10-Q", "accn": "Q3"}


def _quarter(*facts):
    cf = _cf(*facts)
    index = quarterly._index(cf, (quarterly.SHARES_TAG,), unit="shares", t=date(2026, 12, 10))
    return quarterly._shares_value(cf, index, {"Q3": 2.0}, {}, date(2026, 1, 1), 3, Q["start"], Q["end"])


def test_a_quarter_is_rescaled_before_the_split_factor():
    v, latest, reason = _quarter(*_filing(708.3, 2_280e6, 3.219, [706e6], **Q))
    assert (v.value, v.method, v.sources) == (708.3e6, "reported_3m_rescaled_1e6", ("Q3",))
    assert (latest, reason) == (1_416.6e6, None)


def test_a_suspect_quarter_is_unknown_with_its_reason():
    v, latest, reason = _quarter(*_filing(1e6, None, None, [1e9], **Q))
    assert (v.value, v.reason, latest, reason) == (None, ss.SUSPECT, None, ss.SUSPECT)


def test_a_correct_quarter_is_unchanged_and_ignores_cumulative_income():
    cumul = _f("NetIncomeLoss", 9e9, **{**Q, "start": date(2026, 1, 1)})
    v, latest, _ = _quarter(*_filing(1e6, 2e6, 2.0, [1e6], **Q), cumul)
    assert (v.value, v.method, latest) == (1e6, "reported_3m", 2e6)


def test_a_quarterly_conflict_gives_no_opinion():
    cf = _cf(*_filing(1e6, 2e6, 2.0, **Q), _f("NetIncomeLoss", 3e6, **Q))
    kw = dict(unit="USD", start=Q["start"], end=Q["end"], accession="Q3")
    assert ss.unique_value(cf, ("NetIncomeLoss", "ProfitLoss"), **kw) is None
    assert ss.unique_value(_cf(), ("NetIncomeLoss",), **kw) is None


def test_income_of_another_period_or_filing_is_ignored():
    kw = dict(unit="USD", start=Q["start"], end=Q["end"], accession="Q3")
    for other in ({"accn": "Q2"}, {"start": date(2026, 1, 1)}, {"end": date(2026, 9, 29)}):
        assert ss.unique_value(_cf(_f("NetIncomeLoss", 9e9, **{**Q, **other})), ("NetIncomeLoss",), **kw) is None
    assert ss.unique_value(_cf(_f("NetIncomeLoss", 9e9, **Q)), ("ProfitLoss", "NetIncomeLoss"), **kw) == 9e9


def test_valuation_names_suspect_shares():
    missing, suspect = pit.MarketCap(None, reason="missing_shares"), nz.SharesResult(None, ss.SUSPECT)
    assert pipeline.name_suspect_shares(missing, suspect).reason == "shares_scale_suspect"
    assert pipeline.name_suspect_shares(missing, nz.SharesResult(None, "unavailable")) is missing
    assert pipeline.name_suspect_shares(missing, None) is missing
    given = pit.MarketCap(1e9)
    assert pipeline.name_suspect_shares(given, suspect) is given


def test_row_reason():
    def row(shares, **values):
        return f10.FinancialYear(Y, values, shares=shares)
    assert f10.shares_reason(row(None, diluted_shares_latest_basis=1.0)) is None
    assert f10.shares_reason(row(nz.SharesResult(None, ss.SUSPECT))) == ss.SUSPECT
    assert f10.shares_reason(row(nz.SharesResult(5.0, "tagged"), diluted_shares=5.0)) == "split_factor_unknown"
    assert f10.shares_reason(row(None)) == "not_reported"


# ------------------------------------------------------------------ S19.2

def test_a_year_filed_before_its_close_is_dropped():
    ends = [date(2022, 12, 31), date(2023, 12, 31)]
    originals = {date(2022, 12, 31): ("A", date(2023, 4, 28)), date(2023, 12, 31): ("B", date(2023, 4, 28))}
    assert f10.closed_before_filing(ends, originals) == [date(2022, 12, 31)]


def test_a_year_filed_on_its_close_day_is_kept():
    e = date(2023, 12, 31)
    assert f10.closed_before_filing([e], {e: ("A", e)}) == [e]


def test_order_is_kept():
    ends = [date(2020, 12, 31), date(2021, 12, 31), date(2022, 12, 31)]
    originals = {e: ("A", date(e.year + 1, 3, 1)) for e in ends}
    assert f10.closed_before_filing(ends, originals) == ends


# ------------------------------------------------------------------ S19.3

def test_a_tiny_computed_cap_for_a_real_issuer_is_refused():
    cap = pipeline.guard_implausible_cap(pit.MarketCap(202_239.72, date(2026, 12, 9), 1.0), "alpaca", 25.0e9)
    assert (cap.value, cap.reason) == (None, "implausible_market_cap")
    assert (cap.price_day, cap.split_factor) == (date(2026, 12, 9), 1.0)


def test_the_guard_covers_the_price_path():
    cap = pipeline.guard_implausible_cap(pit.MarketCap(5.0e5), "user_price", 2.0e6)
    assert cap.reason == "implausible_market_cap"


def test_a_user_market_cap_is_used_as_is():
    cap = pit.MarketCap(10.0)
    assert pipeline.guard_implausible_cap(cap, "user_market_cap", 25.0e9) is cap


def test_the_guard_leaves_normal_and_missing_values_alone():
    big = pit.MarketCap(2.0e11)
    assert pipeline.guard_implausible_cap(big, "alpaca", 25.0e9) is big
    none = pit.MarketCap(None, reason="stale_shares")
    assert pipeline.guard_implausible_cap(none, "alpaca", 25.0e9) is none
    tiny_issuer = pit.MarketCap(5.0e5)
    assert pipeline.guard_implausible_cap(tiny_issuer, "alpaca", 8.0e5) is tiny_issuer     # CA <= 1 M$
    assert pipeline.guard_implausible_cap(tiny_issuer, "alpaca", None) is tiny_issuer


def test_the_threshold_is_strict_on_both_inputs():
    at = pit.MarketCap(1_000_000.0)
    assert pipeline.guard_implausible_cap(at, "alpaca", 25.0e9) is at
    assert pipeline.guard_implausible_cap(pit.MarketCap(999_999.0), "alpaca", 1_000_000.0).value == 999_999.0
    assert pipeline.guard_implausible_cap(pit.MarketCap(999_999.0), "alpaca", 1_000_001.0).value is None
