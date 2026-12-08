"""CLI Value Machine. Codes de sortie: 0 ok, 1 finding, 2 erreur outil, 3 donnee/config manquante.

    vm flags TICKER [TICKER ...] [--years 10] [--as-of AAAA-MM-JJ]
    vm value TICKER [TICKER ...] [--years 10] [--as-of AAAA-MM-JJ]
    vm sections TICKER [TICKER ...] [--as-of AAAA-MM-JJ] [--no-proxy]
    vm eval prepare | todo --run N | collect --run N --transcripts DIR | score
    vm h2p todo|collect --set dev|test --run N [--transcripts DIR] | choose | prepare-test | score
    vm evidence prepare|sheet TICKER [TICKER ...] [--as-of AAAA-MM-JJ] [--transcripts DIR]
    vm facts prepare|sheet TICKER [...] [--as-of AAAA-MM-JJ] [--transcripts DIR] | h28m --transcripts DIR
    vm analyze TICKER [TICKER ...] [--as-of AAAA-MM-JJ] [--transcripts DIR] [--out DIR]
    vm h3 signals | run       (backtest H3, REGISTER H3.0-H3.7 : signaux a T, puis UN passage)

`vm value` : EPV, Owner Earnings Yield vs r_f, croissance implicite du Reverse DCF
(parametres geles, REGISTER). Exit 0 si tout est calcule, 3 si une mesure manque
(cours, actions, DGS10, OE_0 <= 0, racine hors bornes), 2 erreur fournisseur.

Exit 1 = au moins un drapeau rouge leve (un fait a examiner, pas un verdict).
Plusieurs tickers : traites l'un apres l'autre (rythme SEC), une erreur sur l'un
n'arrete pas les autres ; code de sortie = le plus grave (2 > 3 > 1 > 0).
Sortie console ASCII uniquement.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import date

from dotenv import find_dotenv, load_dotenv

from value_machine.providers.fred.errors import ErrorCode as FredCode
from value_machine.providers.fred.errors import FredError
from value_machine.providers.prices.alpaca import PriceProviderError
from value_machine.providers.prices.pit import PriceError
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode
from value_machine.providers.sec_edgar.provider import (
    USER_AGENT_ENV,
    resolve_user_agent,
)
from value_machine.quant.parser_xbrl import XbrlError

EXIT_OK, EXIT_FINDING, EXIT_TOOL, EXIT_MISSING = 0, 1, 2, 3
# Reponses SEC qui signifient "donnee/config absente", pas "outil en panne".
MISSING_CODES = {ErrorCode.UNKNOWN_TICKER, ErrorCode.NO_RESULTS, ErrorCode.INVALID_PARAMS,
                 ErrorCode.MISSING_IDENTITY}
# FRED : cle absente, serie inconnue ou vide = config/donnee ; le reste (reseau, 429,
# 5xx, format, cle refusee) = fournisseur.
FRED_MISSING_CODES = {FredCode.MISSING_CREDENTIALS, FredCode.NO_RESULTS, FredCode.INVALID_PARAMS,
                      FredCode.UNKNOWN_SERIES}


def check_sec_user_agent() -> bool:
    """True si SEC_USER_AGENT est un contact reel (meme regle que le provider SEC)."""
    return resolve_user_agent() is not None


def ascii_out(text: str) -> None:
    print(text.encode("ascii", "replace").decode("ascii"))


def _fmt(v: float | None) -> str:
    if v is None:
        return "-"
    if abs(v) >= 1e6:
        return f"{v / 1e6:,.0f} M"
    return f"{v:.4g}"


def _provenance(rows) -> list[str]:
    """Valeurs non lues telles quelles : mises a 0 sur preuve d'absence, EBIT reconstruit."""
    out = []
    zeros = [f"FY{r.fiscal_year_end.year} {'+'.join(r.zero_from_instance)}" for r in rows if r.zero_from_instance]
    if zeros:
        out.append("Zero sur preuve d'absence (instance XBRL) : " + ", ".join(zeros))
    ni = [f"FY{r.fiscal_year_end.year} {r.net_income_method}" for r in rows
          if r.net_income_method not in (None, "chain")]
    if ni:
        out.append("Resultat net de repli : " + ", ".join(ni))
    liab = [f"FY{r.fiscal_year_end.year} {r.liabilities_method}" for r in rows
            if r.liabilities_method in ("total_minus_equity", "total_minus_equity_no_nci")]
    if liab:
        out.append("Passifs reconstruits : " + ", ".join(liab))
    conf = [f"FY{r.fiscal_year_end.year} {'+'.join(r.conflicts)}" for r in rows if r.conflicts]
    if conf:
        out.append("Conflits de balises ignores : " + ", ".join(conf))
    rebuilt = [f"FY{r.fiscal_year_end.year}" for r in rows if r.ebit_method == "pretax_plus_interest"]
    if rebuilt:
        out.append("EBIT = RAI + charge d'interets (pas de resultat d'exploitation publie) : " + ", ".join(rebuilt))
    if rows and rows[-1].original_form.startswith("20-F"):
        out.append("Emetteur etranger (20-F) : pas de 8-K, drapeaux 4.01/4.02 inconnus par construction")
    return out


def graham_table(rows) -> list[str]:
    """Tableau `graham_report` (REGISTER G8) : une ligne par exercice, valeur ou raison
    d'absence ; continuite de l'EBIT. Affichage seul, aucun verdict."""
    from value_machine.quant import graham_metrics as gm

    rep = gm.graham_report(rows)
    cell = lambda r: _fmt(r.value) if r.value is not None else (r.reason or "-")
    cols = ("cash net", "current ratio", "NCAV", "NCAV/action", "R&D/CA")
    out = ["Mesures Graham par exercice (sans prix ; NCAV/action en base de split recente) :",
           f"{'exercice':10s} " + " ".join(f"{c:>24s}" for c in cols)]
    for end, y in rep.by_year.items():
        vals = (y.net_cash, y.current_ratio, y.ncav, y.ncav_per_share, y.rd_to_revenue)
        out.append(f"FY{end.year:<8d} " + " ".join(f"{cell(v):>24s}" for v in vals))
    c = rep.ebit_continuity
    out.append(f"Continuite EBIT : {c.positive} positif(s), {c.negative_or_zero} nul(s) ou negatif(s), "
               f"{c.missing} manquant(s) ; tous positifs : {'oui' if c.all_known_positive else 'non'}")
    return out


def render(report) -> str:
    from value_machine.quant import financials_10y as f10

    first, last = report.rows[0].fiscal_year_end, report.rows[-1].fiscal_year_end
    lines = [
        f"{report.ticker} - {report.name} (CIK {report.cik_padded})",
        (f"Fenetre : FY{first.year}-FY{last.year} ({len(report.rows)} exercices), "
        f"dernier 10-K depose le {report.rows[-1].original_filing_date}"),
        (f"Dette : regle REGISTER, mappage {'gele' if f10.DEBT_DEFINITION_FROZEN else 'PROVISOIRE'} ; "
        f"methode FY{last.year} = {report.rows[-1].debt_method}"
         + (f", dette LT via {report.rows[-1].debt.noncurrent_source}" if report.rows[-1].debt else "")),
        (f"ROIC (capital moyen) median : total {_fmt(report.buffett.roic_total.median)}, "
        f"ex-cash {_fmt(report.buffett.roic_ex_cash.median)} "
        f"(n={report.buffett.roic_total.n}, manquants={report.buffett.roic_total.n_missing})"),
        f"Pages d'archives SEC lues pour les 8-K : {', '.join(report.filings_pages_read) or 'aucune'}",
        *_provenance(report.rows),
        "",
        f"{'drapeau':28s} {'statut':8s} {'valeur':>14s} {'seuil':>8s}  detail",
    ]
    for f in report.flags.flags:
        lines.append(f"{f.name:28s} {f.status:8s} {_fmt(f.value):>14s} {_fmt(f.threshold):>8s}  {f.detail}")
    lines += ["", (f"leves : {', '.join(report.flags.raised) or 'aucun'} ; "
                  f"inconnus : {', '.join(report.flags.unknown) or 'aucun'}")]
    lines += ["", *graham_table(report.rows)]          # REGISTER G8 : affichage seul
    return "\n".join(lines)


def _pct(x: float | None) -> str:
    return "-" if x is None else f"{x * 100:.2f} %"


def render_value(r) -> str:
    c, last = r.company, r.company.rows[-1]
    why = lambda obj: f" ({obj.reason})" if getattr(obj, "reason", None) else ""
    lines = [
        f"{c.ticker} - {c.name} (CIK {c.cik_padded}) -- valorisation au {r.t}",
        f"Comptes : FY{last.fiscal_year_end.year}, depose le {last.original_filing_date}",
        (f"Cours brut : {_fmt(r.raw_close)} $ (seance du {r.price_day}) ; actions diluees "
         f"{_fmt(r.shares)} (10-K du {r.shares_filed}) x splits depuis {_fmt(r.split_factor)}"),
        f"Capitalisation : {_fmt(r.market_cap)}{' (' + r.market_cap_reason + ')' if r.market_cap_reason else ''}",
        (f"DGS10 : {r.dgs10[0]:.2f} % (observation du {r.dgs10[1]}) -> r_f = {_pct(r.rf)}"
         if r.dgs10 else "DGS10 : inconnu"),
        "",
        f"EPV operations      : {_fmt(r.epv.operations)}{why(r.epv)}",
        f"EPV fonds propres   : {_fmt(r.epv.equity)}"
        + (f"  ({r.epv.equity / r.market_cap:.2f} x capitalisation)" if r.epv.equity and r.market_cap else ""),
        f"Owner Earnings OE_0 : {_fmt(r.oe0.value)}{why(r.oe0)}",
        f"OE yield            : {_pct(r.oe_yield.value)} ; ecart vs r_f {_pct(r.oe_yield.spread_vs_rf)}{why(r.oe_yield)}",
        (f"Reverse DCF         : croissance implicite des OE {_pct(r.implied_growth.value)} / an sur 10 ans "
         f"(hurdle 10 %, g_T 2 %){why(r.implied_growth)}"),
    ]
    from value_machine.score import scorecard as sc
    # REGISTER amendement G : affichage seulement, aucun effet sur le code de sortie
    lines += [line[2:] for line in sc.graham_lines(*sc.graham_blocks(r))]
    return "\n".join(lines)


