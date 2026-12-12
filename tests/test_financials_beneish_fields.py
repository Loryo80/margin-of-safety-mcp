"""financials_10y : creances, immobilisations nettes, depreciation et SG&A, avec leurs replis
(REGISTER "Serveur MCP 0.1.9", point 1).

Le test de bout en bout lit msft_companyfacts.json.gz et msft_filings.json (fabrique
issuer_offline) : les champs de service ne sortent jamais de vm_financials.
"""
from __future__ import annotations

import json
from datetime import date

import pytest
from mcp_helpers import call
from test_financials_10y import _cf

from value_machine.quant import financials_10y as f10
from value_machine.quant import parser_xbrl as px

E1, E2 = "2024-12-31", "2025-12-31"
F1, F2 = ("2025-02-10", "2024-01-01", "k24"), ("2026-02-10", "2025-01-01", "k25")
REV = {"Revenues": [(90, E1, *F1), (100, E2, *F2)]}
BASE = {**REV,
        "OperatingIncomeLoss": [(20, E1, *F1), (25, E2, *F2)],
        "NetCashProvidedByUsedInOperatingActivities": [(30, E1, *F1), (35, E2, *F2)],
        "LiabilitiesCurrent": [(40, E1, "2025-02-10", None, "k24"), (45, E2, "2026-02-10", None, "k25")]}
SERVICE_FIELDS = ("depreciation_and_amortization", "selling_marketing", "general_admin")
ROU_TAG = "PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetAfterAccumulatedDepreciationAndAmortization"


def _flow(tag, *vals):
    """Une valeur annuelle par exercice (E1, E2), chacune dans son 10-K d'origine."""
    return {tag: [(v, e, *f) for v, (e, f) in zip(vals, ((E1, F1), (E2, F2)))]}


def _instant(tag, *vals):
    """Un solde de cloture par exercice (E1, E2), chacun dans son 10-K d'origine."""
    return {tag: [(v, e, f[0], None, f[2]) for v, (e, f) in zip(vals, ((E1, F1), (E2, F2)))]}


def test_beneish_fields_and_concepts():
    assert f10.BENEISH_FIELDS == ("receivables", "ppe_net", "depreciation", "sga")
    assert f10.CONCEPTS["receivables"] == (["AccountsReceivableNetCurrent", "ReceivablesNetCurrent"],
                                           "USD", "instant")
    assert f10.CONCEPTS["ppe_net"] == (["PropertyPlantAndEquipmentNet", ROU_TAG], "USD", "instant")      # S32.9
    assert f10.CONCEPTS["depreciation"] == (["Depreciation"], "USD", "flow")
    assert f10.CONCEPTS["sga"] == (["SellingGeneralAndAdministrativeExpense"], "USD", "flow")
    assert f10.CONCEPTS["depreciation_and_amortization"] == (
        ["DepreciationDepletionAndAmortization", "DepreciationAndAmortization"], "USD", "flow")
    assert f10.CONCEPTS["selling_marketing"] == (["SellingAndMarketingExpense"], "USD", "flow")
    assert f10.CONCEPTS["general_admin"] == (["GeneralAndAdministrativeExpense"], "USD", "flow")
    for name in (*f10.BENEISH_FIELDS, *SERVICE_FIELDS):
        assert name in f10._ISOLATED_CONFLICT_FIELDS
    # comportement 0.1.8 inchange
    assert f10._ISOLATED_CONFLICT_FIELDS[:7] == ("preferred_stock", *f10.CAPITAL_FIELDS, *f10.SCORE_FIELDS)


