"""Chaine Phase 1 + CLI `vm flags`, hors reseau (seams : ticker, XBRL, historique 8-K)."""
from __future__ import annotations

import gzip
import json
from datetime import date
from pathlib import Path

import pytest

from value_machine import cli, pipeline
from value_machine.providers.sec_edgar import instance
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode
from value_machine.quant import parser_xbrl as px

FIXTURE = Path(__file__).parent / "fixtures" / "googl_companyfacts.json.gz"
FILINGS = (
    {"accession": "x1", "form": "8-K", "filing_date": "2026-01-10", "items": "4.02"},
    {"accession": "x2", "form": "8-K", "filing_date": "2016-06-01", "items": "2.02"},
    {"accession": "x3", "form": "8-K", "filing_date": "2025-03-01", "items": "4.01"},
)


@pytest.fixture
def offline(googl_offline):
    return googl_offline


def test_report_uses_an_opening_year_and_the_window_for_8k(offline):
    import asyncio
    rep = asyncio.run(pipeline.company_report("googl"))
    assert [r.fiscal_year_end.year for r in rep.rows] == list(range(2016, 2026))
    assert (rep.buffett.roic_total.n, rep.buffett.roic_total.n_missing) == (10, 0)
    assert offline["since"] == date(2016, 1, 2)                     # 31/12/2016 - 364 j
    assert rep.flags["non_reliance"].status == "raised"
    assert rep.flags["auditor_change"].status == "raised"


def test_as_of_sees_8k_filed_after_the_last_10k_but_not_after_as_of(offline):
    import asyncio
    rep = asyncio.run(pipeline.company_report("googl", as_of=date(2025, 6, 30)))
    assert rep.rows[-1].fiscal_year_end == date(2024, 12, 31)       # 10-K FY2024 depose 2025-02-05
    assert rep.flags["auditor_change"].status == "raised"           # 8-K du 2025-03-01 : connu
    assert rep.flags["non_reliance"].status == "clear"              # 8-K de 2026 : invisible


def test_cli_exit_1_on_raised_flags_with_ascii_output(offline, capsys):
    assert cli.main(["flags", "googl"]) == 1
    out = capsys.readouterr().out
    out.encode("ascii")
    assert "non_reliance                 raised" in out and "GOOGL - Alphabet Inc." in out


@pytest.mark.parametrize("exc,code", [
    (EdgarError(ErrorCode.UPSTREAM_ERROR, "SEC down"), 2),
    (EdgarError(ErrorCode.UNKNOWN_TICKER, "nope"), 3),
    (px.XbrlError("no annual revenue"), 3),
])
def test_cli_error_exit_codes(offline, monkeypatch, capsys, exc, code):
    async def boom(*a, **k):
        raise exc
    monkeypatch.setattr(pipeline, "company_report", boom)
    assert cli.main(["flags", "x"]) == code
    capsys.readouterr().out.encode("ascii")


def test_googl_reads_each_original_instance_at_most_once(offline):
    """Location-financement non courante taguee dans companyfacts : pas de lecture pour la dette.
    Seules les preferentielles non taguees (A5.4) lisent l'instance, une fois par 10-K d'origine."""
    import asyncio
    asyncio.run(pipeline.company_report("googl"))
    reads = offline.get("instances", [])
    assert len(reads) == len(set(reads))
    from value_machine.quant import financials_10y as f10
    cf = px.load_company_facts(json.loads(gzip.decompress(FIXTURE.read_bytes())))
    rows = f10.build_financials(cf, years=11)
    allowed = {r.original.accession for r in rows if r.original}
    assert reads and set(reads) <= allowed            # jamais une instance hors 10-K d'origine


