"""quarterly : trimestres fiscaux des flux reconstitues depuis les companyfacts (REGISTER 0.1.6).

Cas synthetiques, une regle par test : squelette ancre sur les cumuls de chiffre d'affaires,
fenetres de duree, cumul = debut d'exercice, ordre des methodes, meme balise, premiere valeur
deposee, point-in-time, conflit, absence (jamais 0), exercice de 52/53 semaines.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from value_machine.quant import parser_xbrl as px
from value_machine.quant import quarterly as q

D = date
REV = "RevenueFromContractWithCustomerExcludingAssessedTax"
NI = "NetIncomeLoss"

S24, E24 = D(2024, 1, 1), D(2024, 12, 31)
S25, E25 = D(2025, 1, 1), D(2025, 12, 31)
ENDS24 = (D(2024, 3, 31), D(2024, 6, 30), D(2024, 9, 30), E24)
ENDS25 = (D(2025, 3, 31), D(2025, 6, 30), D(2025, 9, 30), E25)
FIL24 = (D(2024, 4, 30), D(2024, 7, 30), D(2024, 10, 30), D(2025, 2, 10))
FIL25 = (D(2025, 4, 30), D(2025, 7, 30), D(2025, 10, 30), D(2026, 2, 10))
FY_BOTH = [(S24, E24), (S25, E25)]
T_LATE = D(2026, 3, 1)


# ------------------------------------------------------------------ helpers

def acc(filed: date) -> str:
    return f"acc-{filed.isoformat()}"


def e(tag, val, start, end, filed, form="10-Q", accn=None):
    return (tag, {"val": val, "start": start.isoformat(), "end": end.isoformat(),
                  "filed": filed.isoformat(), "form": form, "accn": accn or acc(filed),
                  "fy": None, "fp": None})


def cf_with(entries, unit="USD") -> px.CompanyFacts:
    tags: dict[str, list[dict]] = {}
    for tag, o in entries:
        tags.setdefault(tag, []).append(o)
    return px.load_company_facts({
        "cik": 1, "entityName": "Test Co",
        "facts": {"us-gaap": {t: {"label": t, "units": {unit: os}} for t, os in tags.items()}},
    })


def year_flow(tag, s, quarter_vals, ends, filings, *, with_annual=True):
    """Cumuls 3, 6, 9 mois (10-Q) commencant a s, puis l'exercice (10-K)."""
    out, cum = [], 0
    for k in range(3):
        cum += quarter_vals[k]
        out.append(e(tag, cum, s, ends[k], filings[k]))
    if with_annual:
        out.append(e(tag, sum(quarter_vals), s, ends[3], filings[3], form="10-K"))
    return out


def world():
    return (year_flow(REV, S24, [10, 11, 12, 13], ENDS24, FIL24)
            + year_flow(REV, S25, [20, 21, 22, 23], ENDS25, FIL25))


def by_q(quarters):
    return {(qq.fiscal_year_start.year, qq.fiscal_quarter): qq for qq in quarters}


# ------------------------------------------------------------------ squelette

def test_skeleton_from_revenue_cumulatives():
    out = q.quarters(cf_with(world()), fiscal_years=FY_BOTH, t=T_LATE)
    assert [(x.fiscal_year_start, x.fiscal_quarter) for x in out] == [(S25, k) for k in (1, 2, 3, 4)]
    assert [x.period_end for x in out] == list(ENDS25)
    assert [x.period_start for x in out] == [S25, D(2025, 4, 1), D(2025, 7, 1), D(2025, 10, 1)]
    assert [x.values["revenue"].value for x in out] == [20, 21, 22, 23]
    assert set(out[0].values) == set(q.FLOW_FIELDS) | {q.SHARES_FIELD}


def test_q4_only_once_annual_is_filed():
    # 10-K de 2025 non depose a t : le dernier trimestre est le T3, meme si l'exercice est connu
    t = D(2026, 1, 15)
    out = q.quarters(cf_with(world()), fiscal_years=FY_BOTH, t=t)
    assert [(x.fiscal_year_start.year, x.fiscal_quarter) for x in out] == [
        (2024, 4), (2025, 1), (2025, 2), (2025, 3)]


def test_other_fields_never_create_quarters():
    facts = world() + [e(NI, 5, S25, D(2025, 5, 31), D(2025, 6, 15))]  # 5 mois : hors squelette
    out = q.quarters(cf_with(facts), fiscal_years=FY_BOTH, t=T_LATE)
    assert [x.period_end for x in out] == list(ENDS25)


@pytest.mark.parametrize("k, days, accepted", [
    (1, 79, False), (1, 80, True), (1, 100, True), (1, 101, False),
    (2, 164, False), (2, 165, True), (2, 200, True), (2, 201, False),
    (3, 247, False), (3, 248, True), (3, 290, True), (3, 291, False),
])
def test_duration_windows(k, days, accepted):
    normal = {1: D(2025, 3, 31), 2: D(2025, 6, 30)}
    facts = [e(REV, 46, S24, E24, D(2025, 2, 10), form="10-K")]
    for j in range(1, k):
        facts.append(e(REV, 10 * j, S25, normal[j], D(2025, 4, 30) + timedelta(days=90 * (j - 1))))
    end = S25 + timedelta(days=days)
    facts.append(e(REV, 99, S25, end, end + timedelta(days=30)))
    out = q.quarters(cf_with(facts), fiscal_years=[(S24, E24)], t=T_LATE)
    found = any(x.fiscal_quarter == k and x.period_end == end for x in out)
    assert found is accepted


# Exercice de 52 semaines en periodes 4-4-4-4 de 12 semaines au premier trimestre (Costco, PepsiCo, AutoZone,
# Domino's) : cumuls de 83, 167 et 251 jours (REGISTER 0.1.21, S29.4).
S12, PRIOR12 = D(2025, 12, 28), (D(2024, 12, 29), D(2025, 12, 27))
END12 = (D(2026, 3, 21), D(2026, 6, 13), D(2026, 9, 5))


def _twelve_week_facts(*, with_3m):
    facts = [e(REV, 10, S12, END12[0], D(2026, 4, 30)), e(REV, 21, S12, END12[1], D(2026, 7, 30)),
             e(REV, 33, S12, END12[2], D(2026, 10, 29))]
    if with_3m:
        facts.append(e(REV, 99, D(2026, 3, 22), END12[1], D(2026, 7, 30)))
    return facts


def test_twelve_week_quarters():
    out = q.quarters(cf_with(_twelve_week_facts(with_3m=False)), fiscal_years=[PRIOR12], t=D(2026, 11, 15))
    assert [(x.fiscal_quarter, x.period_end) for x in out] == [(1, END12[0]), (2, END12[1]), (3, END12[2])]
    v = [x.values["revenue"] for x in out]
    assert [(x.value, x.method) for x in v] == [(10, "reported_3m"), (11, "ytd_difference"), (12, "ytd_difference")]
    out = q.quarters(cf_with(_twelve_week_facts(with_3m=True)), fiscal_years=[PRIOR12], t=D(2026, 11, 15))
    assert [(x.values["revenue"].value, x.values["revenue"].method) for x in out][1] == (99, "reported_3m")