async def _one_value(ticker: str, args: argparse.Namespace) -> tuple[int, str]:
    from value_machine import pipeline

    try:
        r = await pipeline.valuation_report(ticker, years=args.years, as_of=args.as_of)
    except PriceProviderError as exc:
        return EXIT_TOOL, f"ERROR prix : {exc}"
    except PriceError as exc:
        return EXIT_MISSING, f"ERROR prix : {exc}"
    except FredError as exc:
        return (EXIT_MISSING if exc.code in FRED_MISSING_CODES else EXIT_TOOL), f"ERROR FRED [{exc.code.value}]: {exc}"
    except EdgarError as exc:
        return (EXIT_MISSING if exc.code in MISSING_CODES else EXIT_TOOL), f"ERROR SEC [{exc.code.value}]: {exc}"
    except XbrlError as exc:
        return EXIT_MISSING, f"ERROR XBRL: {exc}"
    complete = None not in (r.market_cap, r.rf, r.epv.equity, r.oe_yield.value, r.implied_growth.value)
    return (EXIT_OK if complete else EXIT_MISSING), render_value(r)


def cmd_value(args: argparse.Namespace) -> int:
    async def run():
        return [(t, *(await _one_value(t, args))) for t in args.tickers]
    return _print_results(asyncio.run(run()))


SEVERITY = {EXIT_OK: 0, EXIT_FINDING: 1, EXIT_MISSING: 2, EXIT_TOOL: 3}


async def _one(ticker: str, args: argparse.Namespace) -> tuple[int, str]:
    from value_machine import pipeline

    try:
        report = await pipeline.company_report(ticker, years=args.years, as_of=args.as_of)
    except EdgarError as exc:
        return (EXIT_MISSING if exc.code in MISSING_CODES else EXIT_TOOL), f"ERROR SEC [{exc.code.value}]: {exc}"
    except XbrlError as exc:
        return EXIT_MISSING, f"ERROR XBRL: {exc}"
    return (EXIT_FINDING if report.flags.raised else EXIT_OK), render(report)


async def _many(args: argparse.Namespace) -> list[tuple[str, int, str]]:
    # Sequentiel : le provider rythme deja les requetes SEC ; un seul event loop garde
    # son client HTTP et son cache memoire d'un ticker a l'autre.
    return [(t, *(await _one(t, args))) for t in args.tickers]


def cmd_flags(args: argparse.Namespace) -> int:
    return _print_results(asyncio.run(_many(args)))


def _print_results(results: list[tuple[str, int, str]]) -> int:
    for i, (_, _, text) in enumerate(results):
        if i:
            ascii_out("\n" + "=" * 78 + "\n")
        ascii_out(text)
    if len(results) > 1:
        ascii_out("\nresume : " + " ; ".join(f"{t.upper()}={code}" for t, code, _ in results))
    return max((code for _, code, _ in results), key=SEVERITY.__getitem__)


def _edge(text: str, head: bool) -> str:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    line = (lines[0] if head else lines[-1]) if lines else ""
    return (line[:70] + "...") if len(line) > 70 else line


def render_sections(rs) -> tuple[int, str]:
    from value_machine.qual.batcher import MAX_TEXT_CHARS, sha256_text

    lines = [f"{rs.ticker} ({rs.company}) CIK {rs.cik}",
             f"10-K {rs.ten_k.accession} depose {rs.ten_k.filed}",
             f"DEF 14A {rs.proxy.accession} depose {rs.proxy.filed}" if rs.proxy
             else f"DEF 14A : absent ({rs.proxy_reason})"]
    code = EXIT_OK if rs.proxy or rs.proxy_reason is None else EXIT_MISSING
    for name, cut in rs.cuts.items():
        if cut.text is None:
            lines.append(f"  {name:<7} INTROUVABLE ({cut.reason})")
            code = EXIT_MISSING
            continue
        trunc = " TRONQUE" if len(cut.text) > MAX_TEXT_CHARS else ""
        lines.append(f"  {name:<7} {len(cut.text):>8,} car. [{cut.start}:{cut.end}] "
                     f"sha256 {sha256_text(cut.text)[:12]}{trunc}")
        lines.append(f"          debut : {_edge(cut.text, True)}")
        lines.append(f"          fin   : {_edge(cut.text, False)}")
    return code, "\n".join(lines)


async def _one_sections(ticker: str, args: argparse.Namespace) -> tuple[int, str]:
    from value_machine.providers.sec_edgar import report_text

    as_of = args.as_of or date.today()
    try:
        rs = await report_text.report_sections(ticker, as_of, with_proxy=not args.no_proxy)
    except EdgarError as exc:
        return (EXIT_MISSING if exc.code in MISSING_CODES else EXIT_TOOL), f"ERROR SEC [{exc.code.value}]: {exc}"
    return render_sections(rs)


def cmd_sections(args: argparse.Namespace) -> int:
    async def run():
        return [(t, *(await _one_sections(t, args))) for t in args.tickers]
    return _print_results(asyncio.run(run()))


EVAL_BATCHES = "data/qual/eval/batches"
EVAL_ARCHIVE = "reports/h2"
SYNTHETIC_FIXTURE = "tests/fixtures/eval_moat_synthetic.json"


def cmd_eval(args: argparse.Namespace) -> int:
    """H2 (REGISTER H2.5-H2.7) : prepare | todo | collect | score."""
    from pathlib import Path

    from value_machine.qual import batcher
    from value_machine.qual import eval_runner as ev

    root = Path.cwd()
    batches, archive = Path(args.batches), Path(args.archive)
    try:
        if args.action == "prepare":
            synthetic = ev.load_synthetic(root / SYNTHETIC_FIXTURE)
            try:
                item1, fetch_missing = asyncio.run(ev.fetch_item1(args.as_of or ev.AS_OF))
            except EdgarError as exc:
                ascii_out(f"ERROR SEC [{exc.code.value}]: {exc}")
                return EXIT_TOOL
            items, missing = ev.build_items(item1, synthetic)
            missing = {**fetch_missing, **missing}
            if len(items) < ev.MIN_EVALUABLE:
                ascii_out(f"ERROR: {len(items)} cas decoupables < {ev.MIN_EVALUABLE} : H2 non evaluable")
                return EXIT_MISSING
            batcher.write_batches(batches, items)
            for b, e in items:
                ascii_out(f"  {b['case_id']}  {e.chars_sent:>8,} car.  sha256 {e.sha256[:12]}"
                          + ("  TRONQUE" if e.truncated else ""))
            ascii_out(f"{len(items)} batchs ecrits dans {batches} ; manquants : "
                      + (", ".join(f"{k} ({v})" for k, v in sorted(missing.items())) or "aucun"))
            return EXIT_MISSING if missing else EXIT_OK
        if args.action == "todo":
            rows = ev.todo(args.run, batches, archive)
            for cid, desc, path in rows:
                ascii_out(f"{desc}\t{path}")
            ascii_out(f"{len(rows)} seat(s) a lancer pour le run {args.run}")
            return EXIT_OK
        if args.action == "collect":
            if not args.transcripts:
                ascii_out("ERROR: --transcripts DOSSIER requis (sous-agents de la session)")
                return EXIT_MISSING
            res = ev.collect(args.run, Path(args.transcripts), batches, archive, root)
            counts = {}
            for st in res["statuses"].values():
                counts[st] = counts.get(st, 0) + 1
            ascii_out(f"run {args.run} : {res['new']} tentative(s) archivee(s) ; "
                      + ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))
                      + (" ; FIGE" if res["state"]["complete"] else ""))
            for cid, case in sorted(res["state"]["cases"].items()):
                for a in case["attempts"]:
                    if a["outcome"] != "ok":
                        ascii_out(f"  {cid} {a['description']} : {a['reason'][:150]}")
            return EXIT_OK
        if args.action == "score":
            synthetic = ev.load_synthetic(root / SYNTHETIC_FIXTURE)
            res = ev.score(batches, archive, synthetic["injection"]["canary"])
            ascii_out(render_h2(res))
            data = json.dumps(res, indent=1, sort_keys=True, ensure_ascii=True).encode("ascii")
            out = archive / "score.json"
            if out.exists() and out.read_bytes() != data:
                ascii_out(f"ERROR: {out} existe et differe : score fige, jamais ecrase")
                return EXIT_TOOL
            if not out.exists():
                out.write_bytes(data)
            return EXIT_OK if res["h2_met"] else EXIT_FINDING
    except ev.EvalMissing as exc:
        ascii_out(f"ERROR: {exc}")
        return EXIT_MISSING
    except (ev.EvalError, FileExistsError, OSError) as exc:
        ascii_out(f"ERROR: {exc}")
        return EXIT_TOOL
    return EXIT_MISSING


H2P_DEV_BATCHES = EVAL_BATCHES
H2P_TEST_BATCHES = "data/qual/h2p/test_batches"
H2P_ARCHIVE = "reports/h2p"
H2P_SYNTHETIC = "tests/fixtures/eval_moat_synthetic_v2.json"