def test_the_last_year_gap_is_filled_from_the_same_filing_instance(offline, monkeypatch):
    import asyncio

    from value_machine.quant import financials_10y as f10
    from value_machine.quant import normalizer as nz
    real = f10.build_financials

    def with_gap(*a, **k):
        rows = real(*a, **k)
        d = rows[-1].debt
        rows[-1].debt = nz.DebtResult(d.value, d.method, d.accession, d.filed, d.assumed_zero, None, 46_547e6)
        rows[-1].values["debt_noncurrent"] = None
        return rows

    async def inst(cik, accession):
        offline.setdefault("instances", []).append((cik, accession))
        end = date(2025, 12, 31)
        return [instance.InstanceFact("FinanceLeaseLiability", "us-gaap", v, "USD", None, end, dims)
                for v, dims in ((2_500e6, ()), (441e6, ((nz.BALANCE_SHEET_LOCATION_AXIS, "us-gaap:OtherCurrentLiabilitiesMember"),)),
                                (2_059e6, ((nz.BALANCE_SHEET_LOCATION_AXIS, "us-gaap:OtherNoncurrentLiabilitiesMember"),)))]

    monkeypatch.setattr(f10, "build_financials", with_gap)
    monkeypatch.setattr(instance, "fetch_instance", inst)
    rep = asyncio.run(pipeline.company_report("googl"))
    assert offline["instances"].count((1652044, "0001652044-26-000018")) == 2   # meme 10-K : preferentielles + dette (2e = cache disque)
    assert rep.rows[-1]["debt_noncurrent"] == (46_547 + 2_059) * 1e6
    assert rep.rows[-1].debt.noncurrent_source == "instance_dimensional"
    assert rep.flags["debt_exceeds_ncav"].status != "unknown"


def test_cli_several_tickers_continue_after_an_error_and_return_the_worst_code(offline, monkeypatch, capsys):
    real = pipeline.company_report

    async def maybe(ticker, **k):
        if ticker == "bad":
            raise EdgarError(ErrorCode.UPSTREAM_ERROR, "SEC down")
        if ticker == "unknown":
            raise EdgarError(ErrorCode.UNKNOWN_TICKER, "nope")
        return await real(ticker, **k)

    monkeypatch.setattr(pipeline, "company_report", maybe)
    assert cli.main(["flags", "googl", "unknown"]) == 3
    assert cli.main(["flags", "unknown", "bad", "googl"]) == 2
    out = capsys.readouterr().out
    assert "resume : UNKNOWN=3 ; BAD=2 ; GOOGL=1" in out and out.count("GOOGL - Alphabet") == 2


def test_cli_invalid_usage_is_exit_3(offline):
    assert cli.main(["flags"]) == 3
    assert cli.main(["flags", "x", "--years", "0"]) == 3
    assert cli.main(["flags", "x", "--as-of", "2025-13-01"]) == 3


# ------------------------------------------------------------------ amendement 5 : preuves d'absence

def _a5_row(extra=None, *, end="2025-12-31", after=None):
    from value_machine.quant import financials_10y as f10
    e = end
    tags = {"Revenues": [(100, e, "2026-02-10", "2025-01-01", "k25")],
            "LiabilitiesAndStockholdersEquity": [(500, e, "2026-02-10", None, "k25")],
            "StockholdersEquity": [(180, e, "2026-02-10", None, "k25")]}
    tags.update(extra or {})

    def o(val, end_, filed, start, accn):
        d = {"val": val, "end": end_, "filed": filed, "form": "10-K", "accn": accn, "fy": None, "fp": "FY"}
        if start:
            d["start"] = start
        return d
    def load(tg):
        return px.load_company_facts({"cik": 1, "entityName": "X", "facts": {"us-gaap": {
            t: {"units": {"USD": [o(*x) for x in v]}} for t, v in tg.items()}}})
    cf = load(tags)
    row = f10.build_financials(cf, years=1)[0]
    # `after` : faits ajoutes APRES la construction de la ligne (ex. conflit sur un tag aussi lu par la chaine `equity`)
    return (load({**tags, **after}) if after else cf), row


def _inst(monkeypatch, facts, calls=None):
    async def fetch(cik, accession):
        if calls is not None:
            calls.append((cik, accession))
        return facts
    monkeypatch.setattr(instance, "fetch_instance", fetch)


def _mi(name, value, dims=()):
    return instance.InstanceFact(name, "us-gaap", value, "USD", None, date(2025, 12, 31), dims)