def test_start_up_period_never_dated():
    # periodes de 112 et 204 jours (exercice de demarrage, changement de cloture) : aucun trimestre invente
    facts = [e(REV, 10, S12, S12 + timedelta(days=112), D(2026, 5, 1)),
             e(REV, 21, S12, S12 + timedelta(days=204), D(2026, 8, 1))]
    assert q.quarters(cf_with(facts), fiscal_years=[PRIOR12], t=D(2026, 11, 15)) == []


@pytest.mark.parametrize("days, accepted", [(349, False), (350, True), (380, True), (381, False)])
def test_annual_window_for_q4(days, accepted):
    fy_end = S25 + timedelta(days=days)
    facts = [e(REV, 46, S24, E24, D(2025, 2, 10), form="10-K"),
             e(REV, 20, S25, D(2025, 3, 31), D(2025, 4, 30)),
             e(REV, 41, S25, D(2025, 6, 30), D(2025, 7, 30)),
             e(REV, 63, S25, D(2025, 9, 30), D(2025, 10, 30)),
             e(REV, 86, S25, fy_end, fy_end + timedelta(days=40), form="10-K")]
    out = q.quarters(cf_with(facts), fiscal_years=[(S24, E24), (S25, fy_end)], t=D(2027, 1, 1))
    assert out[-1].fiscal_quarter == (4 if accepted else 3)


def test_cumulative_must_start_at_fiscal_year_start():
    # 2025 : cumuls commencant a S+1 -> ni cumul, ni 3 mois du T1 (le T1 commence a S)
    s1 = S25 + timedelta(days=1)
    facts = (year_flow(REV, S24, [10, 11, 12, 13], ENDS24, FIL24)
             + year_flow(REV, s1, [20, 21, 22, 23], ENDS25, FIL25, with_annual=False))
    out = q.quarters(cf_with(facts), fiscal_years=[(S24, E24)], t=T_LATE)
    assert [x.fiscal_year_start for x in out] == [S24] * 4
    assert out[-1].period_end == E24
    # sans cumuls 2024 : aucun trimestre
    late = [e(REV, 46, S24, E24, FIL24[3], form="10-K")] + facts[4:]
    assert q.quarters(cf_with(late), fiscal_years=[(S24, E24)], t=T_LATE) == []


def _without(facts, start, end):
    return [f for f in facts if not (f[1]["start"] == start and f[1]["end"] == end)]


def test_missing_q1_breaks_the_chain():
    # sans cumul 3 mois de 2025, T1 et T2 2025 ne sont pas dates ; T3 l'est (fin du 6 mois
    # connue). La suite finit a l'ancre (T3 2025) et s'arrete au trou : jamais 2024 seul.
    facts = _without(world(), "2025-01-01", "2025-03-31")
    out = q.quarters(cf_with(facts), fiscal_years=[(S24, E24)], t=D(2025, 11, 30))
    assert [(x.fiscal_year_start.year, x.fiscal_quarter) for x in out] == [(2025, 3)]
    assert out[0].period_start == D(2025, 7, 1)


def test_quarters_returned_are_contiguous():
    # sans cumul 9 mois de 2024, T3 et T4 2024 manquent : T1-T2 2024 ne sont pas colles a 2025
    facts = _without(world(), "2024-01-01", "2024-09-30")
    out = q.quarters(cf_with(facts), fiscal_years=[(S24, E24)], t=D(2025, 8, 1))
    assert [(x.fiscal_year_start.year, x.fiscal_quarter) for x in out] == [(2025, 1), (2025, 2)]


def test_annual_year_without_3m_never_returns_older_run():
    # exercice 2025 connu (10-K depose) sans cumul 3 mois, t au T1 2026 : ancre = fin 2025.
    # Rendu : T3-T4 2025 seulement, jamais les 4 trimestres de 2024 (TTM perime).
    facts = _without(world(), "2025-01-01", "2025-03-31")
    out = q.quarters(cf_with(facts), fiscal_years=FY_BOTH, t=D(2026, 3, 1))
    assert [(x.fiscal_year_start.year, x.fiscal_quarter) for x in out] == [(2025, 3), (2025, 4)]
    assert out[-1].period_end == E25
    # sans cumul 3, 6 ni 9 mois : fin du T3 inconnue, le T4 de l'ancre n'est pas date -> rien
    facts = _without(_without(facts, "2025-01-01", "2025-06-30"), "2025-01-01", "2025-09-30")
    out = q.quarters(cf_with(facts), fiscal_years=FY_BOTH, t=D(2026, 3, 1))
    assert out == []


def test_in_progress_year_6m_without_3m_returns_nothing():
    # exercice en cours : 6 mois depose, pas de 3 mois -> ancre = fin du 6 mois, non datee
    facts = _without(world(), "2025-01-01", "2025-03-31")
    out = q.quarters(cf_with(facts), fiscal_years=[(S24, E24)], t=D(2025, 8, 1))
    assert out == []


def test_only_quarterly_and_annual_forms():
    # un cumul 9 mois lu dans un autre formulaire (ici 8-K) n'est ni un cumul ni une valeur
    facts = [f for f in world() if not (f[1]["start"] == "2025-01-01" and f[1]["end"] == "2025-09-30")]
    facts.append(e(REV, 63, S25, D(2025, 9, 30), FIL25[2], form="8-K"))
    out = q.quarters(cf_with(facts), fiscal_years=[(S24, E24)], t=D(2025, 12, 1))
    assert out[-1].period_end == D(2025, 6, 30)


# ------------------------------------------------------------------ methodes

def test_method_order():
    facts = world() + [e(REV, 99, D(2025, 4, 1), D(2025, 6, 30), FIL25[1])]
    qs = by_q(q.quarters(cf_with(facts), fiscal_years=FY_BOTH, t=T_LATE))
    q1, q2, q3, q4 = (qs[(2025, k)].values["revenue"] for k in (1, 2, 3, 4))
    assert (q1.value, q1.method, q1.sources) == (20, "reported_3m", (acc(FIL25[0]),))
    assert (q2.value, q2.method, q2.sources) == (99, "reported_3m", (acc(FIL25[1]),))
    assert (q3.value, q3.method, q3.sources) == (22, "ytd_difference", (acc(FIL25[2]), acc(FIL25[1])))
    assert (q4.value, q4.method, q4.sources) == (23, "fy_minus_9m", (acc(FIL25[3]), acc(FIL25[2])))
    assert q4.reason is None

    # sans 3 mois publie : difference des cumuls
    qs = by_q(q.quarters(cf_with(world()), fiscal_years=FY_BOTH, t=T_LATE))
    assert (qs[(2025, 2)].values["revenue"].value, qs[(2025, 2)].values["revenue"].method) == (
        21, "ytd_difference")

    # T4 publie sur 3 mois dans le 10-K : prioritaire sur exercice - 9 mois
    facts = world() + [e(REV, 77, D(2025, 10, 1), E25, FIL25[3], form="10-K")]
    v = by_q(q.quarters(cf_with(facts), fiscal_years=FY_BOTH, t=T_LATE))[(2025, 4)].values["revenue"]
    assert (v.value, v.method) == (77, "reported_3m")