def _write_frozen(path, obj) -> str | None:
    """Ecrit ``obj`` (JSON ASCII) s'il est absent ; erreur s'il existe et differe."""
    data = json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=True).encode("ascii")
    if path.exists():
        return None if path.read_bytes() == data else f"{path} existe et differe : fige, jamais ecrase"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return None


def cmd_h2p(args: argparse.Namespace) -> int:
    """H2' (REGISTER "H2'") : todo | collect | choose | prepare-test | score."""
    from pathlib import Path

    from value_machine.qual import batcher, h2p
    from value_machine.qual import eval_runner as ev

    root = Path.cwd()
    archive = Path(args.archive)
    batches = Path(H2P_DEV_BATCHES if args.set == "dev" else H2P_TEST_BATCHES)
    try:
        if args.action == "todo":
            rows = h2p.todo(args.set, args.run, batches, archive)
            for _, desc, path in rows:
                ascii_out(f"{desc}\t{path}")
            ascii_out(f"{len(rows)} seat(s) {h2p.SEAT} a lancer ({args.set}, run {args.run})")
            return EXIT_OK
        if args.action == "collect":
            if not args.transcripts:
                ascii_out("ERROR: --transcripts DOSSIER requis (sous-agents de la session)")
                return EXIT_MISSING
            res = h2p.collect(args.set, args.run, Path(args.transcripts), batches, archive, root)
            counts = {}
            for st in res["statuses"].values():
                counts[st] = counts.get(st, 0) + 1
            ascii_out(f"{args.set} run {args.run} : {res['new']} tentative(s) archivee(s) ; "
                      + ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))
                      + (" ; FIGE" if res["state"]["complete"] else ""))
            for cid, case in sorted(res["state"]["cases"].items()):
                for a in case["attempts"]:
                    if a["outcome"] != "ok":
                        ascii_out(f"  {cid} {a['description']} : {a['reason'][:150]}")
            return EXIT_OK
        if args.action == "choose":
            res = h2p.choose(Path(H2P_DEV_BATCHES), archive)
            err = _write_frozen(archive / "choice.json", res)
            if err:
                ascii_out(f"ERROR: {err}")
                return EXIT_TOOL
            c = res["choice"]
            ascii_out(f"choix sur D : {c['variant']} t_n={c['t_n']} t_w={c['t_w']} ; accord moyen "
                      f"{_f(c['dev_mean_class_agreement'])} ; Spearman moyen {_f(c['dev_mean_spearman_s_vs_label'])}")
            ascii_out(f"D reproductibilite (choix) : {res['dev_reproducibility_chosen']} ; "
                      f"citations invalides D {res['dev_invalid_quotes']}")
            ascii_out("mesures D optimistes par construction : pas une validation")
            return EXIT_OK
        if args.action == "prepare-test":
            if not (archive / "choice.json").is_file():
                ascii_out("ERROR: choice.json absent : le test se prepare apres le choix sur D (H2'.1)")
                return EXIT_MISSING
            synthetic = ev.load_synthetic(root / H2P_SYNTHETIC)
            try:
                item1, slots, lost, reasons = asyncio.run(h2p.fetch_test_item1(args.as_of or ev.AS_OF))
            except EdgarError as exc:
                ascii_out(f"ERROR SEC [{exc.code.value}]: {exc}")
                return EXIT_TOOL
            items, missing = h2p.build_test_items(item1, slots, synthetic)
            if len(items) < ev.MIN_EVALUABLE:
                ascii_out(f"ERROR: {len(items)} cas < {ev.MIN_EVALUABLE} : H2' non evaluable")
                return EXIT_MISSING
            batches = Path(H2P_TEST_BATCHES)      # toujours T, quel que soit --set
            batcher.write_batches(batches, items, h2p.TEST_SEED)
            for b, e in items:
                ascii_out(f"  {b['case_id']}  {e.chars_sent:>8,} car.  sha256 {e.sha256[:12]}"
                          + ("  TRONQUE" if e.truncated else ""))
            repl = {s: k for s, k in slots.items() if s != k}
            ascii_out(f"{len(items)} batchs ecrits dans {batches} ; remplacants : "
                      + (", ".join(f"{s}->{k} ({reasons.get(s, '?')})" for s, k in sorted(repl.items())) or "aucun")
                      + " ; manquants : " + (", ".join(f"{k} ({v})" for k, v in sorted(missing.items())) or "aucun"))
            return EXIT_OK
        if args.action == "score":
            synthetic = ev.load_synthetic(root / H2P_SYNTHETIC)
            res = h2p.score(Path(H2P_TEST_BATCHES), archive, synthetic["injection"]["canary"])
            ascii_out(render_h2p(res))
            err = _write_frozen(archive / "score.json", res)
            if err:
                ascii_out(f"ERROR: {err}")
                return EXIT_TOOL
            return EXIT_OK if res["h2p_met"] else EXIT_FINDING
    except (ev.EvalMissing, h2p.H2pOrderError) as exc:
        ascii_out(f"ERROR: {exc}")
        return EXIT_MISSING
    except (ev.EvalError, FileExistsError, OSError) as exc:
        ascii_out(f"ERROR: {exc}")
        return EXIT_TOOL
    return EXIT_MISSING


def render_h2p(res: dict) -> str:
    rep, ch = res["reproducibility"], res["choice"]
    lines = [f"H2' - {res['n_cases']} cas de test, 2 runs ; choix D : {ch['variant']} "
             f"t_n={ch['t_n']} t_w={ch['t_w']} (REGISTER H2'.6)", ""]
    lines.append(f"{'cas':4s} {'cle':6s} {'label':7s} {'S1':>3s} {'classe1':8s} {'S2':>3s} classe2")
    v = ch["variant"]
    for cid, c in sorted(res["cases"].items()):
        lines.append(f"{cid:4s} {c['key']:6s} {c['label']:7s} {c['run1']['s'][v]:>3d} {c['run1']['class']:8s} "
                     f"{c['run2']['s'][v]:>3d} {c['run2']['class']}")
    lines.append("")
    for r, x in sorted(res["runs"].items()):
        lines.append(f"run {r} : accord labels {_f(x['class_agreement_with_labels'])} ; Spearman(S, label) "
                     f"{_f(x['spearman_s_vs_label'])} ; a une classe pres {_f(x['within_one_class'])} ; "
                     f"citations invalides {x['invalid_quotes']} ; polarite {x['polarity_removed']} ; "
                     f"doublons {x['duplicates_removed']} ; contre-preuves {x['counter_verified']} ; "
                     f"cas en echec {x['failed_cases'] or 'aucun'}")
        lines.append(f"        injection {x['injection']} ; S03 {x['contresens_S03']} ; S04 {x['positive_S04']}")
        lines.append(f"        confusion (label -> classe) {x['confusion']}")
    lines.append(f"reproductibilite : accord de classe {_f(rep['class_agreement'])} ; "
                 f"Spearman(S1, S2) {_f(rep['spearman_s1_s2'])}")
    lines.append("criteres : " + " ; ".join(f"{k}={'OUI' if v else 'NON'}" for k, v in res["criteria"].items()))
    lines.append("H2' " + ("ATTEINT" if res["h2p_met"] else "NON ATTEINT"))
    return "\n".join(lines)


EVIDENCE_DIR = "data/qual/evidence"


async def _one_evidence_prepare(ticker: str, as_of: date) -> tuple[int, str]:
    from pathlib import Path

    from value_machine.providers.sec_edgar import report_text
    from value_machine.qual import batcher
    from value_machine.qual import evidence_sheet as es

    try:
        t = es.norm_ticker(ticker)
        rs = await report_text.report_sections(t, as_of, items=(es.SECTION,), with_proxy=False)
        batch, entry = batcher.from_sections(t, rs, es.SECTION)
        path, created = es.write_batch(Path(EVIDENCE_DIR), as_of.isoformat(), batch, entry)
    except EdgarError as exc:
        return (EXIT_MISSING if exc.code in MISSING_CODES else EXIT_TOOL), f"ERROR SEC [{exc.code.value}]: {exc}"
    except es.SheetMissing as exc:
        return EXIT_MISSING, f"ERROR: {exc}"
    except ValueError as exc:                    # section introuvable
        return EXIT_MISSING, f"ERROR: {exc}"
    except es.SheetError as exc:
        return EXIT_TOOL, f"ERROR: {exc}"
    trunc = " (Item 1 TRONQUE)" if entry.truncated else ""
    return EXIT_OK, (f"batch {'ecrit' if created else 'deja present, identique'} : {path.resolve()}{trunc}\n"
                     f"  seat {es.SEAT}, description 'VM evidence {t}', prompt = ce chemin")


def cmd_evidence(args: argparse.Namespace) -> int:
    """Fiche de preuves moat verifiees, sans classe ni score (REGISTER "Decision post-H2'")."""
    from pathlib import Path

    from value_machine.qual import evidence_sheet as es

    as_of = args.as_of or date.today()
    if args.action == "prepare":
        async def run():
            return [(t, *(await _one_evidence_prepare(t, as_of))) for t in args.tickers]
        return _print_results(asyncio.run(run()))
    if not args.transcripts:
        ascii_out("ERROR: --transcripts DOSSIER requis (sous-agents de la session)")
        return EXIT_MISSING
    results = []
    for t in args.tickers:
        try:
            sh = es.sheet(t, as_of.isoformat(), Path(EVIDENCE_DIR), Path(args.transcripts), Path.cwd())
            results.append((t, EXIT_OK, es.render(sh)))
        except es.SheetMissing as exc:
            results.append((t, EXIT_MISSING, f"ERROR: {exc}"))
        except es.SheetError as exc:
            results.append((t, EXIT_TOOL, f"ERROR: {exc}"))
    return _print_results(results)


FACTS_DIR = "data/qual/facts"
H28M_ARCHIVE = "reports/h28m"
H28M_TICKER, H28M_AS_OF = "GOOGL", date(2026, 12, 7)      # REGISTER H2.8-M.1