def test_pipeline_liabilities_from_stockholders_equity_only_with_proof(monkeypatch):
    import asyncio
    calls = []
    cf, row = _a5_row()
    assert row["total_liabilities"] is None
    _inst(monkeypatch, [_mi("Assets", 500)], calls)
    asyncio.run(pipeline.amendment5_from_instance(cf, 1, row))
    assert (row["total_liabilities"], row.liabilities_method) == (320, "total_minus_equity_no_nci")
    assert calls == [(1, "k25")]                                   # 1 lecture, 10-K d'origine
    cf, row = _a5_row()
    _inst(monkeypatch, [_mi("MinorityInterest", 4)])
    asyncio.run(pipeline.amendment5_from_instance(cf, 1, row))
    assert row["total_liabilities"] is None and row.liabilities_method is None


def test_pipeline_dimensional_minority_interest_does_not_block(monkeypatch):
    import asyncio
    cf, row = _a5_row()
    _inst(monkeypatch, [_mi("MinorityInterest", 4, (("us-gaap:StatementEquityComponentsAxis", "x:M"),))])
    asyncio.run(pipeline.amendment5_from_instance(cf, 1, row))
    assert row["total_liabilities"] == 320


def test_pipeline_unreadable_instance_leaves_values_unknown(monkeypatch):
    import asyncio
    cf, row = _a5_row()
    _inst(monkeypatch, None)
    asyncio.run(pipeline.amendment5_from_instance(cf, 1, row))
    assert row["total_liabilities"] is None and row["preferred_stock"] is None
    assert "preferred_stock" not in row.zero_from_instance


def test_pipeline_temporary_equity_blocks_the_stockholders_equity_route(monkeypatch):
    import asyncio
    cf, row = _a5_row({"TemporaryEquityCarryingAmountAttributableToParent": [(7, "2025-12-31", "2026-02-10", None, "k25")]})
    _inst(monkeypatch, [_mi("Assets", 500)])
    asyncio.run(pipeline.amendment5_from_instance(cf, 1, row))
    assert row["total_liabilities"] is None


def test_pipeline_preferred_zero_on_proof(monkeypatch):
    import asyncio
    cf, row = _a5_row()
    assert row["preferred_stock"] is None
    _inst(monkeypatch, [_mi("PreferredStockSharesAuthorized", 1000)])
    asyncio.run(pipeline.amendment5_from_instance(cf, 1, row))
    assert row["preferred_stock"] == 0.0 and "preferred_stock" in row.zero_from_instance
    cf, row = _a5_row()
    _inst(monkeypatch, [_mi("PreferredStockValue", 3)])
    asyncio.run(pipeline.amendment5_from_instance(cf, 1, row))
    assert row["preferred_stock"] is None and "preferred_stock" not in row.zero_from_instance


def test_pipeline_no_instance_read_when_nothing_is_needed(monkeypatch):
    import asyncio
    calls = []
    cf, row = _a5_row({"Liabilities": [(320, "2025-12-31", "2026-02-10", None, "k25")],
                       "PreferredStockValue": [(0, "2025-12-31", "2026-02-10", None, "k25")]})
    _inst(monkeypatch, [], calls)
    asyncio.run(pipeline.amendment5_from_instance(cf, 1, row))
    assert calls == []