LATE_6M = D(2025, 8, 20)      # 10-Q/A : cumul 6 mois de la balise d'origine, apres le 10-Q du T2
LATE_FY = D(2026, 2, 20)      # 10-K/A : exercice de la balise d'origine, apres le 10-K


def _mixed_6m():
    """Cumul 6 mois 2025 depose d'abord sous "Revenues" (3 et 9 mois sous REV)."""
    facts = [f for f in world() if not (f[1]["start"] == "2025-01-01" and f[1]["end"] == "2025-06-30")]
    return facts + [e("Revenues", 41, S25, D(2025, 6, 30), FIL25[1])]


def _mixed_fy():
    """Exercice 2025 depose d'abord sous "Revenues" (9 mois sous REV)."""
    facts = [f for f in world() if not (f[1]["start"] == "2025-01-01" and f[1]["end"] == "2025-12-31")]
    return facts + [e("Revenues", 86, S25, E25, FIL25[3], form="10-K")]


def test_mixed_first_filed_uses_same_tag_pair():
    # aucune balise ne porte les deux cumuls : mixed_tags
    qs = by_q(q.quarters(cf_with(_mixed_6m()), fiscal_years=FY_BOTH, t=T_LATE))
    for k in (2, 3):
        v = qs[(2025, k)].values["revenue"]
        assert (v.value, v.reason, v.method) == (None, "mixed_tags", None)
    assert qs[(2025, 4)].values["revenue"].value == 23  # exercice et 9 mois : meme balise

    # la balise d'origine porte aussi le cumul 6 mois (depot plus tardif <= T) : paire REV
    facts = _mixed_6m() + [e(REV, 41, S25, D(2025, 6, 30), LATE_6M, form="10-Q/A")]
    qs = by_q(q.quarters(cf_with(facts), fiscal_years=FY_BOTH, t=T_LATE))
    q2, q3 = (qs[(2025, k)].values["revenue"] for k in (2, 3))
    assert (q2.value, q2.reason, q2.method, q2.sources) == (
        21, None, "ytd_difference", (acc(LATE_6M), acc(FIL25[0])))
    assert (q3.value, q3.reason, q3.method, q3.sources) == (
        22, None, "ytd_difference", (acc(FIL25[2]), acc(LATE_6M)))


def test_fy_minus_9m_uses_same_tag_pair():
    # aucune balise ne porte l'exercice et le 9 mois : mixed_tags
    v = by_q(q.quarters(cf_with(_mixed_fy()), fiscal_years=FY_BOTH, t=T_LATE))[(2025, 4)].values["revenue"]
    assert (v.value, v.reason) == (None, "mixed_tags")

    facts = _mixed_fy() + [e(REV, 86, S25, E25, LATE_FY, form="10-K/A")]
    v = by_q(q.quarters(cf_with(facts), fiscal_years=FY_BOTH, t=T_LATE))[(2025, 4)].values["revenue"]
    assert (v.value, v.reason, v.method, v.sources) == (
        23, None, "fy_minus_9m", (acc(LATE_FY), acc(FIL25[2])))


def test_same_tag_pair_choice_oldest_latest_filing_then_chain_order():
    # "Revenues" porte aussi le 9 mois (60, depose le 2026-02-20) ; REV porte aussi
    # l'exercice (86, depose le 2026-02-25) : le depot le plus tardif de "Revenues" est le
    # plus ancien -> paire "Revenues" (86 - 60)
    rev_9m = e("Revenues", 60, S25, D(2025, 9, 30), LATE_FY, form="10-Q/A")
    facts = _mixed_fy() + [rev_9m, e(REV, 86, S25, E25, D(2026, 2, 25), form="10-K/A")]
    v = by_q(q.quarters(cf_with(facts), fiscal_years=FY_BOTH, t=T_LATE))[(2025, 4)].values["revenue"]
    assert (v.value, v.method, v.sources) == (26, "fy_minus_9m", (acc(FIL25[3]), acc(LATE_FY)))

    # meme depot le plus tardif (2026-02-20) : ordre de la chaine -> REV (86 - 63)
    facts = _mixed_fy() + [rev_9m, e(REV, 86, S25, E25, LATE_FY, form="10-K/A",
                                     accn="acc-rev-fy")]
    v = by_q(q.quarters(cf_with(facts), fiscal_years=FY_BOTH, t=T_LATE))[(2025, 4)].values["revenue"]
    assert (v.value, v.method, v.sources) == (23, "fy_minus_9m", ("acc-rev-fy", acc(FIL25[2])))


def test_same_tag_pair_point_in_time():
    # t entre le 10-Q du T2 et le 10-Q/A qui porte le 6 mois sous REV : paire pas encore connue
    facts = _mixed_6m() + [e(REV, 41, S25, D(2025, 6, 30), LATE_6M, form="10-Q/A")]
    out = q.quarters(cf_with(facts), fiscal_years=[(S24, E24)], t=LATE_6M - timedelta(days=1))
    v = out[-1].values["revenue"]
    assert out[-1].period_end == D(2025, 6, 30)
    assert (v.value, v.reason) == (None, "mixed_tags")
    out = q.quarters(cf_with(facts), fiscal_years=[(S24, E24)], t=LATE_6M)
    assert (out[-1].values["revenue"].value, out[-1].values["revenue"].method) == (21, "ytd_difference")


def test_same_tag_pair_with_conflict_is_tag_conflict():
    # la paire retenue (REV) a un conflit sur le 6 mois : tag_conflict, jamais un repli
    facts = _mixed_6m() + [e(REV, 41, S25, D(2025, 6, 30), LATE_6M, form="10-Q/A"),
                           e(REV, 44, S25, D(2025, 6, 30), LATE_6M, form="10-Q/A")]
    qs = by_q(q.quarters(cf_with(facts), fiscal_years=FY_BOTH, t=T_LATE))
    for k in (2, 3):
        v = qs[(2025, k)].values["revenue"]
        assert (v.value, v.reason, v.method) == (None, "tag_conflict", None)