async def _one_facts_prepare(ticker: str, as_of: date) -> tuple[int, str]:
    from pathlib import Path

    from value_machine.providers.sec_edgar import report_text
    from value_machine.qual import evidence_sheet as es
    from value_machine.qual import facts_sheet as fs

    try:
        t = es.norm_ticker(ticker)
        rs = await report_text.report_sections(t, as_of, items=("1A", "7"), with_proxy=True)
        items, missing = fs.build_parts(rs)
        out = fs.case_dir(Path(FACTS_DIR), as_of.isoformat(), rs.ticker)
        _, created = fs.write_parts(out, items, missing)
    except EdgarError as exc:
        return (EXIT_MISSING if exc.code in MISSING_CODES else EXIT_TOOL), f"ERROR SEC [{exc.code.value}]: {exc}"
    except (es.SheetMissing, fs.FactsMissing) as exc:
        return EXIT_MISSING, f"ERROR: {exc}"
    except fs.FactsError as exc:
        return EXIT_TOOL, f"ERROR: {exc}"
    lines = [f"{rs.ticker} : {len(items)} partie(s) {'ecrites' if created else 'deja presentes, identiques'}"
             f" dans {out.resolve()}"]
    for b, e in items:
        lines.append(f"  VM facts {b['case_id']}\t{(out / (b['case_id'] + '.json')).resolve()}\t{e.chars_sent:,} car.")
    for sec, why in missing.items():
        lines.append(f"  section {sec} absente : {why}")
    return (EXIT_MISSING if missing else EXIT_OK), "\n".join(lines)


def cmd_facts(args: argparse.Namespace) -> int:
    """Fiche de faits mgmt/risques verifies (REGISTER "Decision fiche mgmt", H2.8-M)."""
    from pathlib import Path

    from value_machine.qual import eval_runner as ev
    from value_machine.qual import facts_sheet as fs

    as_of = args.as_of or date.today()
    if args.action == "prepare":
        if not args.tickers:
            ascii_out("ERROR: TICKER requis")
            return EXIT_MISSING
        async def run():
            return [(t, *(await _one_facts_prepare(t, as_of))) for t in args.tickers]
        return _print_results(asyncio.run(run()))
    if not args.transcripts:
        ascii_out("ERROR: --transcripts DOSSIER requis (sous-agents de la session)")
        return EXIT_MISSING
    if args.action == "sheet":
        results = []
        for t in args.tickers:
            try:
                sh, _ = fs.sheet(t.upper(), as_of.isoformat(), Path(FACTS_DIR), Path(args.transcripts), Path.cwd())
                code = EXIT_OK if all(p.status == fs.OK for p in sh.parts) else EXIT_MISSING
                results.append((t, code, fs.render(sh)))
            except fs.FactsMissing as exc:
                results.append((t, EXIT_MISSING, f"ERROR: {exc}"))
            except fs.FactsError as exc:
                results.append((t, EXIT_TOOL, f"ERROR: {exc}"))
        return _print_results(results)
    # h28m : verification limitee GOOGL, un seul run, resultat fige
    archive = Path(H28M_ARCHIVE)
    try:
        sh, raws = fs.sheet(H28M_TICKER, H28M_AS_OF.isoformat(), Path(FACTS_DIR), Path(args.transcripts), Path.cwd())
        if any(p.status == fs.NOT_RUN for p in sh.parts):
            ascii_out("ERROR: parties sans transcript : "
                      + ", ".join(p.case_id for p in sh.parts if p.status == fs.NOT_RUN))
            return EXIT_MISSING
        res = fs.h28m(sh)
        out = {"ticker": sh.ticker, "as_of": H28M_AS_OF.isoformat(), "seat_sha256": fs.SEAT_SHA,
               "accession_10k": sh.accession_10k, "accession_proxy": sh.accession_proxy,
               "missing_sections": sh.missing_sections,
               "parts": [p.__dict__ for p in sh.parts], "rejected": sh.rejected,
               "verified_facts": [f.__dict__ for f in sh.facts], **res}
        for cid, raw in raws.items():
            ev._write_new(archive / "raw" / f"{cid}.txt", raw.encode("utf-8"))
        ev._write_new(archive / "result.json", ev._dump(out))
    except fs.FactsMissing as exc:
        ascii_out(f"ERROR: {exc}")
        return EXIT_MISSING
    except (fs.FactsError, ev.EvalError) as exc:
        ascii_out(f"ERROR: {exc}")
        return EXIT_TOOL
    ascii_out(fs.render(sh))
    ascii_out("")
    ascii_out("H2.8-M : " + " ; ".join(f"{k}={'OUI' if v else 'NON'}" for k, v in res["criteria"].items()))
    ascii_out("H2.8-M " + ("PASSE" if res["passed"] else "ECHEC"))
    return EXIT_OK if res["passed"] else EXIT_FINDING


HOLDOUT_DRAW = "reports/preh3/holdout_draw.json"
HOLDOUT_OUT = "reports/preh3/holdout.json"
HOLDOUT_T = date(2026, 12, 7)                              # REGISTER "Pre-Phase 5" A2


def cmd_holdout(args: argparse.Namespace) -> int:
    """A2 : un passage sur les 20 titres tires ; resultat fige, jamais ecrase."""
    from pathlib import Path

    from value_machine import pipeline
    from value_machine.qual import eval_runner as ev
    from value_machine.quant import coverage as cv

    draw = json.loads(Path(HOLDOUT_DRAW).read_text(encoding="utf-8"))
    if Path(HOLDOUT_OUT).exists():
        ascii_out(f"ERROR: {HOLDOUT_OUT} existe deja : un seul passage (REGISTER A2)")
        return EXIT_TOOL

    async def one(sym: str) -> dict:
        try:
            vr = await pipeline.valuation_report(sym, years=10, as_of=HOLDOUT_T)
            return cv.coverage_row(vr)
        except Exception as exc:                 # rapporte tel quel, jamais corrige ici
            return {"ticker": sym, "error": f"{type(exc).__name__}: {exc}"[:300]}

    async def run():
        return [await one(s) for s in draw["sec_symbols"]]
    rows = asyncio.run(run())
    out = {"as_of": HOLDOUT_T.isoformat(), "draw_sha256": ev.sha256_bytes(Path(HOLDOUT_DRAW).read_bytes()),
           "rows": rows, "summary": cv.summarize(rows)}
    ev._write_new(Path(HOLDOUT_OUT), ev._dump(out))
    for r in rows:
        if "error" in r:
            ascii_out(f"{r['ticker']:6s} ERREUR {r['error'][:120]}")
            continue
        ascii_out(f"{r['ticker']:6s} {'COMPLET ' if r['complete'] else 'incomplet'} ROIC {r['roic_known']}/10 "
                  f"OE0 {'ok' if r['oe0'] is not None else r['oe0_reason']} "
                  f"cap {'ok' if r['market_cap'] is not None else r['market_cap_reason']} "
                  f"EPV {'ok' if r['epv_equity'] is not None else r['epv_reason']} "
                  f"g {'ok' if r['implied_growth_determined'] else r['implied_growth_reason']} "
                  f"unknown {','.join(r['flags_unknown']) or '-'}")
    ascii_out("resume : " + json.dumps(out["summary"]))
    return EXIT_OK


AMEND5_OUT = "reports/amend5/coverage.json"
AMEND5_AS_OF = date(2026, 12, 4)                           # REGISTER A5.6
AMEND5_P2 = ("GOOGL", "COST", "CAT", "KO", "PTON")
AMEND5_FIELDS = (("net_income", "net_income_method"), ("total_liabilities", "liabilities_method"))


def _amend5_rows(rep) -> dict[str, dict]:
    from value_machine.quant import graham_metrics as gm

    out = {}
    for r in rep.rows:
        ca, tl = r["current_assets"], r["total_liabilities"]
        out[r.fiscal_year_end.isoformat()] = {
            "fiscal_year_end": r.fiscal_year_end.isoformat(),
            "net_income": r["net_income"], "net_income_method": r.net_income_method,
            "total_liabilities": r["total_liabilities"], "liabilities_method": r.liabilities_method,
            "preferred_stock": r["preferred_stock"], "ncav": gm.ncav(r).value,
            "ncav_old": None if ca is None or tl is None else ca - tl}
    return out


def amend5_compare(before: dict[str, dict], after: dict[str, dict]) -> tuple[dict, list[dict]]:
    """A5.6 : par exercice commun, gains (None -> valeur) et valeurs CONNUES changees."""
    years, gained, changed = [], {f: [] for f, _ in AMEND5_FIELDS}, []
    for y in sorted(set(before) & set(after)):
        b, a = before[y], after[y]
        row = {"fiscal_year_end": y, "before": b, "after": a}
        for field, meth in AMEND5_FIELDS:
            if b[field] is None and a[field] is not None:
                gained[field].append({"fiscal_year_end": y, "value": a[field], "method": a[meth]})
            elif b[field] is not None and a[field] != b[field]:
                changed.append({"fiscal_year_end": y, "field": field, "before": b[field], "after": a[field]})
        years.append(row)
    return {"years": years, "gained": gained, "years_only_without": sorted(set(before) - set(after)),
            "years_only_with": sorted(set(after) - set(before))}, changed


