"""CLI H4 : signaux reprenables (points d'etape par CIK) et passage unique. Sans reseau, sans git reel."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from value_machine import cli, pipeline
from value_machine.backtest import h3, h4
from value_machine.providers.prices.alpaca import PriceProviderError
from value_machine.providers.sec_edgar import service

DRAW = [{"cik": 111, "ticker": "AAA", "name": "A", "sic": 1, "exchange": "NYSE"},
        {"cik": 222, "ticker": "BBB", "name": "B", "sic": 2, "exchange": "NYSE"},
        {"cik": 333, "ticker": "CCC", "name": "C", "sic": 3, "exchange": "NYSE"}]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "reports" / "preh4").mkdir(parents=True)
    (tmp_path / "reports" / "preh4" / "draw.json").write_bytes(b"{}")
    state = {"tree": "tree1", "dirty": False, "calls": [], "fail": set(), "ciks": {"AAA": 111, "BBB": 222, "CCC": 333},
             "fail_years": set(), "fail_resolve": set(), "fail_facts": set(), "vr_cik": {}}
    monkeypatch.setattr(h4, "load_draw", lambda data: DRAW[:])
    monkeypatch.setattr(cli, "_git_src_state", lambda: (state["tree"], state["dirty"]))
    monkeypatch.setattr(cli, "_git_head", lambda: "head1")
    monkeypatch.setattr(cli, "_running_src_is_cwd_src", lambda: True)

    async def resolve(t):
        state["calls"].append(("resolve", t))
        if t in state["fail_resolve"]:
            raise ConnectionError("panne resolve")
        return {"cik": state["ciks"][t], "cik_padded": str(state["ciks"][t]).zfill(10)}

    async def facts(cik_padded):
        if int(cik_padded) in state["fail_facts"]:
            raise ConnectionError("panne facts")
        return {"facts": cik_padded}

    async def valuation(t, years, as_of):
        state["calls"].append(("valuation", t, as_of.year))
        if t in state["fail"] or (t, as_of.year) in state["fail_years"]:
            raise ConnectionError("panne reseau")
        cik = state["vr_cik"].get(t, state["ciks"][t])
        return SimpleNamespace(t=t, company=SimpleNamespace(cik_padded=str(cik).zfill(10)))

    monkeypatch.setattr(service, "resolve_ticker", resolve)
    monkeypatch.setattr(pipeline, "company_facts", facts)
    monkeypatch.setattr(pipeline, "valuation_report", valuation)
    monkeypatch.setattr(h3, "first_10k_date", lambda cf: None)
    monkeypatch.setattr(h4, "signal_row", lambda vr, first, cf: {
        "symbol": vr.t, "price_day": "2016-04-01", "P": 0.1, "EY": 0.1, "BM": 0.5, "V1": None, "V2": None,
        "cap": 1e9, "cap_floor_ok": True, "guard": None, "reasons": {}})
    return state


def n_valuations(state) -> int:
    return sum(1 for c in state["calls"] if c[0] == "valuation")


def test_h4_signals_refuses_existing_output(env):
    Path("reports/h4").mkdir(parents=True)
    Path(cli.H4_SIGNALS).write_text("{}", encoding="utf-8")
    assert cli._h4_signals() == cli.EXIT_TOOL
    assert env["calls"] == []


def test_h4_signals_rejects_bad_draw(env, monkeypatch):
    def bad(data):
        raise h4.DrawError("empreinte")
    monkeypatch.setattr(h4, "load_draw", bad)
    assert cli._h4_signals() == cli.EXIT_MISSING
    assert not Path("reports/h4").exists()


def test_h4_signals_dirty_src(env):
    env["dirty"] = True
    assert cli._h4_signals() == cli.EXIT_MISSING
    assert env["calls"] == [] and not Path(cli.H4_SIGNALS).exists()


def test_h4_signals_cik_mismatch_rows(env):
    env["ciks"]["BBB"] = 999                       # ticker reattribue
    assert cli._h4_signals() == cli.EXIT_OK
    sig = json.loads(Path(cli.H4_SIGNALS).read_text(encoding="utf-8"))
    bad = [r for r in sig["rows"] if r["ticker"] == "BBB"]
    assert len(bad) == 10 and all(r["error"].startswith("cik_mismatch") for r in bad)
    assert not any(c[:2] == ("valuation", "BBB") for c in env["calls"])
    assert (Path(cli.H4_PARTIAL) / "222.json").is_file()      # donnee, pas erreur d'outil : point d'etape
    assert sig["universe"] == [[111, "AAA"], [222, "BBB"], [333, "CCC"]]
    assert sig["src_tree"] == "tree1" and sig["code_commit"] == "head1"
    assert sig["draw_sha256_lf"] == h4.DRAW_SHA256_LF and sig["label"] == h4.LABEL


def test_h4_signals_tool_error_keeps_checkpoints(env):
    env["fail"].add("BBB")
    assert cli._h4_signals() == cli.EXIT_TOOL
    part = Path(cli.H4_PARTIAL)
    assert (part / "111.json").is_file() and (part / "333.json").is_file()
    assert not (part / "222.json").exists() and not Path(cli.H4_SIGNALS).exists()
    saved = json.loads((part / "111.json").read_text(encoding="utf-8"))
    assert saved["src_tree"] == "tree1" and saved["ticker"] == "AAA" and len(saved["rows"]) == 10
    env["fail"].clear()
    env["calls"].clear()
    assert cli._h4_signals() == cli.EXIT_OK
    assert {c[1] for c in env["calls"] if c[0] == "valuation"} == {"BBB"}      # A et C relus, pas recalcules
    assert n_valuations(env) == 10
    assert len(json.loads(Path(cli.H4_SIGNALS).read_text(encoding="utf-8"))["rows"]) == 30


def test_h4_signals_ignores_checkpoint_from_other_src_tree(env):
    assert cli._h4_signals() == cli.EXIT_OK
    Path(cli.H4_SIGNALS).unlink()
    env["calls"].clear()
    env["tree"] = "tree2"
    assert cli._h4_signals() == cli.EXIT_OK
    assert n_valuations(env) == 30
    assert json.loads((Path(cli.H4_PARTIAL) / "111.json").read_text(encoding="utf-8"))["src_tree"] == "tree2"


def test_h4_run_refuses_existing_result_and_dirty_src(env):
    Path("reports/h4").mkdir(parents=True)
    Path(cli.H4_SIGNALS).write_text("{}", encoding="utf-8")
    env["dirty"] = True
    assert cli._h4_run() == cli.EXIT_MISSING
    Path(cli.H4_RESULT).write_text("{}", encoding="utf-8")
    assert cli._h4_run() == cli.EXIT_TOOL


def test_h4_run_missing_signals(env):
    assert cli._h4_run() == cli.EXIT_MISSING


def test_h4_run_price_provider_error_writes_nothing(env, monkeypatch):
    from value_machine.providers.prices import alpaca
    assert cli._h4_signals() == cli.EXIT_OK

    async def boom(s, a, b):
        raise PriceProviderError("429")
    monkeypatch.setattr(alpaca, "fetch_bars", boom)
    assert cli._h4_run() == cli.EXIT_TOOL
    assert not Path(cli.H4_RESULT).exists()


def test_h4_run_writes_result(env, monkeypatch):
    from value_machine.providers.prices import alpaca
    from value_machine.providers.prices.pit import PriceError
    assert cli._h4_signals() == cli.EXIT_OK

    async def bars(s, a, b):
        raise PriceError(f"pas de barres {s}")
    monkeypatch.setattr(alpaca, "fetch_bars", bars)
    assert cli._h4_run() == cli.EXIT_MISSING                 # cohortes trop petites : NON EVALUABLE
    res = json.loads(Path(cli.H4_RESULT).read_text(encoding="utf-8"))
    assert res["code_commit"] == "head1" and res["run_src_tree"] == "tree1" and res["signals_src_tree"] == "tree1"
    assert set(res["bars_missing"]) == {"AAA", "BBB", "CCC"} and len(res["signals_sha256"]) == 64
    assert res["bars_window"] == ["2016-01-01", "2026-05-31"]


def test_render_h4_ascii_and_label():
    res = h4.analyze({}, {})
    out = cli.render_h4(res)
    out.encode("ascii")
    assert out.startswith(h4.LABEL)
    assert "criteres non verifies : 20 ans de dividendes, croissance du BPA sur 10 ans, " \
           "taille de Graham (remplacee par 50 M$)" in out
    assert "H4 : NON EVALUABLE" in out


def test_h4_signals_tool_error_mid_cik_no_checkpoint(env):
    env["fail_years"].add(("BBB", 2019))
    assert cli._h4_signals() == cli.EXIT_TOOL
    part = Path(cli.H4_PARTIAL)
    assert (part / "111.json").is_file() and not (part / "222.json").exists()
    assert not Path(cli.H4_SIGNALS).exists()


def test_h4_signals_tool_error_on_resolve_and_facts(env):
    env["fail_resolve"].add("AAA")
    env["fail_facts"].add(333)
    assert cli._h4_signals() == cli.EXIT_TOOL
    part = Path(cli.H4_PARTIAL)
    assert not (part / "111.json").exists() and not (part / "333.json").exists()
    assert (part / "222.json").is_file() and not Path(cli.H4_SIGNALS).exists()


@pytest.mark.parametrize("mutate", [lambda d: d.update(cik=999), lambda d: d.update(rows=d["rows"][:9])])
def test_h4_signals_does_not_reuse_bad_checkpoint(env, mutate):
    assert cli._h4_signals() == cli.EXIT_OK
    Path(cli.H4_SIGNALS).unlink()
    f = Path(cli.H4_PARTIAL) / "111.json"
    d = json.loads(f.read_text(encoding="utf-8"))
    mutate(d)
    f.write_text(json.dumps(d), encoding="utf-8")
    env["calls"].clear()
    assert cli._h4_signals() == cli.EXIT_OK
    assert {c[1] for c in env["calls"] if c[0] == "valuation"} == {"AAA"}


def test_h4_signals_per_row_cik_mismatch(env):
    env["vr_cik"]["CCC"] = 777
    assert cli._h4_signals() == cli.EXIT_OK
    sig = json.loads(Path(cli.H4_SIGNALS).read_text(encoding="utf-8"))
    rows = [r for r in sig["rows"] if r["ticker"] == "CCC"]
    assert len(rows) == 10 and all(r["error"].startswith("cik_mismatch") for r in rows)
    assert all("error" not in r for r in sig["rows"] if r["ticker"] == "AAA")


def test_h4_checkpoint_write_failure_is_tool_error(env, monkeypatch):
    from value_machine import disk_cache

    def boom(path, data):
        raise OSError("disque plein")
    monkeypatch.setattr(disk_cache, "write_atomic", boom)
    assert cli._h4_signals() == cli.EXIT_TOOL
    assert not Path(cli.H4_SIGNALS).exists()


def test_h4_code_identity_guard(env, monkeypatch):
    monkeypatch.setattr(cli, "_running_src_is_cwd_src", lambda: False)
    assert cli._h4_signals() == cli.EXIT_MISSING
    assert env["calls"] == []
    Path("reports/h4").mkdir(parents=True)
    Path(cli.H4_SIGNALS).write_text("{}", encoding="utf-8")
    assert cli._h4_run() == cli.EXIT_MISSING
    assert not Path(cli.H4_RESULT).exists()


def test_running_src_is_cwd_src_real(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)                     # ./src n'est pas le code charge
    assert cli._running_src_is_cwd_src() is False


def test_h4_run_rejects_duplicate_tickers(env):
    Path("reports/h4").mkdir(parents=True)
    Path(cli.H4_SIGNALS).write_text(json.dumps({"universe": [[1, "AAA"], [2, "AAA"]], "rows": []}), encoding="utf-8")
    assert cli._h4_run() == cli.EXIT_MISSING
    assert not Path(cli.H4_RESULT).exists()


def test_render_h4_evaluable_shape_ascii():
    res = h4.analyze({}, {})
    res["verdict"] = "ATTEINT"
    res["criteria"] = {"a": True, "b": False}
    pf = {"annual": [{"year": 2016, "r": 0.1, "n": 5}], "cumulative": 0.1, "max_drawdown_monthly": -0.2}
    res["portfolios"] = {"top_P": pf, "top_BM": pf, "universe": pf}
    out = cli.render_h4(res)
    out.encode("ascii")
    assert out.startswith(h4.LABEL) and "H4 : ATTEINT" in out
    assert "portefeuille top_P : cumule 0.100" in out and "portefeuille universe" in out
    assert "criteres : (a) OUI ; (b) NON" in out


def test_h3_tool_error_unchanged_and_h4_classifier():
    import asyncio
    from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode
    assert cli._h3_tool_error(ValueError("x")) is True            # H3 inchange
    assert cli._h4_tool_error(ValueError("x")) is False
    assert cli._h4_tool_error(PriceProviderError("429")) is True
    assert cli._h4_tool_error(EdgarError(ErrorCode.PARSE_FAILED, "x")) is False
    assert cli._h4_tool_error(EdgarError(ErrorCode.UNKNOWN_TICKER, "x")) is False
    assert cli._h4_tool_error(ConnectionError("x")) is True
    assert cli._h4_tool_error(TimeoutError("x")) is True
    assert cli._h4_tool_error(asyncio.TimeoutError()) is True

    class HttpxLike(Exception):
        __module__ = "httpx._exceptions"
    assert cli._h4_tool_error(HttpxLike("x")) is True


def test_h4_signals_parse_failed_is_data_row(env, monkeypatch, capsys):
    from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode

    async def val(t, years, as_of):
        if t == "BBB" and as_of.year == 2016:
            raise EdgarError(ErrorCode.PARSE_FAILED, "illisible")
        return SimpleNamespace(t=t, company=SimpleNamespace(cik_padded=str(env["ciks"][t]).zfill(10)))
    monkeypatch.setattr(pipeline, "valuation_report", val)
    assert cli._h4_signals() == cli.EXIT_OK
    assert (Path(cli.H4_PARTIAL) / "222.json").is_file()
    sig = json.loads(Path(cli.H4_SIGNALS).read_text(encoding="utf-8"))
    bad = [r for r in sig["rows"] if r["ticker"] == "BBB" and r["year"] == 2016]
    assert len(bad) == 1 and "illisible" in bad[0]["error"] and "unexpected" not in bad[0]["error"]
    assert "ATTENTION" not in capsys.readouterr().out


def test_h4_signals_unexpected_row_and_warning(env, monkeypatch, capsys):
    async def val(t, years, as_of):
        if t == "CCC" and as_of.year == 2017:
            raise ValueError("bug")
        return SimpleNamespace(t=t, company=SimpleNamespace(cik_padded=str(env["ciks"][t]).zfill(10)))
    monkeypatch.setattr(pipeline, "valuation_report", val)
    assert cli._h4_signals() == cli.EXIT_OK
    sig = json.loads(Path(cli.H4_SIGNALS).read_text(encoding="utf-8"))
    bad = [r for r in sig["rows"] if "error" in r]
    assert len(bad) == 1 and bad[0]["error"].startswith("unexpected:ValueError")
    out = capsys.readouterr().out
    assert "ATTENTION : 1 lignes 'unexpected' : verifier avant le run (bug possible)" in out
    out.encode("ascii")


def test_h4_signals_connection_error_is_tool_error(env, monkeypatch):
    async def val(t, years, as_of):
        raise ConnectionError("reseau")
    monkeypatch.setattr(pipeline, "valuation_report", val)
    assert cli._h4_signals() == cli.EXIT_TOOL
    assert not Path(cli.H4_SIGNALS).exists()


def test_h4_signals_write_new_failure_exit_2(env, monkeypatch, capsys):
    from value_machine.qual import eval_runner as ev

    def boom(path, data):
        raise RuntimeError("ecriture")
    monkeypatch.setattr(ev, "_write_new", boom)
    assert cli._h4_signals() == cli.EXIT_TOOL
    assert "ERROR" in capsys.readouterr().out


def _signals_then_bars(env, monkeypatch):
    from value_machine.providers.prices import alpaca
    from value_machine.providers.prices.pit import PriceError
    assert cli._h4_signals() == cli.EXIT_OK

    async def bars(s, a, b):
        raise PriceError(f"pas de barres {s}")
    monkeypatch.setattr(alpaca, "fetch_bars", bars)


def test_h4_run_analyze_failure_exit_2(env, monkeypatch, capsys):
    _signals_then_bars(env, monkeypatch)

    def boom(by_year, bars):
        raise KeyError("x")
    monkeypatch.setattr(h4, "analyze", boom)
    assert cli._h4_run() == cli.EXIT_TOOL
    assert "ERROR" in capsys.readouterr().out and not Path(cli.H4_RESULT).exists()


def test_h4_run_write_new_failure_exit_2(env, monkeypatch, capsys):
    from value_machine.qual import eval_runner as ev
    _signals_then_bars(env, monkeypatch)

    def boom(path, data):
        raise OSError("disque")
    monkeypatch.setattr(ev, "_write_new", boom)
    assert cli._h4_run() == cli.EXIT_TOOL
    assert "ERROR" in capsys.readouterr().out and not Path(cli.H4_RESULT).exists()


def test_h4_run_same_src_tree_flag_and_header(env, monkeypatch, capsys):
    _signals_then_bars(env, monkeypatch)
    env["tree"] = "tree2"                                         # code change entre signaux et run
    cli._h4_run()
    res = json.loads(Path(cli.H4_RESULT).read_text(encoding="utf-8"))
    assert res["same_src_tree"] is False and res["signals_src_tree"] == "tree1" and res["run_src_tree"] == "tree2"
    assert "meme src_tree signaux/run : NON" in capsys.readouterr().out


def test_h4_run_same_src_tree_true(env, monkeypatch):
    _signals_then_bars(env, monkeypatch)
    cli._h4_run()
    assert json.loads(Path(cli.H4_RESULT).read_text(encoding="utf-8"))["same_src_tree"] is True


def test_h4_run_rejects_wrong_draw_hash(env):
    Path("reports/h4").mkdir(parents=True)
    Path(cli.H4_SIGNALS).write_text(json.dumps({"draw_sha256_lf": "0" * 64, "universe": [], "rows": []}),
                                    encoding="utf-8")
    assert cli._h4_run() == cli.EXIT_MISSING
    assert not Path(cli.H4_RESULT).exists()


def test_h4_main_dispatches_both_steps(monkeypatch):
    """Le lancement reel passe par main() : l'analyse des arguments ne doit pas planter
    (regression : args.years absent pour h4)."""
    seen = []
    monkeypatch.setattr(cli, "check_sec_user_agent", lambda: True)
    monkeypatch.setattr(cli, "cmd_h4", lambda args: seen.append(args.step) or 0)
    for step in ("signals", "run"):
        assert cli.main(["h4", step]) == 0
    assert seen == ["signals", "run"]
