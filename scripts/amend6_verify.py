"""A6.3 : P/E Graham avant (A5.5, facteur des actions) / apres (A6.1, facteur du BPA), P2 + A2, as_of 2026-12-04."""
import asyncio
import json
import subprocess
import sys
from datetime import date

from dotenv import find_dotenv, load_dotenv

load_dotenv(find_dotenv(usecwd=True))
from value_machine import pipeline
from value_machine.quant import graham_metrics as gm

AS_OF = date(2026, 12, 4)
P2 = ["GOOGL", "COST", "CAT", "KO", "PTON"]
draw = json.load(open("reports/preh3/holdout_draw.json", encoding="utf-8"))["drawn"]
TICKERS = P2 + list(draw)

def pe(rows, price, attr):
    if price is None or price <= 0: return None, "missing_price"
    tail = sorted(rows, key=lambda r: r.fiscal_year_end)[-3:]
    if len(tail) < 3 or any(r["eps_diluted"] is None or getattr(r, attr) is None or getattr(r, attr) <= 0 for r in tail):
        return None, "missing_input"
    last = getattr(tail[-1], attr)
    adj = [r["eps_diluted"] / (getattr(r, attr) / last) for r in tail]
    m = sum(adj) / 3
    return (price / m, None) if m > 0 else (None, "non_positive_earnings")

async def main():
    out, bugs = [], []
    for t in TICKERS:
        vr = await pipeline.valuation_report(t, as_of=AS_OF)
        rows = vr.company.rows
        price = vr.raw_close * vr.split_factor if vr.raw_close is not None and vr.split_factor is not None else None
        before = pe(rows, price, "split_factor")
        after = gm.pe_graham(rows, price)
        tail = sorted(rows, key=lambda r: r.fiscal_year_end)[-3:]
        facs = [(r.split_factor, r.eps_split_factor) for r in tail]
        split = any(f not in (None, 1.0) for pair in facs for f in pair)
        last = tail[-1]
        eps_acc = last.sources["eps_diluted"].accession if "eps_diluted" in last.sources else None
        sh_acc = last.shares.accession if last.shares is not None else None
        changed = before[0] != after.value and not (before[0] is not None and after.value is not None and abs(before[0]-after.value) < 1e-9)
        rec = dict(ticker=t, before=before[0], before_reason=before[1], after=after.value, after_reason=after.reason,
                   factors=facs, split_in_window=split, last_eps_acc=eps_acc, last_shares_acc=sh_acc,
                   basis_differs=(eps_acc != sh_acc), changed=changed)
        out.append(rec)
        if changed and not split: bugs.append(t)
    for r in out:
        b = f"{r['before']:.2f}" if r["before"] is not None else r["before_reason"]
        a = f"{r['after']:.2f}" if r["after"] is not None else r["after_reason"]
        print(f"{r['ticker']:6} avant {b:>22}  apres {a:>22}  split={int(r['split_in_window'])} base_diff={int(r['basis_differs'])}")
    kb = sum(r["before"] is not None for r in out); ka = sum(r["after"] is not None for r in out)
    print(f"P/E connus : avant {kb} / apres {ka} sur {len(out)} ; changes {sum(r['changed'] for r in out)} ; bugs (change sans split) {bugs}")
    commit = subprocess.run(["git","rev-parse","HEAD"],capture_output=True,text=True).stdout.strip()
    json.dump(dict(as_of=str(AS_OF), code_commit=commit, rows=out, bugs=bugs), open(sys.argv[1],"w",encoding="utf-8"), indent=1, default=str)
    return 1 if bugs else 0

sys.exit(asyncio.run(main()))