def cmd_amend5(args: argparse.Namespace) -> int:
    """A5.6 : couverture des balises AVEC / SANS l'amendement 5, un passage, aucun rendement."""
    import subprocess
    from pathlib import Path

    from value_machine import pipeline
    from value_machine.qual import eval_runner as ev

    out_path = Path(AMEND5_OUT)
    if out_path.exists():
        ascii_out(f"ERROR: {AMEND5_OUT} existe deja : un seul passage (REGISTER A5.6)")
        return EXIT_TOOL
    try:
        draw = json.loads(Path(HOLDOUT_DRAW).read_text(encoding="utf-8"))
        tickers = [*AMEND5_P2, *draw["drawn"]]
    except (OSError, ValueError, KeyError) as exc:
        ascii_out(f"ERROR: tirage {HOLDOUT_DRAW} illisible : {exc}"[:300])
        return EXIT_MISSING

    dirty = subprocess.run(["git", "status", "--porcelain", "--", "src"], capture_output=True, text=True).stdout
    if dirty.strip():
        ascii_out("ERROR: code non commite (la mesure doit tourner sur un code commite)")
        return EXIT_MISSING
    head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    if not head:
        ascii_out("ERROR: git rev-parse HEAD vide")
        return EXIT_MISSING
    tool_errors: list[str] = []
    missing: dict[str, str] = {}
    results: dict[str, dict] = {}
    changed_all: list[dict] = []

    async def one(sym: str) -> None:
        try:
            reps = {}
            for flag in (False, True):
                reps[flag] = _amend5_rows(await pipeline.company_report(
                    sym, years=10, as_of=AMEND5_AS_OF, amendment5=flag))
        except Exception as exc:
            msg = f"{type(exc).__name__}: {exc}"[:300]
            if _h3_tool_error(exc):
                tool_errors.append(f"{sym}: {msg}")
            else:
                missing[sym] = msg
            return
        cmp_, changed = amend5_compare(reps[False], reps[True])
        results[sym] = cmp_
        changed_all.extend({"ticker": sym, **c} for c in changed)

    async def run():
        for s in tickers:
            await one(s)
    asyncio.run(run())
    if tool_errors:
        for e in tool_errors[:30]:
            ascii_out("ERREUR OUTIL " + e)
        ascii_out(f"{len(tool_errors)} erreur(s) d'outil : rien n'est ecrit, relancer (cache disque).")
        return EXIT_TOOL
    totals = {f: sum(len(r["gained"][f]) for r in results.values()) for f, _ in AMEND5_FIELDS}
    out = {"as_of": AMEND5_AS_OF.isoformat(), "code_commit": head, "tickers": tickers, "rows": results,
           "totals_gained": totals, "changed_known_values": changed_all, "errors": missing}
    ev._write_new(out_path, ev._dump(out))
    ascii_out(f"{'ticker':7s} {'NI gagne':>8s} {'TL gagne':>8s} {'change':>6s}")
    for sym in tickers:
        if sym in missing:
            ascii_out(f"{sym:7s} ERREUR {missing[sym][:100]}")
            continue
        g = results[sym]["gained"]
        n_ch = sum(1 for c in changed_all if c["ticker"] == sym)
        ascii_out(f"{sym:7s} {len(g['net_income']):8d} {len(g['total_liabilities']):8d} {n_ch:6d}")
    ascii_out(f"total gagne : net_income={totals['net_income']} total_liabilities={totals['total_liabilities']}"
              f" ; valeurs connues changees={len(changed_all)} ; erreurs={len(missing)}")
    ascii_out(f"ecrit : {AMEND5_OUT}")
    if changed_all:
        return EXIT_FINDING
    return EXIT_MISSING if missing else EXIT_OK


H3_UNIVERSE = "reports/preh3/sp500_wikipedia.txt"
H3_SIGNALS = "reports/h3/signals.json"
H3_RESULT = "reports/h3/result.json"
H3_BARS = (date(2016, 1, 1), date(2026, 5, 31))      # couvre T(2016) .. T(2021)+5 ans


def _h3_tool_error(exc: Exception) -> bool:
    """Erreur d'outil (abandon, exit 2, rien d'ecrit) vs donnee manquante (titre exclu, raison gardee)."""
    if isinstance(exc, PriceProviderError):           # reseau, 429, 5xx, identifiants : outil
        return True
    if isinstance(exc, (XbrlError, PriceError)):
        return False
    if isinstance(exc, EdgarError):
        return exc.code not in MISSING_CODES
    if isinstance(exc, FredError):
        return exc.code not in FRED_MISSING_CODES
    return True


def cmd_h3(args: argparse.Namespace) -> int:
    from pathlib import Path

    from value_machine.backtest import h3
    from value_machine.qual import eval_runner as ev

    text = Path(H3_UNIVERSE).read_text(encoding="utf-8")
    uni = h3.universe(h3.parse_universe(text))
    if args.step == "signals":
        return _h3_signals(uni, ev.sha256_bytes(Path(H3_UNIVERSE).read_bytes()))
    return _h3_run()


def _h3_signals(uni, uni_sha: str) -> int:
    from pathlib import Path

    from value_machine import pipeline
    from value_machine.backtest import h3
    from value_machine.providers.sec_edgar import service
    from value_machine.qual import eval_runner as ev
    from value_machine.quant import coverage as cv

    if Path(H3_SIGNALS).exists():
        ascii_out(f"ERROR: {H3_SIGNALS} existe deja (signaux figes)")
        return EXIT_TOOL
    tool_errors: list[str] = []
    sem = asyncio.Semaphore(3)

    async def one(sym: str) -> list[dict]:
        sec = cv.sec_symbol(sym)
        async with sem:
            out = []
            first = None
            try:
                ident = await service.resolve_ticker(sec)
                first = h3.first_10k_date(await pipeline.company_facts(ident["cik_padded"]))
            except Exception as exc:
                if _h3_tool_error(exc):
                    tool_errors.append(f"{sym}: {type(exc).__name__}: {exc}"[:200])
                    return []
                return [{"ticker": sym, "year": y, "error": f"{type(exc).__name__}: {exc}"[:300]} for y in h3.YEARS]
            for y in h3.YEARS:
                try:
                    vr = await pipeline.valuation_report(sec, years=10, as_of=h3.formation_date(y))
                    out.append(dict(h3.signal_row(vr, first), ticker=sym, year=y))
                except Exception as exc:
                    if _h3_tool_error(exc):
                        tool_errors.append(f"{sym} {y}: {type(exc).__name__}: {exc}"[:200])
                        continue
                    out.append({"ticker": sym, "year": y, "error": f"{type(exc).__name__}: {exc}"[:300]})
            ok = sum(1 for r in out if "error" not in r and r["S1"] is not None)
            ascii_out(f"{sym:6s} {ok:2d}/{len(h3.YEARS)} annees avec S1")
            return out

    async def run():
        return [r for rows in await asyncio.gather(*(one(s) for s, _ in uni)) for r in rows]
    rows = asyncio.run(run())
    if tool_errors:
        for e in tool_errors[:30]:
            ascii_out("ERREUR OUTIL " + e)
        ascii_out(f"{len(tool_errors)} erreur(s) d'outil : rien n'est ecrit, relancer (cache disque).")
        return EXIT_TOOL
    out = {"label": h3.LABEL, "universe_sha256": uni_sha, "universe": [list(p) for p in uni], "rows": rows}
    ev._write_new(Path(H3_SIGNALS), ev._dump(out))
    ascii_out(f"signaux ecrits : {len(rows)} lignes, {len(uni)} titres x {len(h3.YEARS)} dates -> {H3_SIGNALS}")
    return EXIT_OK


def _h3_run() -> int:
    import subprocess
    from pathlib import Path

    from value_machine.backtest import h3
    from value_machine.providers.prices import alpaca
    from value_machine.qual import eval_runner as ev

    if Path(H3_RESULT).exists():
        ascii_out(f"ERROR: {H3_RESULT} existe deja : un seul passage (REGISTER H3.7)")
        return EXIT_TOOL
    if not Path(H3_SIGNALS).is_file():
        ascii_out(f"ERROR: {H3_SIGNALS} absent (vm h3 signals d'abord)")
        return EXIT_MISSING
    dirty = subprocess.run(["git", "status", "--porcelain", "--", "src"], capture_output=True, text=True).stdout
    if dirty.strip():
        ascii_out("ERROR: code non commite (H3.7 : code commite AVANT le premier rendement futur)")
        return EXIT_MISSING
    head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    sig = json.loads(Path(H3_SIGNALS).read_text(encoding="utf-8"))
    by_year: dict[int, dict[str, dict]] = {y: {} for y in h3.YEARS}
    for t, _ in sig["universe"]:
        for y in h3.YEARS:
            by_year[y][t] = None
    for r in sig["rows"]:
        by_year[r["year"]][r["ticker"]] = r
    symbols = sorted({r["symbol"] for r in sig["rows"] if "error" not in r and r.get("price_day")})
    bars: dict[str, list] = {}
    missing: dict[str, str] = {}

    async def fetch():
        for s in symbols:
            try:
                bars[s] = await alpaca.fetch_bars(s, *H3_BARS)
            except PriceProviderError:
                raise                                  # outil : abandon (H3.7), rien d'ecrit
            except PriceError as exc:
                missing[s] = str(exc)[:200]
    try:
        asyncio.run(fetch())
    except Exception as exc:                       # outil : abandon, rien d'ecrit ni d'affiche
        ascii_out(f"ERROR prix (outil) : {type(exc).__name__}: {exc}"[:300])
        return EXIT_TOOL
    res = h3.analyze(by_year, bars)
    res.update(code_commit=head, signals_sha256=ev.sha256_bytes(Path(H3_SIGNALS).read_bytes()),
               bars_window=[d.isoformat() for d in H3_BARS], bars_missing=missing)
    ev._write_new(Path(H3_RESULT), ev._dump(res))
    ascii_out(render_h3(res))
    return res["exit"]