def test_same_tag_pair_when_first_filed_term_is_in_conflict():
    # le 6 mois depose d'abord sous "Revenues" est en conflit (2 valeurs, meme depot) et les
    # balises du premier depot different ; REV porte proprement les deux cumuls : paire REV
    facts = _mixed_6m() + [e("Revenues", 44, S25, D(2025, 6, 30), FIL25[1]),
                           e(REV, 41, S25, D(2025, 6, 30), LATE_6M, form="10-Q/A")]
    qs = by_q(q.quarters(cf_with(facts), fiscal_years=FY_BOTH, t=T_LATE))
    q2, q3 = (qs[(2025, k)].values["revenue"] for k in (2, 3))
    assert (q2.value, q2.reason, q2.method, q2.sources) == (
        21, None, "ytd_difference", (acc(LATE_6M), acc(FIL25[0])))
    assert (q3.value, q3.reason, q3.method, q3.sources) == (
        22, None, "ytd_difference", (acc(FIL25[2]), acc(LATE_6M)))

    # idem pour le Q4 : l'exercice conflictuel sous "Revenues", REV porte exercice et 9 mois
    facts = _mixed_fy() + [e("Revenues", 90, S25, E25, FIL25[3], form="10-K"),
                           e(REV, 86, S25, E25, LATE_FY, form="10-K/A")]
    v = by_q(q.quarters(cf_with(facts), fiscal_years=FY_BOTH, t=T_LATE))[(2025, 4)].values["revenue"]
    assert (v.value, v.reason, v.method, v.sources) == (
        23, None, "fy_minus_9m", (acc(LATE_FY), acc(FIL25[2])))


# ------------------------------------------------------------------ point-in-time

def test_first_filed_and_point_in_time():
    amended = e(REV, 500, S25, D(2025, 6, 30), D(2025, 8, 15), form="10-Q/A")
    cf = cf_with(world() + [amended])

    v = by_q(q.quarters(cf, fiscal_years=FY_BOTH, t=T_LATE))[(2025, 2)].values["revenue"]
    assert (v.value, v.sources) == (21, (acc(FIL25[1]), acc(FIL25[0])))

    # t entre le 10-Q du T2 et celui du T3 : 4 trimestres finissant au T2 2025
    out = q.quarters(cf, fiscal_years=[(S24, E24)], t=D(2025, 8, 1))
    assert [(x.fiscal_year_start.year, x.fiscal_quarter) for x in out] == [
        (2024, 3), (2024, 4), (2025, 1), (2025, 2)]
    assert [x.values["revenue"].value for x in out] == [12, 13, 20, 21]
    assert out[-1].period_end == D(2025, 6, 30)

    # le jour meme du depot : connu (filed <= t)
    out = q.quarters(cf, fiscal_years=[(S24, E24)], t=FIL25[2])
    assert out[-1].period_end == D(2025, 9, 30)
    out = q.quarters(cf, fiscal_years=[(S24, E24)], t=FIL25[2] - timedelta(days=1))
    assert out[-1].period_end == D(2025, 6, 30)


def test_tag_conflict_nulls_one_field():
    facts = (world() + year_flow(NI, S24, [1, 2, 3, 4], ENDS24, FIL24)
             + year_flow(NI, S25, [5, 6, 7, 8], ENDS25, FIL25)
             + [e(NI, 999, S25, D(2025, 6, 30), FIL25[1])])  # meme depot, autre valeur
    qs = by_q(q.quarters(cf_with(facts), fiscal_years=FY_BOTH, t=T_LATE))
    v = qs[(2025, 2)].values["net_income"]
    assert (v.value, v.reason, v.method) == (None, "tag_conflict", None)
    assert qs[(2025, 2)].values["revenue"].value == 21
    assert qs[(2025, 1)].values["net_income"].value == 5
    assert qs[(2025, 4)].values["net_income"].value == 8


def test_not_reported_and_never_zero():
    out = q.quarters(cf_with(world()), fiscal_years=FY_BOTH, t=T_LATE)
    for x in out:
        for field in ("operating_income", "net_income", "ocf", "capex"):
            v = x.values[field]
            assert (v.value, v.reason, v.method, v.sources) == (None, "not_reported", None, ())


def test_52_53_week_year():
    s_prev, e_prev = D(2024, 1, 1), D(2024, 12, 29)
    s = e_prev + timedelta(days=1)
    e1, e2, e3 = s + timedelta(days=98), s + timedelta(days=189), s + timedelta(days=280)
    facts = [e(REV, 100, s_prev, e_prev, D(2025, 2, 20), form="10-K"),
             e(REV, 30, s, e1, e1 + timedelta(days=30)),
             e(REV, 61, s, e2, e2 + timedelta(days=30)),
             e(REV, 93, s, e3, e3 + timedelta(days=30))]
    out = q.quarters(cf_with(facts), fiscal_years=[(s_prev, e_prev)], t=T_LATE)
    assert [(x.fiscal_quarter, x.period_start, x.period_end) for x in out] == [
        (1, s, e1), (2, e1 + timedelta(days=1), e2), (3, e2 + timedelta(days=1), e3)]
    assert [x.values["revenue"].value for x in out] == [30, 31, 32]


def test_no_quarters():
    only_annual = [e(REV, 46, S24, E24, D(2025, 2, 10), form="10-K")]
    assert q.quarters(cf_with(only_annual), fiscal_years=[(S24, E24)], t=T_LATE) == []
    assert q.quarters(cf_with(world()), fiscal_years=[], t=T_LATE) == []


# ------------------------------------------------------------------ actions, TTM, bloc

SH = q.SHARES_TAG
EPS = "EarningsPerShareDiluted"


def cf_units(entries_by_unit) -> px.CompanyFacts:
    facts: dict[str, dict] = {}
    for unit, entries in entries_by_unit.items():
        for tag, o in entries:
            facts.setdefault(tag, {"label": tag, "units": {}})["units"].setdefault(unit, []).append(o)
    return px.load_company_facts({"cik": 1, "entityName": "Test Co", "facts": {"us-gaap": facts}})


def shares_world(vals=(100, 101, 102, 103), *, eps=True, drop=(), reprint=True):
    """CA 2024-2025 + actions de 3 mois sur 2025 (vals) ; BPA annuel pour les facteurs."""
    shares = [e(SH, v, a, b, f) for v, a, b, f in zip(
        vals, (S25, D(2025, 4, 1), D(2025, 7, 1), D(2025, 10, 1)), ENDS25, FIL25, strict=True)]
    shares = [x for i, x in enumerate(shares) if i not in drop]
    by_unit = {"USD": world(), "shares": shares}
    if eps:
        # le 10-K 2025 reimprime le BPA 2024 : lien prouve (S42.2), facteur 1 pour les deux depots
        comparative = [e(EPS, 1.0, S24, E24, FIL25[3], form="10-K")] if reprint else []
        by_unit["USD/shares"] = [e(EPS, 1.0, S24, E24, FIL24[3], form="10-K"), *comparative,
                                 e(EPS, 1.0, S25, E25, FIL25[3], form="10-K")]
    return by_unit