def test_beneish_fields_read_point_in_time():
    cf = _cf({**REV, **_instant("AccountsReceivableNetCurrent", 11, 12), **_instant("PropertyPlantAndEquipmentNet", 70, 80),
              **_flow("Depreciation", 6, 7), **_flow("SellingGeneralAndAdministrativeExpense", 20, 22)})
    rows = f10.build_financials(cf, years=2)
    assert [(r["receivables"], r["ppe_net"], r["depreciation"], r["sga"]) for r in rows] == \
        [(11, 70, 6, 20), (12, 80, 7, 22)]
    tags = {"receivables": "AccountsReceivableNetCurrent", "ppe_net": "PropertyPlantAndEquipmentNet",
            "depreciation": "Depreciation", "sga": "SellingGeneralAndAdministrativeExpense"}
    for r in rows:
        for name, tag in tags.items():
            assert r.sources[name].tag == tag
            assert f10.field_reason(r, name) is None
        assert r.conflicts == ()
    assert rows[1].sources["receivables"].filed == date(2026, 2, 10)
    # deuxieme balise de la chaine des creances
    cf2 = _cf({**REV, **_instant("ReceivablesNetCurrent", 11, 12)})
    assert [r["receivables"] for r in f10.build_financials(cf2, years=2)] == [11, 12]
    # as_of : le 10-K FY2025 n'est pas encore depose ; une creance FY2024 taguee plus tard non plus
    late = _cf({**REV, "AccountsReceivableNetCurrent": [(12, E2, "2026-02-10", None, "k25"),
                                                        (11, E1, "2026-02-10", None, "k25")]})
    [r] = f10.build_financials(late, years=1, as_of=date(2025, 6, 30))
    assert r.fiscal_year_end == date(2024, 12, 31)
    assert r["receivables"] is None and f10.field_reason(r, "receivables") == "not_reported"
    assert f10.build_financials(late, years=2)[0]["receivables"] == 11


def test_absent_fields_are_null_not_reported():
    rows = f10.build_financials(_cf(REV), years=2)
    for r in rows:
        for name in (*f10.BENEISH_FIELDS, *SERVICE_FIELDS):
            assert r[name] is None and name not in r.sources
        for name in f10.BENEISH_FIELDS:
            assert f10.field_reason(r, name) == "not_reported"
        assert r.depreciation_method is None and r.sga_method is None


def test_depreciation_tagged():
    cf = _cf({**REV, **_flow("Depreciation", 6, 7), **_flow("DepreciationDepletionAndAmortization", 9, 10)})
    rows = f10.build_financials(cf, years=2)
    assert [(r["depreciation"], r.depreciation_method) for r in rows] == \
        [(6, "depreciation"), (7, "depreciation")]
    assert all(r.sources["depreciation"].tag == "Depreciation" for r in rows)


def test_depreciation_falls_back_to_da():
    cf = _cf({**REV, "DepreciationDepletionAndAmortization": [(7, E2, *F2)],
              **_flow("DepreciationAndAmortization", 5, 99)})
    rows = f10.build_financials(cf, years=2)
    # FY2024 : seconde balise de la chaine D&A ; FY2025 : la premiere est preferee
    assert [(r["depreciation"], r.depreciation_method) for r in rows] == \
        [(5, "depreciation_and_amortization"), (7, "depreciation_and_amortization")]
    src = rows[1].sources["depreciation"]
    assert src.tag == "DepreciationDepletionAndAmortization" and src.value == 7
    assert f10.field_reason(rows[1], "depreciation") is None


def test_depreciation_present_never_uses_da():
    # FY2024 depreciation taguee, FY2025 non : methode par exercice
    cf = _cf({**REV, "Depreciation": [(6, E1, *F1)], **_flow("DepreciationDepletionAndAmortization", 9, 10)})
    rows = f10.build_financials(cf, years=2)
    assert [(r["depreciation"], r.depreciation_method) for r in rows] == \
        [(6, "depreciation"), (10, "depreciation_and_amortization")]
    assert rows[0].sources["depreciation"].tag == "Depreciation"


def test_depreciation_conflict_skips_da_fallback():
    cf = _cf({**REV, "Depreciation": [(6, E1, *F1), (7, E2, *F2), (8, E2, *F2)],
              **_flow("DepreciationDepletionAndAmortization", 9, 10)})
    rows = f10.build_financials(cf, years=2)
    assert [(r["depreciation"], r.depreciation_method) for r in rows] == [(None, None), (None, None)]
    assert all(f10.field_reason(r, "depreciation") == "tag_conflict" for r in rows)