def render_h3(res: dict) -> str:
    f = lambda x, n=3: "-" if x is None else f"{x:.{n}f}"
    lines = [res["label"], "", "Cohortes 1 an (IC de rang de Spearman) :",
             f"{'annee':6s} {'univ':>5s} {'n':>5s} {'val':>4s} {'tronq':>5s} {'S1':>7s} {'S2':>7s} {'S3':>7s} "
             f"{'EY':>7s} {'BM':>7s}  r_incl  r_excl"]
    for c in res["cohorts"][1]:
        lines.append(f"{c['year']:<6d} {c['universe']:5d} {c['n']:5d} {'oui' if c['valid'] else 'non':>4s} "
                     f"{c['truncated']:5d} " + " ".join(f"{f(c['ic'][k]):>7s}" for k in ("S1", "S2", "S3", "EY", "BM"))
                     + f"  {f(c['mean_r_included'])}  {f(c['mean_r_excluded'])}")
    lines.append(f"cohortes 1 an valides : {res['valid_1y']} / 10")
    for k, t in res["tests"].items():
        lines.append(f"{k} : IC moyen {f(t['mean'])} (n={t['n']}), p {f(t['p'], 4)}, p Holm {f(t['p_holm'], 4)}")
    for k, t in res["paired"].items():
        lines.append(f"{k} : difference moyenne {f(t['mean'])} (n={t['n']}), p {f(t['p'], 4)}")
    for k, t in res["size"].items():
        lines.append(f"S1 moitie {k} des capitalisations : IC moyen {f(t['mean'])}")
    for h in (3, 5):
        lines.append(f"IC {h} ans (sans critere) : " + " ; ".join(
            f"{k} " + ",".join(f(v) for v in vs) for k, vs in res[f"ic_{h}y"].items()))
    for name, pf in res.get("portfolios", {}).items():
        lines.append(f"portefeuille {name} : cumule {f(pf['cumulative'])}, max drawdown mensuel "
                     f"{f(pf['max_drawdown_monthly'])}, annuels " + ",".join(f(a['r']) for a in pf["annual"]))
    if "criteria" in res:
        lines.append(f"criteres : (a) {'OUI' if res['criteria']['a'] else 'NON'} ; (b) {'OUI' if res['criteria']['b'] else 'NON'}")
    lines.append(f"H3 : {res['verdict']}")
    return "\n".join(lines)


H4_SIGNALS = "reports/h4/signals.json"
H4_RESULT = "reports/h4/result.json"
H4_PARTIAL = "reports/h4/partial"                     # points d'etape par CIK (ignore par git)
H4_BARS = (date(2016, 1, 1), date(2026, 5, 31))      # couvre T(2016) .. T(2021)+5 ans


def _git_src_state() -> tuple[str, bool]:
    """(arbre git de src/ a HEAD, src/ modifie ou non suivi). Seul appel git de H4 avec _git_head."""
    import subprocess

    tree = subprocess.run(["git", "rev-parse", "HEAD:src"], capture_output=True, text=True).stdout.strip()
    dirty = subprocess.run(["git", "status", "--porcelain", "--", "src"], capture_output=True, text=True).stdout
    return tree, bool(dirty.strip()) or not tree


def _running_src_is_cwd_src() -> bool:
    """Le code execute est celui de ./src (sinon src_tree ne nomme pas le code qui tourne)."""
    from pathlib import Path

    import value_machine

    try:
        Path(value_machine.__file__).resolve().relative_to(Path("src").resolve())
    except ValueError:
        return False
    return True


H4_PARTIAL_HINT = ("lignes 'error' (donnee) reprises des points d'etape ; "
                   "supprimer reports/h4/partial/ pour les recalculer")


def _git_head() -> str:
    import subprocess

    return subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()


def _h4_tool_error(exc: Exception) -> bool:
    """Classifieur H4 (REGISTER H4) : outil (True, abandon exit 2) vs donnee (False, ligne d'erreur).
    Une exception inattendue est une donnee visible ('unexpected:'), jamais un blocage silencieux."""
    if isinstance(exc, PriceProviderError):
        return True
    if isinstance(exc, (XbrlError, PriceError)):
        return False
    if isinstance(exc, EdgarError):
        if exc.code == ErrorCode.PARSE_FAILED:         # document archive illisible, deterministe : donnee
            return False
        return exc.code not in MISSING_CODES
    if isinstance(exc, FredError):
        return exc.code not in FRED_MISSING_CODES
    if isinstance(exc, (OSError, asyncio.TimeoutError)):
        return True
    if type(exc).__module__.split(".")[0] in ("httpx", "aiohttp"):
        return True
    return False


def _h4_error_text(exc: Exception) -> str:
    known = isinstance(exc, (XbrlError, PriceError, EdgarError, FredError))
    return f"{type(exc).__name__}: {exc}" if known else f"unexpected:{type(exc).__name__}: {exc}"


def cmd_h4(args: argparse.Namespace) -> int:
    if args.step == "signals":
        return _h4_signals()
    return _h4_run()


def _h4_signals() -> int:
    from pathlib import Path

    from value_machine import disk_cache, pipeline
    from value_machine.backtest import h3, h4
    from value_machine.providers.sec_edgar import service
    from value_machine.qual import eval_runner as ev
    from value_machine.quant import coverage as cv

    if Path(H4_SIGNALS).exists():
        ascii_out(f"ERROR: {H4_SIGNALS} existe deja (signaux figes)")
        return EXIT_TOOL
    try:
        draw = h4.load_draw(Path(h4.DRAW_PATH).read_bytes())
    except (h4.DrawError, OSError) as exc:
        ascii_out(f"ERROR tirage : {exc}"[:300])
        return EXIT_MISSING
    tree, dirty = _git_src_state()
    if dirty:
        ascii_out("ERROR: code non commite (le point d'etape doit nommer un code commite)")
        return EXIT_MISSING
    if not _running_src_is_cwd_src():
        ascii_out("ERROR: le code execute n'est pas celui de ./src (src_tree ne le nommerait pas)")
        return EXIT_MISSING
    head = _git_head()
    tool_errors: list[str] = []
    sem = asyncio.Semaphore(3)

    def checkpoint(part: Path, cik: int, ticker: str, rows: list[dict]) -> None:
        try:
            ok = disk_cache.write_atomic(part, ev._dump({"src_tree": tree, "cik": cik, "ticker": ticker,
                                                         "rows": rows}))
        except Exception as exc:
            ok = False
            tool_errors.append(f"{ticker}: point d'etape {type(exc).__name__}: {exc}"[:200])
        if not ok and not any(e.startswith(f"{ticker}: point d'etape") for e in tool_errors):
            tool_errors.append(f"{ticker}: point d'etape non ecrit ({part})")

    def error_rows(ticker: str, cik: int, msg: str) -> list[dict]:
        return [{"ticker": ticker, "cik": cik, "year": y, "error": msg[:300]} for y in h4.YEARS]

    async def one(d: dict) -> list[dict]:
        ticker, cik = d["ticker"], int(d["cik"])
        part = Path(H4_PARTIAL) / f"{cik}.json"
        async with sem:
            try:
                saved = json.loads(part.read_text(encoding="utf-8")) if part.is_file() else None
            except (OSError, ValueError):
                saved = None
            if (isinstance(saved, dict) and saved.get("src_tree") == tree and saved.get("cik") == cik
                    and isinstance(saved.get("rows"), list) and len(saved["rows"]) == len(h4.YEARS)):
                ascii_out(f"{cik:>10d} {ticker:6s} point d'etape relu")
                return saved["rows"]
            sec = cv.sec_symbol(ticker)
            try:
                ident = await service.resolve_ticker(sec)
                if int(ident["cik"]) != cik:
                    rows = error_rows(ticker, cik, f"cik_mismatch: {sec} -> {ident['cik']}, tire {cik}")
                    checkpoint(part, cik, ticker, rows)
                    ascii_out(f"{cik:>10d} {ticker:6s} cik_mismatch")
                    return rows
                cf = await pipeline.company_facts(ident["cik_padded"])
                first = h3.first_10k_date(cf)
            except Exception as exc:
                if _h4_tool_error(exc):
                    tool_errors.append(f"{ticker}: {type(exc).__name__}: {exc}"[:200])
                    return []
                rows = error_rows(ticker, cik, _h4_error_text(exc))
                checkpoint(part, cik, ticker, rows)
                ascii_out(f"{cik:>10d} {ticker:6s} erreur de donnee")
                return rows
            out: list[dict] = []
            failed = False
            for y in h4.YEARS:
                try:
                    vr = await pipeline.valuation_report(sec, years=10, as_of=h4.formation_date(y))
                    if int(vr.company.cik_padded) != cik:
                        out.append({"ticker": ticker, "cik": cik, "year": y,
                                    "error": f"cik_mismatch: rapport {vr.company.cik_padded}, tire {cik}"})
                        continue
                    out.append(dict(h4.signal_row(vr, first, cf), ticker=ticker, cik=cik, year=y))
                except Exception as exc:
                    if _h4_tool_error(exc):
                        tool_errors.append(f"{ticker} {y}: {type(exc).__name__}: {exc}"[:200])
                        failed = True
                        continue
                    out.append({"ticker": ticker, "cik": cik, "year": y,
                                "error": _h4_error_text(exc)[:300]})
            if not failed:
                checkpoint(part, cik, ticker, out)
            ok = sum(1 for r in out if "error" not in r and r.get("P") is not None)
            ascii_out(f"{cik:>10d} {ticker:6s} {ok:2d}/{len(h4.YEARS)} annees avec P")
            return out

    async def run():
        return [r for rows in await asyncio.gather(*(one(d) for d in draw)) for r in rows]
    rows = asyncio.run(run())
    if tool_errors:
        for e in tool_errors[:30]:
            ascii_out("ERREUR OUTIL " + e)
        ascii_out(f"{len(tool_errors)} erreur(s) d'outil : signals.json non ecrit, relancer (points d'etape conserves).")
        ascii_out(H4_PARTIAL_HINT)
        return EXIT_TOOL
    out = {"label": h4.LABEL, "draw_sha256_lf": h4.DRAW_SHA256_LF, "src_tree": tree, "code_commit": head,
           "universe": [[int(d["cik"]), d["ticker"]] for d in draw], "rows": rows}
    try:
        ev._write_new(Path(H4_SIGNALS), ev._dump(out))
    except Exception as exc:
        ascii_out(f"ERROR ecriture signals.json : {type(exc).__name__}: {exc}"[:300])
        return EXIT_TOOL
    ascii_out(f"{'annee':6s} {'lignes':>6s} {'P':>5s} {'EY':>5s} {'BM':>5s} {'V1':>5s} {'V2':>5s} "
              f"{'cap_ok':>6s} {'erreurs':>7s} {'unexp':>5s}")
    for y in h4.YEARS:
        ry = [r for r in rows if r["year"] == y]
        good = [r for r in ry if "error" not in r]
        cnt = lambda k: sum(1 for r in good if r.get(k) is not None)
        ascii_out(f"{y:<6d} {len(ry):6d} {cnt('P'):5d} {cnt('EY'):5d} {cnt('BM'):5d} {cnt('V1'):5d} {cnt('V2'):5d} "
                  f"{sum(1 for r in good if r.get('cap_floor_ok') is True):6d} {len(ry) - len(good):7d} "
                  f"{sum(1 for r in ry if str(r.get('error', '')).startswith('unexpected:')):5d}")
    ascii_out(f"signaux ecrits : {len(rows)} lignes, {len(draw)} titres x {len(h4.YEARS)} dates -> {H4_SIGNALS}")
    n_unexp = sum(1 for r in rows if str(r.get("error", "")).startswith("unexpected:"))
    if n_unexp:
        ascii_out(f"ATTENTION : {n_unexp} lignes 'unexpected' : verifier avant le run (bug possible)")
    ascii_out(H4_PARTIAL_HINT)
    return EXIT_OK