def test_shares_only_reported_3m():
    # 3 mois du T2 absent, cumul 6 mois present : non derivable ; T1 (3 mois) publie
    facts = shares_world(drop=(1,))
    facts["shares"].append(e(SH, 99, S25, ENDS25[1], FIL25[1]))
    qs = by_q(q.quarters(cf_units(facts), fiscal_years=FY_BOTH, t=T_LATE))
    v = qs[(2025, 2)].values[q.SHARES_FIELD]
    assert (v.value, v.reason, v.method, v.sources) == (None, "not_derivable_from_cumulative", None, ())
    assert qs[(2025, 2)].diluted_shares_latest_basis is None
    v1 = qs[(2025, 1)].values[q.SHARES_FIELD]
    assert (v1.value, v1.method, v1.sources) == (100.0, "reported_3m", (acc(FIL25[0]),))
    # rien du tout : not_reported
    v3 = by_q(q.quarters(cf_units(shares_world(drop=(2,))), fiscal_years=FY_BOTH,
                         t=T_LATE))[(2025, 3)].values[q.SHARES_FIELD]
    assert (v3.value, v3.reason) == (None, "not_reported")


def test_shares_latest_basis_uses_source_filing_factor():
    qs = by_q(q.quarters(cf_units(shares_world()), fiscal_years=FY_BOTH, t=T_LATE))
    assert qs[(2025, 1)].diluted_shares_latest_basis == 100.0
    # sans BPA annuel : facteur inconnu -> None, la valeur publiee reste
    out = q.quarters(cf_units(shares_world(eps=False)), fiscal_years=FY_BOTH, t=T_LATE)
    assert all(x.diluted_shares_latest_basis is None for x in out)
    assert out[0].values[q.SHARES_FIELD].value == 100.0


def test_unproven_split_link_never_defaults_to_one():
    # S42.2.4 : le 10-K 2025 ne reimprime rien du 10-K 2024 : lien non prouve, facteur None pour le
    # 10-K 2024 ; les 10-Q deposes entre les deux n'ont pas de base etablie (jamais 1 par defaut)
    qs = by_q(q.quarters(cf_units(shares_world(reprint=False)), fiscal_years=FY_BOTH, t=T_LATE))
    assert (qs[(2025, 1)].diluted_shares_latest_basis, qs[(2025, 1)].diluted_shares_latest_basis_reason) == (
        None, "split_basis_unknown")
    assert qs[(2025, 1)].values[q.SHARES_FIELD].value == 100.0


def test_split_factor_unknown_reason_reaches_the_ttm():
    # sans depot annuel a BPA : facteur inconnu, raison propre (pas not_reported), jusqu'au TTM
    b = _block(shares_world(eps=False), fy=[(S24, E24)], t=D(2025, 11, 15))
    last = b.quarters[-1]
    assert (last.values[q.SHARES_FIELD].value, last.diluted_shares_latest_basis,
            last.diluted_shares_latest_basis_reason) == (102.0, None, "split_factor_unknown")
    v = b.ttm.values[q.SHARES_FIELD]
    assert (v.value, v.reason) == (None, "split_factor_unknown")


def _split_in_fy25_10k(extra_usd=(), extra_shares=()):
    """Split 2:1 montre pour la premiere fois par le 10-K FY25 (BPA FY24 retraite 4.0 -> 2.0) :
    facteur du 10-K FY24 = 2, du 10-K FY25 = 1."""
    facts = shares_world(eps=False)
    facts["USD"] = [*facts["USD"], *extra_usd]
    facts["shares"] = [*facts["shares"], *extra_shares]
    facts["USD/shares"] = [
        e(EPS, 4.0, S24, E24, FIL24[3], form="10-K"),
        e(EPS, 2.0, S24, E24, FIL25[3], form="10-K"),
        e(EPS, 2.2, S25, E25, FIL25[3], form="10-K")]
    return facts


def test_shares_latest_basis_unknown_between_split_and_annual_filing():
    # amendement 1 : 10-Q 2025 entre le 10-K FY24 (facteur 2) et le 10-K FY25 (facteur 1),
    # connu a T : base inconnue, valeur publiee rendue, aucun faux saut
    b = _block(_split_in_fy25_10k())
    qs = by_q(b.quarters)
    for k, v in zip((1, 2, 3), (100.0, 101.0, 102.0), strict=True):
        x = qs[(2025, k)]
        assert x.values[q.SHARES_FIELD].value == v
        assert (x.diluted_shares_latest_basis, x.diluted_shares_latest_basis_reason) == (
            None, "split_basis_unknown")
    assert b.warnings == ()


def test_shares_latest_basis_before_the_split_filing_is_known():
    # T avant le 10-K FY25 : aucun split connu, 10-Q en base du 10-K FY24 (facteur 1)
    qs = by_q(q.quarters(cf_units(_split_in_fy25_10k()), fiscal_years=[(S24, E24)],
                         t=D(2025, 11, 15)))
    assert [qs[(2025, k)].diluted_shares_latest_basis for k in (1, 2, 3)] == [100.0, 101.0, 102.0]
    assert all(qs[(2025, k)].diluted_shares_latest_basis_reason is None for k in (1, 2, 3))


def test_shares_latest_basis_after_last_annual_filing_unaffected():
    # 10-Q du T1 2026 depose apres le 10-K FY25 : aucun depot annuel apres lui, facteur 1
    s26, e26, f26 = D(2026, 1, 1), D(2026, 3, 31), D(2026, 4, 30)
    facts = _split_in_fy25_10k(extra_usd=[e(REV, 30, s26, e26, f26)],
                               extra_shares=[e(SH, 104, s26, e26, f26)])
    b = _block(facts, t=D(2026, 5, 15))
    last = b.quarters[-1]
    assert (last.period_end, last.diluted_shares_latest_basis,
            last.diluted_shares_latest_basis_reason) == (e26, 104.0, None)
    v = b.ttm.values[q.SHARES_FIELD]
    assert (v.value, v.method) == (104.0, "latest_quarter")
    assert by_q(b.quarters)[(2025, 3)].diluted_shares_latest_basis_reason == "split_basis_unknown"


def _block(by_unit, *, t=T_LATE, annual=None, form="10-K", fy=FY_BOTH):
    return q.quarterly_block(cf_units(by_unit), fiscal_years=fy, t=t, last_annual_form=form,
                             annual_shares_latest_basis={E25: 555.0} if annual is None else annual)