def test_pipeline_stockholders_equity_route_needs_both_facts_in_the_original_filing(monkeypatch):
    import asyncio
    calls = []
    cf2 = _a5_row({"StockholdersEquity": [(180, "2025-12-31", "2027-02-10", None, "k26")]})[0]
    # L&SE present, StockholdersEquity absent : aucune lecture pour les passifs
    from value_machine.quant import financials_10y as f10
    e = "2025-12-31"
    only_lse = px.load_company_facts({"cik": 1, "entityName": "X", "facts": {"us-gaap": {
        "Revenues": {"units": {"USD": [{"val": 100, "end": e, "start": "2025-01-01", "filed": "2026-02-10",
                                         "form": "10-K", "accn": "k25", "fy": None, "fp": "FY"}]}},
        "LiabilitiesAndStockholdersEquity": {"units": {"USD": [{"val": 500, "end": e, "filed": "2026-02-10",
                                                                 "form": "10-K", "accn": "k25", "fy": None, "fp": "FY"}]}},
        "PreferredStockValue": {"units": {"USD": [{"val": 0, "end": e, "filed": "2026-02-10",
                                                    "form": "10-K", "accn": "k25", "fy": None, "fp": "FY"}]}}}}})
    r2 = f10.build_financials(only_lse, years=1)[0]
    _inst(monkeypatch, [_mi("Assets", 500)], calls)
    asyncio.run(pipeline.amendment5_from_instance(only_lse, 1, r2))
    assert r2["total_liabilities"] is None and calls == []
    # StockholdersEquity depose plus tard (autre accession) : ne compte pas
    r3 = f10.build_financials(cf2, years=1)[0]
    asyncio.run(pipeline.amendment5_from_instance(cf2, 1, r3))
    assert r3["total_liabilities"] is None
    assert [c[1] for c in calls] == ["k25"] * len(calls)          # uniquement le 10-K d'origine (preferentielles)


def test_pipeline_temporary_equity_from_another_filing_does_not_block(monkeypatch):
    import asyncio
    cf, row = _a5_row({"TemporaryEquityCarryingAmountAttributableToParent":
                       [(7, "2025-12-31", "2027-02-10", None, "k26")]})
    _inst(monkeypatch, [_mi("Assets", 500)])
    asyncio.run(pipeline.amendment5_from_instance(cf, 1, row))
    assert row["total_liabilities"] == 320


def test_provenance_shows_a5_zero_preferred_and_methods_in_the_cli(offline, monkeypatch):
    import asyncio
    _inst(monkeypatch, [])                                   # instance lisible sans aucune preferentielle
    rep = asyncio.run(pipeline.company_report("googl"))
    assert any("preferred_stock" in ln for ln in cli._provenance(rep.rows))
    rep.rows[-1].net_income_method = "basic_available"
    rep.rows[-1].liabilities_method = "total_minus_equity"
    out = cli.render(rep)
    assert "Resultat net de repli : FY2025 basic_available" in out
    assert "Passifs reconstruits : FY2025 total_minus_equity" in out
    out.encode("ascii")


def test_pipeline_no_original_filing_means_no_read(monkeypatch):
    import asyncio
    calls = []
    cf, row = _a5_row()
    row.original = None
    _inst(monkeypatch, [], calls)
    asyncio.run(pipeline.amendment5_from_instance(cf, 1, row))
    assert calls == [] and row["preferred_stock"] is None


def test_pipeline_lse_from_another_filing_skips_the_liabilities_route(monkeypatch):
    import asyncio
    e = "2025-12-31"
    cf2, row2 = _a5_row({"LiabilitiesAndStockholdersEquity": [(500, e, "2027-02-10", None, "k26")]})
    _inst(monkeypatch, [])
    asyncio.run(pipeline.amendment5_from_instance(cf2, 1, row2))
    assert row2["total_liabilities"] is None


def test_pipeline_instance_parse_error_leaves_values_unknown(monkeypatch):
    import asyncio
    cf, row = _a5_row()

    async def fetch(cik, accession):
        raise EdgarError(ErrorCode.PARSE_FAILED, "instance XBRL illisible")
    monkeypatch.setattr(instance, "fetch_instance", fetch)
    asyncio.run(pipeline.amendment5_from_instance(cf, 1, row))
    assert row["preferred_stock"] is None and row["total_liabilities"] is None
    assert row.zero_from_instance == () and row.liabilities_method is None


@pytest.mark.parametrize("code", [ErrorCode.UPSTREAM_ERROR, ErrorCode.TIMEOUT, ErrorCode.RATE_LIMITED])
def test_pipeline_network_error_on_instance_still_propagates(monkeypatch, code):
    import asyncio
    cf, row = _a5_row()

    async def fetch(cik, accession):
        raise EdgarError(code, "reseau")
    monkeypatch.setattr(instance, "fetch_instance", fetch)
    with pytest.raises(EdgarError):
        asyncio.run(pipeline.amendment5_from_instance(cf, 1, row))