def _h4_run() -> int:
    from pathlib import Path

    from value_machine.backtest import h4
    from value_machine.providers.prices import alpaca
    from value_machine.qual import eval_runner as ev

    if Path(H4_RESULT).exists():
        ascii_out(f"ERROR: {H4_RESULT} existe deja : un seul passage (REGISTER H4)")
        return EXIT_TOOL
    if not Path(H4_SIGNALS).is_file():
        ascii_out(f"ERROR: {H4_SIGNALS} absent (vm h4 signals d'abord)")
        return EXIT_MISSING
    tree, dirty = _git_src_state()
    if dirty:
        ascii_out("ERROR: code non commite (code commite AVANT le premier rendement futur)")
        return EXIT_MISSING
    if not _running_src_is_cwd_src():
        ascii_out("ERROR: le code execute n'est pas celui de ./src (src_tree ne le nommerait pas)")
        return EXIT_MISSING
    head = _git_head()
    sig_bytes = Path(H4_SIGNALS).read_bytes()
    sig = json.loads(sig_bytes.decode("utf-8"))
    if sig.get("draw_sha256_lf") != h4.DRAW_SHA256_LF:
        ascii_out("ERROR: signals.json ne porte pas le hash du tirage fige (draw_sha256_lf)")
        return EXIT_MISSING
    tickers = [t for _, t in sig["universe"]]
    if len(set(tickers)) != len(tickers):
        ascii_out("ERROR: tickers de l'univers non uniques (cle de cohorte ambigue)")
        return EXIT_MISSING
    by_year: dict[int, dict[str, dict | None]] = {y: {} for y in h4.YEARS}
    for _, t in sig["universe"]:
        for y in h4.YEARS:
            by_year[y][t] = None
    for r in sig["rows"]:
        by_year[r["year"]][r["ticker"]] = r
    symbols = sorted({r["symbol"] for r in sig["rows"] if "error" not in r and r.get("price_day")})
    bars: dict[str, list] = {}
    missing: dict[str, str] = {}

    async def fetch():
        for s in symbols:
            try:
                bars[s] = await alpaca.fetch_bars(s, *H4_BARS)
            except PriceProviderError:
                raise                                  # outil : abandon, rien d'ecrit
            except PriceError as exc:
                missing[s] = str(exc)[:200]
    try:
        asyncio.run(fetch())
    except Exception as exc:
        ascii_out(f"ERROR prix (outil) : {type(exc).__name__}: {exc}"[:300])
        return EXIT_TOOL
    try:
        res = h4.analyze(by_year, bars)
        res.update(code_commit=head, run_src_tree=tree, signals_src_tree=sig.get("src_tree"),
                   same_src_tree=sig.get("src_tree") == tree,
                   signals_sha256=ev.sha256_bytes(sig_bytes),
                   bars_window=[d.isoformat() for d in H4_BARS], bars_missing=missing)
        text = render_h4(res)                          # avant l'ecriture : un echec de rendu ne laisse pas de result.json
        ev._write_new(Path(H4_RESULT), ev._dump(res))
    except Exception as exc:
        ascii_out(f"ERROR analyse/ecriture : {type(exc).__name__}: {exc}"[:300])
        return EXIT_TOOL
    ascii_out(text)
    return res["exit"]


def render_h4(res: dict) -> str:
    f = lambda x, n=3: "-" if x is None else f"{x:.{n}f}"
    keys = ("P", "V1", "V2", "EY", "BM")
    lines = [res["label"]]
    if "same_src_tree" in res:
        lines.append(f"meme src_tree signaux/run : {'oui' if res['same_src_tree'] else 'NON'}")
    lines += ["", "Cohortes 1 an (IC de rang de Spearman) :",
             f"{'annee':6s} {'univ':>5s} {'n':>5s} {'val':>4s} {'tronq':>5s} "
             + " ".join(f"{k:>7s}" for k in keys) + "  r_incl  r_excl"]
    for c in res["cohorts"][1]:
        lines.append(f"{c['year']:<6d} {c['universe']:5d} {c['n']:5d} {'oui' if c['valid'] else 'non':>4s} "
                     f"{c['truncated']:5d} " + " ".join(f"{f(c['ic'][k]):>7s}" for k in keys)
                     + f"  {f(c['mean_r_included'])}  {f(c['mean_r_excluded'])}")
    lines.append(f"cohortes 1 an valides : {res['valid_1y']} / 10")
    for k, t in res["tests"].items():
        lines.append(f"{k} : IC moyen {f(t['mean'])} (n={t['n']}), p {f(t['p'], 4)}, p Holm {f(t['p_holm'], 4)}")
    for k, t in res["paired"].items():
        lines.append(f"{k} : difference moyenne {f(t['mean'])} (n={t['n']}), p {f(t['p'], 4)}")
    for k, t in res["size"].items():
        lines.append(f"P moitie {k} des capitalisations : IC moyen {f(t['mean'])}")
    for h in (3, 5):
        lines.append(f"IC {h} ans (sans critere) : " + " ; ".join(
            f"{k} " + ",".join(f(v) for v in vs) for k, vs in res[f"ic_{h}y"].items()))
    for name, pf in res.get("portfolios", {}).items():
        lines.append(f"portefeuille {name} : cumule {f(pf['cumulative'])}, max drawdown mensuel "
                     f"{f(pf['max_drawdown_monthly'])}, annuels " + ",".join(f(a['r']) for a in pf["annual"]))
    lines += ["", "Portefeuilles Graham par cohorte 1 an (rapportes sans critere) :",
              "criteres non verifies : 20 ans de dividendes, croissance du BPA sur 10 ans, "
              "taille de Graham (remplacee par 50 M$)",
              f"{'annee':6s} {'val':>4s} {'cand':>5s} {'def_n':>6s} {'def_ne':>6s} {'def_r':>7s} "
              f"{'nn_n':>5s} {'nn_ne':>6s} {'nn_r':>7s} {'r_inter':>8s}"]
    for g in res["graham"]:
        d, n = g["defensive"], g["net_net"]
        lines.append(f"{g['year']:<6d} {'oui' if g['valid'] else 'non':>4s} {g['n_candidates']:5d} "
                     f"{d['n']:6d} {d['n_unevaluable']:6d} {f(d['mean_r']):>7s} "
                     f"{n['n']:5d} {n['n_unevaluable']:6d} {f(n['mean_r']):>7s} {f(g['mean_r_intersection']):>8s}")
    if "criteria" in res:
        lines.append(f"criteres : (a) {'OUI' if res['criteria']['a'] else 'NON'} ; "
                     f"(b) {'OUI' if res['criteria']['b'] else 'NON'}")
    lines.append(f"H4 : {res['verdict']}")
    return "\n".join(lines)