def test_ttm_is_sum_of_four():
    b = _block(shares_world())
    v = b.ttm.values["revenue"]
    assert (v.value, v.method, v.reason) == (20 + 21 + 22 + 23, "sum_of_4_quarters", None)
    assert len(set(v.sources)) == 4
    ni = b.ttm.values["net_income"]
    assert (ni.value, ni.reason, ni.method) == (None, "incomplete_quarters", None)
    full = shares_world()
    full["USD"] = world() + year_flow(NI, S25, [1, 2, 3, 4], ENDS25, FIL25)
    assert _block(full).ttm.values["net_income"].value == 10
    # un trimestre null (T2 : ni 3 mois ni cumul 6 mois) : TTM null
    gap = shares_world()
    gap["USD"] = world() + [x for i, x in enumerate(year_flow(NI, S25, [1, 2, 3, 4], ENDS25, FIL25))
                            if i != 1]
    assert _block(gap).ttm.values["net_income"].reason == "incomplete_quarters"


def test_ttm_shares_latest_quarter_or_fiscal_year():
    # dernier trimestre = T4 : moyenne de l'exercice, meme sans actions des trimestres anterieurs
    v = _block(shares_world(drop=(0, 1))).ttm.values[q.SHARES_FIELD]
    assert (v.value, v.method, v.reason, v.sources) == (555.0, "fiscal_year_weighted_average", None, ())
    nb = _block(shares_world(), annual={E25: None})
    assert nb.ttm.values[q.SHARES_FIELD].reason == "not_reported"
    # dernier trimestre = T2 : actions du T2, base recente
    b2 = _block(shares_world(drop=(0,)), t=D(2025, 8, 15))
    assert b2.quarters[-1].fiscal_quarter == 2
    v2 = b2.ttm.values[q.SHARES_FIELD]
    assert (v2.value, v2.method, v2.sources) == (101.0, "latest_quarter", (acc(FIL25[1]),))


@pytest.mark.parametrize("last, expected", [(119, ()), (120, ("share_count_jump",))])
def test_share_count_jump_warning(last, expected):
    assert _block(shares_world(vals=(100, 100, 100, last))).warnings == expected


def test_share_count_jump_falling_and_unknown_pairs():
    assert _block(shares_world(vals=(120, 100, 100, 100))).warnings == ("share_count_jump",)
    # le trimestre inconnu coupe la paire : pas d'avertissement
    assert _block(shares_world(vals=(100, 100, 100, 150), drop=(2,))).warnings == ()


def test_foreign_and_empty_reasons():
    b = _block(shares_world(), form="20-F")
    assert (b.quarters, b.ttm, b.reason, b.warnings) == ((), None, "foreign_annual_filer", ())
    empty = _block({"USD": [e(REV, 46, S24, E24, D(2025, 2, 10), form="10-K")]}, fy=[(S24, E24)])
    assert (empty.quarters, empty.ttm, empty.reason) == ((), None, "no_quarterly_data")
    ok = _block(shares_world())
    assert ok.reason is None and len(ok.quarters) == 4


def test_ttm_period_bounds():
    b = _block(shares_world())
    assert (b.ttm.period_start, b.ttm.period_end) == (S25, E25)
    # moins de 4 trimestres : bornes des trimestres rendus, flux null
    short = shares_world()
    short["USD"] = [x for x in world() if not (x[1]["start"] == "2025-01-01" and x[1]["end"] == "2025-03-31")]
    b2 = _block(short)
    assert len(b2.quarters) == 2  # sans fin de T1, T2 n'est pas date
    assert (b2.ttm.period_start, b2.ttm.period_end) == (D(2025, 7, 1), E25)
    assert b2.ttm.values["revenue"].reason == "incomplete_quarters"


# ------------------------------------------------------------------ balise unique du CA (0.1.13, B7)

REVS = "Revenues"
LATER = timedelta(days=1)


def _two_tags():
    """Exercice 2025 dans deux balises, memes periodes : contrats (T4 = 23, exercice 86, deposes
    d'abord) et balise corrigee (T4 = 40, exercice 103, deposee un jour plus tard)."""
    return (world()
            + year_flow(REVS, S25, [20, 21, 22, 40], ENDS25, tuple(f + LATER for f in FIL25)))


def test_revenue_tag_reads_q4_as_fiscal_year_minus_nine_months_in_that_tag():
    out = q.quarters(cf_with(_two_tags()), fiscal_years=FY_BOTH, t=T_LATE, revenue_tag=REVS)
    assert [x.values["revenue"].value for x in out] == [20, 21, 22, 40]
    q4 = out[-1].values["revenue"]
    assert q4.method == "fy_minus_9m"
    assert q4.sources == (acc(FIL25[3] + LATER), acc(FIL25[2] + LATER))      # jamais un depot de la balise de contrats


def test_without_revenue_tag_results_are_unchanged():
    cf = cf_with(_two_tags())
    default = q.quarters(cf, fiscal_years=FY_BOTH, t=T_LATE)
    assert [x.values["revenue"].value for x in default] == [20, 21, 22, 23]
    assert q.quarters(cf, fiscal_years=FY_BOTH, t=T_LATE, revenue_tag=None) == default
    # la balise corrigee seule ne change rien : sans revenue_tag, la chaine du contrat decide
    assert default == q.quarters(cf_with(world()), fiscal_years=FY_BOTH, t=T_LATE)


def test_revenue_tag_never_falls_back_to_the_contract_tag():
    cf = cf_with(world())                                   # aucun fait dans REVS
    out = q.quarters(cf, fiscal_years=FY_BOTH, t=T_LATE, revenue_tag=REVS)
    assert [x.period_end for x in out] == list(ENDS25)       # dates : la chaine habituelle sert encore
    assert [(x.values["revenue"].value, x.values["revenue"].reason) for x in out] == [(None, "not_reported")] * 4
    b = q.quarterly_block(cf, fiscal_years=FY_BOTH, t=T_LATE, last_annual_form="10-K",
                          annual_shares_latest_basis={}, revenue_tag=REVS)
    assert (b.ttm.values["revenue"].value, b.ttm.values["revenue"].reason) == (None, q.INCOMPLETE)


def test_revenue_tag_values_come_from_that_tag_only_while_dates_use_both():
    short = [x for x in year_flow(REVS, S25, [20, 21, 22, 40], ENDS25, FIL25, with_annual=False)][:2]
    cf = cf_with(world() + short)                           # REVS : seulement les cumuls 3 et 6 mois
    out = q.quarters(cf, fiscal_years=FY_BOTH, t=T_LATE, revenue_tag=REVS)
    assert [x.period_end for x in out] == list(ENDS25)       # squelette et ancre : REVS et chaine habituelle
    assert [x.values["revenue"].value for x in out] == [20, 21, None, None]
    assert [x.values["revenue"].reason for x in out] == [None, None, "not_reported", "not_reported"]