def test_pipeline_tagged_preferred_is_never_overwritten(monkeypatch):
    import asyncio
    cf, row = _a5_row({"PreferredStockValue": [(25, "2025-12-31", "2026-02-10", None, "k25")]})
    _inst(monkeypatch, [])
    asyncio.run(pipeline.amendment5_from_instance(cf, 1, row))
    assert row["preferred_stock"] == 25 and "preferred_stock" not in row.zero_from_instance
    assert row["total_liabilities"] == 320


def test_pipeline_reads_the_original_filing_not_the_debt_filing(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    calls = []
    cf, row = _a5_row()
    row.debt = SimpleNamespace(accession="kdebt", method="unavailable")
    _inst(monkeypatch, [], calls)
    asyncio.run(pipeline.amendment5_from_instance(cf, 1, row))
    assert calls == [(1, "k25")]


# ------------------------------------------------------------------ vm amend5 (REGISTER A5.6)

def _a5_report(ni, tl, ni_m="chain", tl_m="chain", pref=None):
    from value_machine.quant import financials_10y as f10
    row = f10.FinancialYear(date(2025, 12, 31), {"net_income": ni, "total_liabilities": tl, "current_assets": 100.0,
                                                 "preferred_stock": pref})
    row.net_income_method, row.liabilities_method = ni_m, tl_m
    return type("R", (), {"rows": [row]})()


def _a5_git(monkeypatch, porcelain, head="abc123"):
    import subprocess
    real = subprocess.run

    def fake(cmd, *a, **kw):
        if cmd[:2] == ["git", "status"]:
            return subprocess.CompletedProcess(cmd, 0, porcelain, "")
        if cmd[:2] == ["git", "rev-parse"]:
            return subprocess.CompletedProcess(cmd, 0, head + "\n", "")
        return real(cmd, *a, **kw)
    monkeypatch.setattr(subprocess, "run", fake)


@pytest.fixture
def a5(monkeypatch, tmp_path):
    # amend5 refuse un SEC_USER_AGENT absent : un clone neuf (sans .env) doit passer aussi.
    monkeypatch.setenv("SEC_USER_AGENT", "ValueMachineTests research (tests@value-machine.invalid)")
    draw = tmp_path / "draw.json"
    draw.write_text(json.dumps({"drawn": ["ZZZ"]}), encoding="utf-8")
    monkeypatch.setattr(cli, "HOLDOUT_DRAW", str(draw))
    monkeypatch.setattr(cli, "AMEND5_OUT", str(tmp_path / "amend5" / "coverage.json"))
    monkeypatch.setattr(cli, "AMEND5_P2", ("AAA",))
    _a5_git(monkeypatch, "")
    return tmp_path / "amend5" / "coverage.json"


def _a5_patch(monkeypatch, without, with_):
    async def fake(sym, *, years, as_of, amendment5):
        assert as_of == date(2026, 12, 4) and years == 10
        return with_(sym) if amendment5 else without(sym)
    monkeypatch.setattr(pipeline, "company_report", fake)


def test_amend5_flags_changed_known_value(a5, monkeypatch, capsys):
    _a5_patch(monkeypatch, lambda s: _a5_report(10.0, None),
              lambda s: _a5_report(11.0 if s == "AAA" else 10.0, 50.0, tl_m="total_minus_equity_no_nci"))
    assert cli.main(["amend5"]) == 1
    out = json.loads(a5.read_text(encoding="utf-8"))
    assert [(c["ticker"], c["field"], c["before"], c["after"]) for c in out["changed_known_values"]] == [
        ("AAA", "net_income", 10.0, 11.0)]
    assert out["totals_gained"] == {"net_income": 0, "total_liabilities": 2}
    assert out["rows"]["ZZZ"]["gained"]["total_liabilities"][0]["method"] == "total_minus_equity_no_nci"
    assert not a5.read_bytes().startswith(b"\xef\xbb\xbf")
    capsys.readouterr().out.encode("ascii")


def test_amend5_gain_only_is_exit_0_and_second_run_refused(a5, monkeypatch, capsys):
    _a5_patch(monkeypatch, lambda s: _a5_report(None, None, None, None),
              lambda s: _a5_report(5.0, 7.0, "basic_available", "total_minus_equity_no_nci", pref=0.0))
    assert cli.main(["amend5"]) == 0
    out = json.loads(a5.read_text(encoding="utf-8"))
    assert out["totals_gained"] == {"net_income": 2, "total_liabilities": 2}
    assert out["rows"]["AAA"]["years"][0]["after"]["ncav"] == 93.0
    assert out["rows"]["AAA"]["years"][0]["after"]["ncav_old"] == 93.0
    assert out["rows"]["AAA"]["years"][0]["before"]["ncav_old"] is None
    assert out["code_commit"] == "abc123"
    assert out["rows"]["AAA"]["years"][0]["before"]["ncav"] is None
    before = a5.read_bytes()
    assert cli.main(["amend5"]) == 2
    assert a5.read_bytes() == before


def test_amend5_refuses_second_run_even_when_nothing_changes(a5, monkeypatch):
    _a5_patch(monkeypatch, lambda s: _a5_report(1.0, 2.0), lambda s: _a5_report(1.0, 2.0))
    assert cli.main(["amend5"]) == 0
    assert cli.main(["amend5"]) == 2


def test_amend5_missing_draw_is_exit_3_and_tool_error_writes_nothing(a5, monkeypatch):
    monkeypatch.setattr(cli, "HOLDOUT_DRAW", str(a5.parent / "absent.json"))
    assert cli.main(["amend5"]) == 3


def test_amend5_tool_error_is_exit_2_and_writes_nothing(a5, monkeypatch):
    async def boom(sym, **kw):
        raise RuntimeError("reseau")
    monkeypatch.setattr(pipeline, "company_report", boom)
    assert cli.main(["amend5"]) == 2
    assert not a5.exists()


def test_company_report_amendment5_false_skips_the_a5_reads(offline, monkeypatch):
    import asyncio
    calls = []

    async def spy(cf, cik, row):
        calls.append(row.fiscal_year_end)
    monkeypatch.setattr(pipeline, "amendment5_from_instance", spy)
    asyncio.run(pipeline.company_report("googl", amendment5=False))
    assert calls == []
    asyncio.run(pipeline.company_report("googl"))
    assert len(calls) == 11


def test_amend5_dirty_src_is_exit_3_before_any_network_call(a5, monkeypatch):
    _a5_git(monkeypatch, " M src/value_machine/cli.py\n")

    async def boom(*a, **kw):
        raise AssertionError("reseau appele")
    monkeypatch.setattr(pipeline, "company_report", boom)
    assert cli.main(["amend5"]) == 3
    assert not a5.exists()


def test_amend5_empty_head_is_exit_3(a5, monkeypatch):
    _a5_git(monkeypatch, "", head="")
    assert cli.main(["amend5"]) == 3
    assert not a5.exists()


def test_amend5_years_are_paired_by_date_and_unpaired_years_recorded(a5, monkeypatch):
    from value_machine.quant import financials_10y as f10

    def rep(*days):
        rows = [f10.FinancialYear(date(2024, m, d), {"net_income": 1.0, "total_liabilities": 2.0,
                                                    "current_assets": 10.0}) for m, d in days]
        return type("R", (), {"rows": rows})()
    _a5_patch(monkeypatch, lambda s: rep((9, 28), (12, 31)), lambda s: rep((9, 29), (12, 31)))
    assert cli.main(["amend5"]) == 0
    r = json.loads(a5.read_text(encoding="utf-8"))["rows"]["AAA"]
    assert [y["fiscal_year_end"] for y in r["years"]] == ["2024-12-31"]
    assert r["years_only_without"] == ["2024-09-28"] and r["years_only_with"] == ["2024-09-29"]
    assert r["years"][0]["after"]["ncav_old"] == 8.0


# ------------------------------------------------------------------ amendement 6 : conflits dans la voie StockholdersEquity

def _dup(tag):
    return {tag: [(1, "2025-12-31", "2026-02-10", None, "k25"), (2, "2025-12-31", "2026-02-10", None, "k25")]}


def test_pipeline_conflict_in_the_equity_route_leaves_liabilities_unknown(monkeypatch):
    import asyncio
    for tag in ("StockholdersEquity", "LiabilitiesAndStockholdersEquity"):
        calls = []
        cf, row = _a5_row(after=_dup(tag))
        _inst(monkeypatch, [_mi("Assets", 500)], calls)
        asyncio.run(pipeline.amendment5_from_instance(cf, 1, row))
        assert row["total_liabilities"] is None and row.liabilities_method is None, tag
        assert row.conflicts == ("total_liabilities",), tag               # une seule fois (sans doublon)
        assert row["preferred_stock"] == 0.0                              # l'autre champ suit son cours (une seule lecture)
        assert len(calls) == 1


def test_pipeline_temporary_equity_conflict_blocks_and_is_recorded(monkeypatch):
    import asyncio
    cf, row = _a5_row(_dup("TemporaryEquityCarryingAmountAttributableToParent"))
    _inst(monkeypatch, [_mi("Assets", 500)])
    asyncio.run(pipeline.amendment5_from_instance(cf, 1, row))
    assert row["total_liabilities"] is None and row.conflicts == ("total_liabilities",)


def test_pipeline_other_xbrl_errors_still_propagate(monkeypatch):
    import asyncio
    cf, row = _a5_row()
    def boom(*a, **k):
        raise px.XbrlError("other failure")
    monkeypatch.setattr(px, "fact_in_filing", boom)
    with pytest.raises(px.XbrlError, match="other failure"):
        asyncio.run(pipeline.amendment5_from_instance(cf, 1, row))


def test_pipeline_preferred_conflict_is_not_zeroed_by_instance_proof(monkeypatch):
    import asyncio
    cf, row = _a5_row(_dup("PreferredStockValue"))
    assert row["preferred_stock"] is None and row.conflicts == ("preferred_stock",)
    _inst(monkeypatch, [_mi("Assets", 500)])                              # preuve d'absence disponible
    asyncio.run(pipeline.amendment5_from_instance(cf, 1, row))
    assert row["preferred_stock"] is None and "preferred_stock" not in row.zero_from_instance
    assert row["total_liabilities"] == 320                                # le passif suit son cours


def test_conflicts_line_in_the_provenance():
    from types import SimpleNamespace
    rows = [SimpleNamespace(fiscal_year_end=date(y, 12, 31), zero_from_instance=(), net_income_method=None,
                            liabilities_method=None, ebit_method=None, conflicts=c, original_form="10-K")
            for y, c in ((2024, ()), (2025, ("preferred_stock", "net_income")))]
    assert cli._provenance(rows) == ["Conflits de balises ignores : FY2025 preferred_stock+net_income"]


def test_pipeline_does_not_duplicate_a_conflict_already_recorded_at_build(monkeypatch):
    import asyncio
    cf, row = _a5_row(_dup("LiabilitiesAndStockholdersEquity"))
    assert row.conflicts == ("total_liabilities",)
    _inst(monkeypatch, [])
    asyncio.run(pipeline.amendment5_from_instance(cf, 1, row))
    assert row.conflicts == ("total_liabilities",)


# ------------------------------------------------------------------ correctif #1 : mediane 10 ans

async def test_oe_of_last_year_does_not_depend_on_years(offline):
    r3 = await pipeline.company_report("googl", years=3)
    r10 = await pipeline.company_report("googl", years=10)
    last = r10.rows[-1].fiscal_year_end
    assert r3.rows[-1].fiscal_year_end == last
    assert r3.buffett.by_year[last].owner_earnings_maint_est is not None
    assert r3.buffett.by_year[last].owner_earnings_maint_est == r10.buffett.by_year[last].owner_earnings_maint_est


async def test_oe_first_displayed_year_uses_ten_year_median(offline):
    from value_machine.quant import buffett_metrics as bm
    from value_machine.quant import financials_10y as f10
    cf = await pipeline.company_facts("0001652044")
    r3 = await pipeline.company_report("googl", years=3)
    first = r3.rows[0].fiscal_year_end
    full = f10.build_financials(cf, years=12)
    ten = [r for r in full if r.fiscal_year_end <= first][-10:]
    assert len(ten) == 10 and ten[-1].fiscal_year_end == first
    expected = bm.owner_earnings_maint_est(ten)[first]
    assert expected is not None
    assert r3.buffett.by_year[first].owner_earnings_maint_est == expected


async def test_capex_surge_known_with_three_years(offline):
    rep = await pipeline.company_report("googl", years=3)
    assert rep.flags["capex_surge"].status != "unknown"


async def test_valuation_oe0_same_for_any_years(offline, monkeypatch):
    from value_machine.providers.fred import service as fred

    async def obs(series, t):
        return (4.0, date(2025, 6, 27))
    monkeypatch.setattr(fred, "observation_before", obs)
    v3 = await pipeline.valuation_report("GOOGL", years=3, market_cap=2.0e12)
    v10 = await pipeline.valuation_report("GOOGL", years=10, market_cap=2.0e12)
    assert v3.oe0.value is not None and v3.oe0.value == v10.oe0.value


async def test_history_reads_no_instance(offline):
    """Aucune instance XBRL pour les annees de seule mediane : au plus years + 1 depots."""
    rep = await pipeline.company_report("googl", years=3)
    accessions = set(offline.get("instances", []))
    assert len(rep.history) > 0
    assert len(accessions) <= 3 + 1
    # l'exercice d'ouverture (dernier de history) peut etre lu ; les autres jamais
    assert not (accessions & {r.original.accession for r in rep.history[:-1] if r.original})


async def test_displayed_rows_unchanged_by_history_depth(offline):
    from value_machine.quant import financials_10y as f10
    cf = await pipeline.company_facts("0001652044")
    rep = await pipeline.company_report("googl", years=10)
    ref = f10.build_financials(cf, years=11)[-10:]
    assert [r.fiscal_year_end for r in rep.rows] == [r.fiscal_year_end for r in ref]
    assert [r.original_filing_date for r in rep.rows] == [r.original_filing_date for r in ref]
    for a, b in zip(rep.rows, ref, strict=True):
        for k, v in b.values.items():
            assert a.values[k] == v or (a.values[k] is None and v is None)


# ------------------------------------------------------------------ revue : conflit dans l'historique de mediane

def _conflict_in_history(monkeypatch, message: str):
    """``build_financials`` leve ``XbrlError(message)`` des que plus de years + 1 exercices sont demandes."""
    from value_machine.quant import financials_10y as f10
    real = f10.build_financials
    calls: list[int] = []

    def patched(cf, *, years, **kw):
        calls.append(years)
        if years > 3 + 1:
            raise px.XbrlError(message)
        return real(cf, years=years, **kw)
    monkeypatch.setattr(pipeline.f10, "build_financials", patched)
    return calls


async def test_history_conflict_falls_back_to_the_opening_year_with_a_note(offline, monkeypatch):
    calls = _conflict_in_history(monkeypatch, "conflict: two values for EBIT in one filing")
    rep = await pipeline.company_report("googl", years=3)
    assert calls == [3 + pipeline.MEDIAN_HISTORY_EXTRA + 1, 3 + 1]
    assert [r.fiscal_year_end.year for r in rep.rows] == [2023, 2024, 2025]
    assert len(rep.history) == 1 and rep.history[0].fiscal_year_end.year == 2022
    assert rep.history_note is not None and "conflicting XBRL values" in rep.history_note
    assert rep.history_note.isascii()


async def test_history_without_conflict_has_no_note(offline):
    rep = await pipeline.company_report("googl", years=3)
    assert rep.history_note is None and len(rep.history) > 1


async def test_history_non_conflict_xbrl_error_still_raises(offline, monkeypatch):
    _conflict_in_history(monkeypatch, "missing: no revenue tag")
    with pytest.raises(px.XbrlError, match="missing"):
        await pipeline.company_report("googl", years=3)