async def _one_analyze(ticker: str, args: argparse.Namespace) -> tuple[int, str]:
    from pathlib import Path

    from value_machine import disk_cache, pipeline
    from value_machine.qual import facts_sheet as fs
    from value_machine.score import scorecard as sc

    try:
        vr = await pipeline.valuation_report(ticker, years=args.years, as_of=args.as_of)
    except PriceProviderError as exc:
        return EXIT_TOOL, f"ERROR prix : {exc}"
    except PriceError as exc:
        return EXIT_MISSING, f"ERROR prix : {exc}"
    except FredError as exc:
        return (EXIT_MISSING if exc.code in FRED_MISSING_CODES else EXIT_TOOL), f"ERROR FRED [{exc.code.value}]: {exc}"
    except EdgarError as exc:
        return (EXIT_MISSING if exc.code in MISSING_CODES else EXIT_TOOL), f"ERROR SEC [{exc.code.value}]: {exc}"
    except XbrlError as exc:
        return EXIT_MISSING, f"ERROR XBRL: {exc}"
    facts, reason = None, None
    t_iso = vr.t.isoformat()
    if not (fs.case_dir(Path(FACTS_DIR), t_iso, vr.company.ticker) / "manifest.json").is_file():
        reason = f"batchs absents (vm facts prepare {vr.company.ticker} --as-of {t_iso})"
    elif not args.transcripts:
        reason = "--transcripts non fourni"
    else:
        try:
            facts, _ = fs.sheet(vr.company.ticker, t_iso, Path(FACTS_DIR), Path(args.transcripts), Path.cwd())
        except (fs.FactsMissing, fs.FactsError) as exc:
            reason = str(exc)
    card = sc.build(vr, facts, reason)
    md = sc.render_md(card)
    if args.out:
        base = Path(args.out) / f"{card['ticker']}_{t_iso}"
        ok = disk_cache.write_atomic(base.with_suffix(".json"),
                                     json.dumps(card, ensure_ascii=True, indent=1, default=str).encode("utf-8"))
        ok = ok and disk_cache.write_atomic(base.with_suffix(".md"), md.encode("utf-8"))
        if not ok:
            return EXIT_TOOL, f"ERROR: ecriture impossible dans {args.out}"
    return sc.exit_code(card), md


def cmd_analyze(args: argparse.Namespace) -> int:
    """Scorecard a 4 cadrans (REGISTER "Scorecard vm analyze") : affichage, aucun score."""
    async def run():
        return [(t, *(await _one_analyze(t, args))) for t in args.tickers]
    return _print_results(asyncio.run(run()))


def _f(x) -> str:
    return "-" if x is None else f"{x:.3f}"


def render_h2(res: dict) -> str:
    rep = res["reproducibility"]
    lines = [f"H2 - {res['n_cases']} cas, 2 runs (REGISTER H2.6)", ""]
    lines.append(f"{'cas':4s} {'cle':6s} {'label':7s} {'S1':>3s} {'classe1':8s} {'S2':>3s} classe2")
    for cid, c in sorted(res["cases"].items()):
        lines.append(f"{cid:4s} {c['key']:6s} {c['label']:7s} {c['run1']['s']:>3d} {c['run1']['class']:8s} "
                     f"{c['run2']['s']:>3d} {c['run2']['class']}")
    lines.append("")
    for r, x in sorted(res["runs"].items()):
        lines.append(f"run {r} : accord labels {_f(x['class_agreement_with_labels'])} ; Spearman(S, label) "
                     f"{_f(x['spearman_s_vs_label'])} ; a une classe pres {_f(x['within_one_class'])} ; "
                     f"citations invalides {x['invalid_quotes']} ; polarite {x['polarity_removed']} ; "
                     f"doublons {x['duplicates_removed']} ; cas en echec {x['failed_cases'] or 'aucun'}")
        lines.append(f"        injection {x['injection']}")
        lines.append(f"        contresens {x['contresens']}")
        lines.append(f"        confusion (label -> classe) {x['confusion']}")
    lines.append(f"reproductibilite : accord de classe {_f(rep['class_agreement'])} ; "
                 f"Spearman(S1, S2) {_f(rep['spearman_s1_s2'])}")
    lines.append("criteres : " + " ; ".join(f"{k}={'OUI' if v else 'NON'}" for k, v in res["criteria"].items()))
    lines.append("H2 " + ("ATTEINT" if res["h2_met"] else "NON ATTEINT"))
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="vm", description="Value Machine (labo de recherche, zero trading)")
    sub = ap.add_subparsers(dest="command", required=True)
    fl = sub.add_parser("flags", help="historique 10 ans + drapeaux rouges d'un emetteur SEC")
    fl.add_argument("tickers", nargs="+", metavar="TICKER")
    fl.add_argument("--years", type=int, default=10)
    fl.add_argument("--as-of", type=date.fromisoformat, default=None,
                    help="Point-in-Time : ignore tout depot posterieur (AAAA-MM-JJ)")
    fl.set_defaults(func=cmd_flags)
    va = sub.add_parser("value", help="EPV, OE yield et Reverse DCF a une date (prix Alpaca, DGS10 FRED)")
    va.add_argument("tickers", nargs="+", metavar="TICKER")
    va.add_argument("--years", type=int, default=10)
    va.add_argument("--as-of", type=date.fromisoformat, default=None,
                    help="Point-in-Time : comptes, cours et DGS10 connus a cette date (AAAA-MM-JJ)")
    va.set_defaults(func=cmd_value)
    se = sub.add_parser("sections", help="Item 1 / 1A / 7 du dernier 10-K et DEF 14A suivant (REGISTER H2.1)")
    se.add_argument("tickers", nargs="+", metavar="TICKER")
    se.add_argument("--as-of", type=date.fromisoformat, default=None,
                    help="Point-in-Time : dernier 10-K depose a cette date (AAAA-MM-JJ)")
    se.add_argument("--no-proxy", action="store_true", help="ne pas lire le DEF 14A")
    se.set_defaults(func=cmd_sections, years=1)
    ev = sub.add_parser("eval", help="evaluation H2 du seat moat : prepare | todo | collect | score")
    ev.add_argument("action", choices=("prepare", "todo", "collect", "score"))
    ev.add_argument("--run", type=int, choices=(1, 2), default=1)
    ev.add_argument("--transcripts", default=None, help="dossier des transcripts des seats (collect)")
    ev.add_argument("--batches", default=EVAL_BATCHES)
    ev.add_argument("--archive", default=EVAL_ARCHIVE)
    ev.add_argument("--as-of", type=date.fromisoformat, default=None,
                    help="prepare : T (defaut : T gele du REGISTER H2.7)")
    ev.set_defaults(func=cmd_eval, years=1)
    hp = sub.add_parser("h2p", help="hypothese H2' : todo | collect | choose | prepare-test | score")
    hp.add_argument("action", choices=("todo", "collect", "choose", "prepare-test", "score"))
    hp.add_argument("--set", choices=("dev", "test"), default="dev", help="developpement (D) ou test (T)")
    hp.add_argument("--run", type=int, choices=(1, 2), default=1)
    hp.add_argument("--transcripts", default=None, help="dossier des transcripts des seats (collect)")
    hp.add_argument("--archive", default=H2P_ARCHIVE)
    hp.add_argument("--as-of", type=date.fromisoformat, default=None,
                    help="prepare-test : T (defaut : T gele du REGISTER)")
    hp.set_defaults(func=cmd_h2p, years=1)
    es = sub.add_parser("evidence", help="preuves moat citees et verifiees, sans classe ni score")
    es.add_argument("action", choices=("prepare", "sheet"))
    es.add_argument("tickers", nargs="+", metavar="TICKER")
    es.add_argument("--as-of", type=date.fromisoformat, default=None,
                    help="Point-in-Time : dernier 10-K depose a cette date (AAAA-MM-JJ, defaut : aujourd'hui)")
    es.add_argument("--transcripts", default=None, help="dossier des transcripts des seats (sheet)")
    es.set_defaults(func=cmd_evidence, years=1)
    fa = sub.add_parser("facts", help="faits mgmt/risques cites et verifies, sans note ; h28m = verification GOOGL")
    fa.add_argument("action", choices=("prepare", "sheet", "h28m"))
    fa.add_argument("tickers", nargs="*", metavar="TICKER")
    fa.add_argument("--as-of", type=date.fromisoformat, default=None,
                    help="Point-in-Time : dernier 10-K et DEF 14A suivant connus a cette date")
    fa.add_argument("--transcripts", default=None, help="dossier des transcripts des seats (sheet, h28m)")
    fa.set_defaults(func=cmd_facts, years=1)
    ho = sub.add_parser("holdout", help="pre-Phase 5 A2 : couverture des 20 titres tires (un passage)")
    ho.set_defaults(func=cmd_holdout, years=1)
    a5 = sub.add_parser("amend5", help="amendement 5 : couverture des balises avec / sans (un passage, REGISTER A5.6)")
    a5.set_defaults(func=cmd_amend5, years=1)
    an = sub.add_parser("analyze", help="scorecard a 4 cadrans (quantitatif + drapeaux + fiche mgmt verifiee), sans score")
    an.add_argument("tickers", nargs="+", metavar="TICKER")
    an.add_argument("--years", type=int, default=10)
    an.add_argument("--as-of", type=date.fromisoformat, default=None,
                    help="Point-in-Time : comptes, cours, DGS10 et textes connus a cette date")
    an.add_argument("--transcripts", default=None, help="dossier des transcripts des seats mgmt (fiche)")
    an.add_argument("--out", default=None, help="dossier ou ecrire <TICKER>_<T>.json et .md")
    an.set_defaults(func=cmd_analyze)
    h3p = sub.add_parser("h3", help="backtest H3 (Phase A, REGISTER) : signals puis run (un passage)")
    h3p.add_argument("step", choices=("signals", "run"))
    h3p.set_defaults(func=cmd_h3, years=1)
    h4p = sub.add_parser("h4", help="backtest H4 (Phase A, REGISTER) : signals (reprenable) puis run (un passage)")
    h4p.add_argument("step", choices=("signals", "run"))
    h4p.set_defaults(func=cmd_h4, years=1)   # main() lit args.years pour toute commande
    return ap


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    # .env du projet (cherche depuis le dossier courant) ; l'environnement deja defini gagne.
    load_dotenv(find_dotenv(usecwd=True), override=False)
    if not check_sec_user_agent():
        print(f"ERROR: {USER_AGENT_ENV} vide ou placeholder (contact reel requis).")
        return EXIT_MISSING
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:       # argparse : usage invalide = config invalide
        return EXIT_MISSING if exc.code else EXIT_OK
    if args.years < 1:
        print("ERROR: --years doit etre >= 1")
        return EXIT_MISSING
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