def test_revenue_tag_leaves_the_other_fields_exactly_as_without_it():
    """10-Q tagues seulement en contrats, balise corrigee seulement annuelle : le resultat net, etc.
    gardent leurs valeurs ; le CA est null (jamais la balise de contrats)."""
    ni = year_flow(NI, S25, [1, 2, 3, 4], ENDS25, FIL25)
    cf = cf_with(world() + ni + [e(REVS, 103, S25, E25, FIL25[3] + LATER, form="10-K")])
    base = q.quarters(cf, fiscal_years=FY_BOTH, t=T_LATE)
    out = q.quarters(cf, fiscal_years=FY_BOTH, t=T_LATE, revenue_tag=REVS)
    assert [x.values["net_income"].value for x in base] == [1, 2, 3, 4]
    for a, b in zip(base, out, strict=True):
        assert (a.period_start, a.period_end) == (b.period_start, b.period_end)
        assert {k: v for k, v in a.values.items() if k != "revenue"} == {k: v for k, v in b.values.items() if k != "revenue"}
        assert b.values["revenue"].value is None
    blk = q.quarterly_block(cf, fiscal_years=FY_BOTH, t=T_LATE, last_annual_form="10-K",
                            annual_shares_latest_basis={}, revenue_tag=REVS)
    assert blk.ttm.values["net_income"].value == 10 and blk.ttm.values["revenue"].value is None


def test_quarterly_block_passes_the_revenue_tag_to_the_ttm():
    cf = cf_with(_two_tags())
    kw = {"fiscal_years": FY_BOTH, "t": T_LATE, "last_annual_form": "10-K", "annual_shares_latest_basis": {}}
    assert q.quarterly_block(cf, revenue_tag=REVS, **kw).ttm.values["revenue"].value == 20 + 21 + 22 + 40
    assert q.quarterly_block(cf, **kw).ttm.values["revenue"].value == 20 + 21 + 22 + 23


# ------------------------------------------------------------------ SBC et flux de tresorerie libre (0.1.19, S24)

SBC = "ShareBasedCompensation"
OCF = "NetCashProvidedByUsedInOperatingActivities"
CAPEX = "PaymentsToAcquirePropertyPlantAndEquipment"


def fcf_world(*, ocf=(100, 110, 120, 130), capex=(30, 31, 32, 33), sbc=(5, 6, 7, 8)):
    facts = world()
    for tag, vals in ((OCF, ocf), (CAPEX, capex), (SBC, sbc)):
        if vals is not None:
            facts += year_flow(tag, S25, list(vals), ENDS25, FIL25)
    return facts


def _fcf_block(facts, **kw):
    return q.quarterly_block(cf_with(facts), fiscal_years=FY_BOTH, t=T_LATE, last_annual_form="10-K",
                             annual_shares_latest_basis={}, **kw)


def test_sbc_is_a_quarterly_flow_like_the_others():
    assert q.FLOW_CHAINS["sbc"] == ("ShareBasedCompensation", "AllocatedShareBasedCompensationExpense")
    b = _fcf_block(fcf_world())
    assert [x.values["sbc"].value for x in b.quarters] == [5, 6, 7, 8]
    assert [x.values["sbc"].method for x in b.quarters] == ["reported_3m", "ytd_difference", "ytd_difference", "fy_minus_9m"]
    assert b.ttm.values["sbc"].value == 26 and b.ttm.values["sbc"].method == q.SUM_OF_4


def test_sbc_absent_is_null_not_zero():
    b = _fcf_block(fcf_world(sbc=None))
    assert [(x.values["sbc"].value, x.values["sbc"].reason) for x in b.quarters] == [(None, q.NOT_REPORTED)] * 4
    assert (b.ttm.values["sbc"].value, b.ttm.values["sbc"].reason) == (None, q.INCOMPLETE)


def test_fcf_is_ocf_minus_capex_of_the_same_quarter():
    b = _fcf_block(fcf_world())
    assert [x.values["fcf"].value for x in b.quarters] == [70, 79, 88, 97]          # SBC non deduite
    v = b.quarters[0].values["fcf"]
    assert v.method == q.FCF_METHOD == "ocf_minus_capex" and v.reason is None
    assert v.sources == tuple(dict.fromkeys(b.quarters[0].values["ocf"].sources + b.quarters[0].values["capex"].sources))
    t = b.ttm.values["fcf"]
    assert (t.value, t.method) == (70 + 79 + 88 + 97, q.SUM_OF_4)


@pytest.mark.parametrize("missing", ["ocf", "capex"])
def test_fcf_is_null_when_an_input_is_missing(missing):
    b = _fcf_block(fcf_world(**{missing: None}))
    assert [(x.values["fcf"].value, x.values["fcf"].reason) for x in b.quarters] == [(None, q.MISSING_INPUT)] * 4
    assert (b.ttm.values["fcf"].value, b.ttm.values["fcf"].reason) == (None, q.INCOMPLETE)


def test_fcf_is_known_per_quarter_but_ttm_is_null_when_a_quarter_is_missing():
    short = year_flow(CAPEX, S25, [30, 31, 32, 33], ENDS25, FIL25, with_annual=False)[:2]     # cumuls 3 et 6 mois seulement
    b = _fcf_block(fcf_world(capex=None) + short)
    assert [x.values["fcf"].value for x in b.quarters] == [70, 79, None, None]
    assert [x.values["fcf"].reason for x in b.quarters] == [None, None, q.MISSING_INPUT, q.MISSING_INPUT]
    assert (b.ttm.values["fcf"].value, b.ttm.values["fcf"].reason) == (None, q.INCOMPLETE)


def test_fcf_is_null_when_the_capex_is_not_confirmed():
    b = _fcf_block(fcf_world(), capex_confirmed=False)
    assert [(x.values["fcf"].value, x.values["fcf"].reason) for x in b.quarters] == [(None, q.CAPEX_UNCONFIRMED)] * 4
    assert (b.ttm.values["fcf"].value, b.ttm.values["fcf"].reason) == (None, q.CAPEX_UNCONFIRMED)
    assert [x.values["capex"].value for x in b.quarters] == [30, 31, 32, 33]         # le capex trimestriel lui-meme ne change pas
    assert b.ttm.values["ocf"].value == 460 and b.ttm.values["capex"].value == 126


def test_capex_confirmed_defaults_to_true():
    assert _fcf_block(fcf_world()).ttm.values["fcf"].value == 334


# ------------------------------------------------------------------ une seule balise (0.1.19, S27)

AMORT = "AllocatedShareBasedCompensationExpense"
PRODUCTIVE = "PaymentsToAcquireProductiveAssets"


def test_value_carries_its_tag():
    b = _fcf_block(fcf_world())
    assert {x.values["sbc"].tag for x in b.quarters} == {SBC} and {x.values["capex"].tag for x in b.quarters} == {CAPEX}
    assert b.quarters[0].values["sbc"].method == "reported_3m"