def test_sga_tagged():
    cf = _cf({**REV, **_flow("SellingGeneralAndAdministrativeExpense", 20, 22),
              **_flow("SellingAndMarketingExpense", 1, 2), **_flow("GeneralAndAdministrativeExpense", 3, 4)})
    rows = f10.build_financials(cf, years=2)
    assert [(r["sga"], r.sga_method) for r in rows] == [(20, "tagged"), (22, "tagged")]
    assert all(r.sources["sga"].tag == "SellingGeneralAndAdministrativeExpense" for r in rows)


def test_sga_fallback_same_filing():
    cf = _cf({**REV, **_flow("SellingAndMarketingExpense", 25, 30), **_flow("GeneralAndAdministrativeExpense", 15, 20)})
    rows = f10.build_financials(cf, years=2)
    assert [(r["sga"], r.sga_method) for r in rows] == [(40, "selling_plus_ga"), (50, "selling_plus_ga")]
    for r in rows:
        src = r.sources["sga"]
        assert src.accession == r.sources["revenue"].accession
        assert f10.field_reason(r, "sga") is None


@pytest.mark.parametrize("late_tag", ["SellingAndMarketingExpense", "GeneralAndAdministrativeExpense"])
def test_sga_fallback_refuses_other_filing(late_tag):
    # CA FY2025 dans k25 ; une partie FY2025 taguee seulement dans un depot posterieur (k26)
    other = ({"SellingAndMarketingExpense", "GeneralAndAdministrativeExpense"} - {late_tag}).pop()
    cf = _cf({**REV, late_tag: [(25, E1, *F1), (30, E2, "2027-02-10", "2025-01-01", "k26")],
              **_flow(other, 15, 20)})
    rows = f10.build_financials(cf, years=2)
    assert (rows[0]["sga"], rows[0].sga_method) == (40, "selling_plus_ga")
    assert rows[1]["sga"] is None and rows[1].sga_method is None
    assert "sga" not in rows[1].sources
    assert f10.field_reason(rows[1], "sga") == "not_reported"


@pytest.mark.parametrize("tag", ["SellingAndMarketingExpense", "GeneralAndAdministrativeExpense"])
def test_sga_fallback_needs_both_parts(tag):
    rows = f10.build_financials(_cf({**REV, **_flow(tag, 25, 30)}), years=2)
    for r in rows:
        assert r["sga"] is None and r.sga_method is None and "sga" not in r.sources
        assert f10.field_reason(r, "sga") == "not_reported"


def test_sga_part_conflict_skips_fallback():
    cf = _cf({**REV, "SellingAndMarketingExpense": [(25, E1, *F1), (30, E2, *F2), (31, E2, *F2)],
              **_flow("GeneralAndAdministrativeExpense", 15, 20)})
    rows = f10.build_financials(cf, years=2)
    assert [(r["sga"], r.sga_method) for r in rows] == [(None, None), (None, None)]
    assert all("selling_marketing" in r.conflicts for r in rows)


def test_sga_conflict_skips_fallback():
    cf = _cf({**REV, "SellingGeneralAndAdministrativeExpense": [(40, E1, *F1), (50, E2, *F2), (51, E2, *F2)],
              **_flow("SellingAndMarketingExpense", 25, 30), **_flow("GeneralAndAdministrativeExpense", 15, 20)})
    rows = f10.build_financials(cf, years=2)
    assert [(r["sga"], r.sga_method) for r in rows] == [(None, None), (None, None)]
    assert all(f10.field_reason(r, "sga") == "tag_conflict" for r in rows)


def test_ppe_reads_the_finance_lease_rou_tag_with_its_own_method():
    # S32.9 : l'ancienne regle (0.1.9) ignorait cette balise ; elle est lue, etiquetee, jamais melangee a l'etroite
    rows = f10.build_financials(_cf({**REV, **_instant(ROU_TAG, 70, 80)}), years=2)
    assert [(r["ppe_net"], r.ppe_method) for r in rows] == [(70, "ppe_net_incl_finance_lease_rou"),
                                                            (80, "ppe_net_incl_finance_lease_rou")]