def test_fcf_is_null_when_the_quarter_capex_tag_is_not_the_annual_one():
    facts = fcf_world(capex=None) + year_flow(PRODUCTIVE, S25, [30, 31, 32, 33], ENDS25, FIL25)
    b = _fcf_block(facts, capex_tag=CAPEX)
    assert [(x.values["fcf"].value, x.values["fcf"].reason) for x in b.quarters] == [(None, q.CAPEX_UNCONFIRMED)] * 4
    assert (b.ttm.values["fcf"].value, b.ttm.values["fcf"].reason) == (None, q.CAPEX_UNCONFIRMED)
    assert _fcf_block(facts, capex_tag=PRODUCTIVE).ttm.values["fcf"].value == 334          # meme balise : confirme


def _mixed_sbc():
    return fcf_world() + [
        e(AMORT, 60, D(2025, 4, 1), D(2025, 6, 30), FIL25[1]), e(AMORT, 70, D(2025, 7, 1), D(2025, 9, 30), FIL25[2])]


def test_sbc_ttm_is_null_when_the_quarters_use_two_tags():
    b = _fcf_block(_mixed_sbc())
    assert {x.values["sbc"].tag for x in b.quarters} == {SBC, AMORT}
    assert [x.values["sbc"].value for x in b.quarters] == [5, 60, 70, 8]                    # chaque trimestre garde sa valeur
    assert (b.ttm.values["sbc"].value, b.ttm.values["sbc"].reason) == (None, q.MIXED_TAGS)


def test_other_flows_keep_summing_across_tags():                                          # 0.1.6 : regle figee
    facts = [x for x in world() if x[0] != REV] + year_flow(REV, S25, [20, 21, 22, 23], ENDS25, FIL25)
    assert _fcf_block(facts + year_flow(NI, S25, [1, 2, 3, 4], ENDS25, FIL25)).ttm.values["net_income"].value == 10


# ------------------------------------------------------------------ signaux 0.1.22 (REGISTER S30.4, S30.5)

@pytest.mark.parametrize(("net_income", "operating_income", "expected"), [
    (112.2, 40.8, True),          # GOOGL T2 2026 (Md$)
    (62.6, 27.5, True),           # AMZN T2
    (30.255, 23.852, True),       # AMZN T1 2026 : 1,27x
    (26.8, 22.9, False),          # META T1 2026 : 1,17x, sous le seuil S32.2
    (38.458, 38.275, False),      # MSFT T2 2026 : 0,5 % d'ecart, faux positif de S30.4
    (30.0, 40.0, False),          # resultat net sous le resultat operationnel
    (40.0, 40.0, False),          # egalite : pas un ecart
    (50.0, 40.0, False),          # exactement 1,25x : pas au-dessus
    (50.01, 40.0, True),
    (-5.0, -10.0, False),         # perte : net > operationnel mais operationnel negatif
    (10.0, 0.0, False),           # resultat operationnel nul
    (10.0, -1.0, False),
    (None, 40.0, None),
    (40.0, None, None),
    (None, None, None),
])
def test_non_operating_gap(net_income, operating_income, expected):
    assert q.non_operating_gap(net_income, operating_income) is expected


@pytest.mark.parametrize(("net_income", "operating_income", "expected"), [
    (50.0, 40.0, 1.25), (30.0, 40.0, 0.75), (10.0, 0.0, None), (10.0, -1.0, None), (None, 40.0, None), (40.0, None, None),
])
def test_non_operating_ratio(net_income, operating_income, expected):
    assert q.non_operating_ratio(net_income, operating_income) == expected


@pytest.mark.parametrize(("fcf_ttm", "fcf_year", "expected"), [
    (-46.9, 7.7, True),            # AMZN : signes opposes
    (10.0, -10.0, True),
    (-10.0, 10.0, True),
    (28.649, 46.109, True),        # META 2026 : -38 %, non signale par S30.5
    (59.957, 66.987, False),       # MSFT : -10 %
    (19.747, 73.266, True),        # GOOGL
    (136.056, 136.056, False),     # AAPL
    (90.0, 100.0, False),          # ecart 10 sur 100
    (75.0, 100.0, True),           # ecart de 25 = exactement 25 % du plus grand
    (75.5, 100.0, False),          # 24,5 : sous le seuil
    (100.0, 75.0, True),           # symetrique
    (-5.0, -10.0, True),           # meme signe, ecart 5 sur 10 (50 %)
    (-9.0, -10.0, False),
    (0.0, 5.0, True),              # zero n'est pas un signe oppose, mais l'ecart est de 100 %
    (0.0, 0.0, False),             # deux flux nuls
    (None, 100.0, None),
    (90.0, None, None),
])
def test_ttm_differs(fcf_ttm, fcf_year, expected):
    assert q.ttm_differs(fcf_ttm, fcf_year) is expected


def test_signal_constants_frozen():
    assert q.TTM_DIFFERS_RATIO == 0.25
    assert q.NON_OPERATING_RATIO == 1.25
    assert q.NON_OPERATING_GAP == "non_operating_gap"
    assert q.TTM_DIFFERS == "ttm_differs_from_fiscal_year"


def _gap_quarters(pairs, shares=(None, None, None, None)):
    """Trimestres sans autre valeur que ``net_income`` et ``operating_income`` (couples de ``pairs``)."""
    out = []
    for k, ((ni, oi), sh) in enumerate(zip(pairs, shares, strict=True), start=1):
        vals = {"net_income": q.QValue(ni, None, "reported_3m", ()), "operating_income": q.QValue(oi, None, "reported_3m", ())}
        out.append(q.Quarter(date(2025, 1, 1), k, date(2025, 1, 1), date(2025, 3, 31), vals, sh))
    return out


def test_block_warnings_the_ttm_alone_can_trigger_the_gap():
    # un trimestre en perte operationnelle ne declenche pas, mais la somme des 12 mois oui : 26 contre 20 (S32.2 : > 1,25x)
    qs = _gap_quarters([(-5.0, -10.0), (10.0, 10.0), (10.0, 10.0), (10.0, 10.0)])
    ttm = {"net_income": q.QValue(26.0, None, "sum_of_4_quarters", ()), "operating_income": q.QValue(20.0, None, "sum_of_4_quarters", ())}
    assert q.block_warnings(qs, ttm) == ("non_operating_gap",)


def test_block_warnings_order_and_absence():
    flat = [(10.0, 10.0)] * 4
    ttm = {"net_income": q.QValue(40.0, None, "sum_of_4_quarters", ()), "operating_income": q.QValue(40.0, None, "sum_of_4_quarters", ())}
    assert q.block_warnings(_gap_quarters(flat), ttm) == ()
    jump = (100.0, 100.0, 300.0, 300.0)
    assert q.block_warnings(_gap_quarters([(20.0, 10.0)] + flat[1:], jump), ttm) == ("share_count_jump", "non_operating_gap")