def test_ppe_narrow_tag_wins_at_equal_filing_and_is_labelled():
    rows = f10.build_financials(_cf({**REV, **_instant("PropertyPlantAndEquipmentNet", 60, 65),
                                     **_instant(ROU_TAG, 70, 80)}), years=2)
    assert [(r["ppe_net"], r.ppe_method) for r in rows] == [(60, "ppe_net"), (65, "ppe_net")]


def test_ppe_absent_stays_not_reported():
    rows = f10.build_financials(_cf({**REV}), years=2)
    assert all(r["ppe_net"] is None and r.ppe_method is None and f10.field_reason(r, "ppe_net") == "not_reported" for r in rows)


_CONFLICTS = {
    "receivables": ("AccountsReceivableNetCurrent", "instant"),
    "ppe_net": ("PropertyPlantAndEquipmentNet", "instant"),
    "depreciation": ("Depreciation", "flow"),
    "sga": ("SellingGeneralAndAdministrativeExpense", "flow"),
    "depreciation_and_amortization": ("DepreciationDepletionAndAmortization", "flow"),
    "selling_marketing": ("SellingAndMarketingExpense", "flow"),
    "general_admin": ("GeneralAndAdministrativeExpense", "flow"),
}


@pytest.mark.parametrize("name", list(_CONFLICTS))
def test_conflict_on_beneish_field_is_isolated(name):
    tag, kind = _CONFLICTS[name]
    start = (lambda s: s) if kind == "flow" else (lambda s: None)
    clean = f10.build_financials(_cf(BASE), years=2)
    # FY2024 sain, FY2025 : un tag, deux valeurs pour la meme periode dans le meme depot
    conflict = {tag: [(3, E1, "2025-02-10", start("2024-01-01"), "k24"),
                      (4, E2, "2026-02-10", start("2025-01-01"), "k25"),
                      (5, E2, "2026-02-10", start("2025-01-01"), "k25")]}
    rows = f10.build_financials(_cf({**BASE, **conflict}), years=2)
    assert len(rows) == 2
    for r, c in zip(rows, clean):
        assert r[name] is None and name not in r.sources
        assert name in r.conflicts
        if name in f10.BENEISH_FIELDS:
            assert f10.field_reason(r, name) == "tag_conflict"
        assert r.fiscal_year_end == c.fiscal_year_end
        assert r.values == c.values
        assert r.sources == c.sources
        assert r.depreciation_method is None and r.sga_method is None
        assert r.known_at == c.known_at
    with pytest.raises(px.XbrlError, match="^conflict"):
        f10.build_financials(_cf({**BASE, **conflict}), years=1, amendment5=False)


# ------------------------------------------------------------------ vm_financials (MSFT)

async def test_service_fields_absent_from_detailed_output(issuer_offline):
    issuer_offline("MSFT")
    r = await call("vm_financials", {"ticker": "MSFT", "response_format": "detailed"})
    assert not r.is_error, r.content
    payload = r.structured_content
    text = json.dumps(payload)
    for name in SERVICE_FIELDS:
        assert name not in text
    rows = payload["rows"]
    assert rows
    for row in rows:
        assert not set(SERVICE_FIELDS) & set(row["values"])
        assert not set(SERVICE_FIELDS) & set(row["sources"])
        assert not set(SERVICE_FIELDS) & set(row["conflicts"])


def test_known_at_ignores_service_facts():
    # un fait de service depose apres tous les faits utilises ne deplace pas known_at
    late = ("2026-06-01", "2025-01-01", "k25b")
    extra = {"DepreciationDepletionAndAmortization": [(9, E2, *late)],
             "SellingAndMarketingExpense": [(3, E2, *late)],
             "GeneralAndAdministrativeExpense": [(4, E2, *late)]}
    # depreciation et SG&A taguees : les trois faits de service restent dans sources, inutilises
    used = {**REV, **_flow("Depreciation", 6, 7), **_flow("SellingGeneralAndAdministrativeExpense", 20, 22)}
    base = f10.build_financials(_cf(used), years=2)
    rows = f10.build_financials(_cf({**used, **extra}), years=2)
    assert all(name in rows[1].sources for name in SERVICE_FIELDS)
    assert rows[1].sources["selling_marketing"].filed == date(2026, 6, 1)
    assert [r.known_at for r in rows] == [r.known_at for r in base]
    assert rows[1].known_at == date(2026, 2, 10)

def test_receivables_method_names_the_tag():
    """REGISTER 0.1.9 precision : la balise retenue des creances est rendue comme methode."""
    rows = f10.build_financials(_cf({**REV, **_instant("AccountsReceivableNetCurrent", 11, 12)}), years=2)
    assert [r.receivables_method for r in rows] == ["accounts_receivable"] * 2
    rows = f10.build_financials(_cf({**REV, **_instant("ReceivablesNetCurrent", 11, 12)}), years=2)
    assert [r.receivables_method for r in rows] == ["receivables_total"] * 2
    # changement de balise d'un exercice a l'autre : chaque exercice garde la sienne
    mixed = _cf({**REV, "AccountsReceivableNetCurrent": [(11, E1, "2025-02-10", None, "k24")],
                 "ReceivablesNetCurrent": [(12, E2, "2026-02-10", None, "k25")]})
    assert [r.receivables_method for r in f10.build_financials(mixed, years=2)] == \
        ["accounts_receivable", "receivables_total"]
    # creances inconnues : methode null
    [r] = f10.build_financials(_cf(REV), years=1)
    assert r["receivables"] is None and r.receivables_method is None

def test_receivables_conflict_gives_null_method():
    """Conflit de balise sur les creances : valeur et methode null pour tous les exercices."""
    conflict = {"AccountsReceivableNetCurrent": [(3, E1, "2025-02-10", None, "k24"),
                                                 (4, E2, "2026-02-10", None, "k25"),
                                                 (5, E2, "2026-02-10", None, "k25")]}
    for r in f10.build_financials(_cf({**BASE, **conflict}), years=2):
        assert r["receivables"] is None and r.receivables_method is None
        assert f10.field_reason(r, "receivables") == "tag_conflict"


def test_beneish_never_compares_two_ppe_definitions():
    # S32.9 : un exercice a l'immobilisation etroite, le suivant a la balise longue -> mixed_methods
    from types import SimpleNamespace as NS

    from value_machine.quant import scores
    narrow = NS(ppe_method="ppe_net", depreciation_method="depreciation")
    wide = NS(ppe_method="ppe_net_incl_finance_lease_rou", depreciation_method="depreciation")

    def ratio(_r):
        return 2.0, None
    mixed = scores._change(wide, narrow, ratio, method="ppe_method")
    assert mixed.value is None and mixed.reason == "mixed_methods"
    same = scores._change(wide, wide, ratio, method="ppe_method")
    assert same.value == 1.0 and same.reason is None
    # DEPI : les deux methodes comptent ; une seule qui differe suffit
    dep = scores._change(wide, NS(ppe_method="ppe_net_incl_finance_lease_rou", depreciation_method="other"), ratio,
                         prior_on_top=True, method=("depreciation_method", "ppe_method"))
    assert dep.reason == "mixed_methods"


def test_ppe_priority_is_by_tag_not_by_filing_date():
    # S32.9 : la balise longue vient d'un depot PLUS ANCIEN (F1) que l'etroite de E2 (F2) : l'etroite gagne quand meme en E2
    narrow_e2 = {"PropertyPlantAndEquipmentNet": [(65, E2, F2[0], None, F2[2])]}
    older_rou_e2 = {ROU_TAG: [(70, E1, F1[0], None, F1[2]), (80, E2, "2026-01-05", None, "k25-early")]}
    cf = _cf({**REV, **narrow_e2, **older_rou_e2})
    rows = f10.build_financials(cf, years=2)
    assert [(r["ppe_net"], r.ppe_method) for r in rows] == [(70, "ppe_net_incl_finance_lease_rou"), (65, "ppe_net")]
