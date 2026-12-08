"""Tirage de l'univers H4 (REGISTER H4.1), UN passage.

Telecharge la liste SEC company_tickers_exchange.json, exclut le S&P 500 de H3 (CIK par
symbole OU nom normalise), permute les CIK restants (graine 20261209) et garde les 1 000
premiers eligibles (submissions SEC). Archive tout dans reports/preh4/. Refuse de tourner si
reports/preh4/draw.json existe. Codes de sortie : 0 ok, 2 erreur d'outil, 3 donnee manquante.

    uv run --no-sync python scripts/h4_draw.py
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import random
import re
import sys
from pathlib import Path

from dotenv import find_dotenv, load_dotenv

load_dotenv(find_dotenv(usecwd=True))

from value_machine.backtest import h3  # noqa: E402
from value_machine.providers.sec_edgar import parsers, provider  # noqa: E402
from value_machine.providers.sec_edgar.errors import EdgarError  # noqa: E402

SEED = 20261209
TARGET = 1000
EXCHANGES = {"NYSE", "Nasdaq"}
ANNUAL = {"10-K", "20-F", "40-F"}
FUND_FORMS = {"N-2", "N-2/A", "N-54A", "N-54C", "N-6F", "N-CSR", "N-CSRS", "N-PX", "N-CEN",
              "486BPOS", "497"}
SUFFIXES = {"INC", "CORP", "CORPORATION", "CO", "COMPANY", "LTD", "PLC", "HOLDINGS", "GROUP", "THE"}
OUT = Path("reports/preh4")
SP500 = Path("reports/preh3/sp500_wikipedia.txt")
_NAME = re.compile(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]")


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def norm(name: str) -> str:
    words = re.sub(r"[^A-Z0-9 ]", " ", name.upper().replace("&", " ")).split()
    return " ".join(w for w in words if w not in SUFFIXES)


def sp500_names(wikitext: str) -> dict[str, list[str]]:
    """symbole -> noms de societe (cible et texte du lien qui suit le symbole, tableau constituents)."""
    start = wikitext.index('id="constituents"')
    lines = wikitext[start:wikitext.index("\n|}", start)].splitlines()
    out: dict[str, str] = {}
    for i, line in enumerate(lines):
        m = h3._SYM.match(line)
        if not m:
            continue
        for nxt in lines[i + 1:]:
            n = _NAME.search(nxt)
            if n:
                out[m.group(1).upper()] = [x for x in (n.group(1), n.group(2)) if x]
                break
    return out


def common_ticker(tickers: list[str]) -> str | None:
    """H4.1.5 : premier ticker restant apres retrait des preferentielles, bons, unites, droits."""
    for t in tickers:
        if re.search(r"-P", t) or any(c in t for c in "./+"):
            continue
        if (len(t) == 5 and t[-1] in "WUR") or t.endswith("WS"):
            continue
        return t
    return None


def eligibility(sub: dict) -> str | None:
    forms = [f["form"] for f in sub["filings"]]
    if any(f in FUND_FORMS for f in forms):
        return "fund_or_bdc"
    if "10-K" not in forms:
        return "no_10k"
    annual = sorted((f for f in sub["filings"] if f["form"] in ANNUAL), key=lambda f: f["filing_date"] or "")
    if annual[-1]["form"] != "10-K":
        return "foreign_annual_report"
    sic = sub["sic"]
    if sic is None:
        return "no_sic"
    if 6000 <= int(sic) <= 6799:
        return "sic_financial"
    return None


async def main() -> int:
    if (OUT / "draw.json").exists():
        print("ERROR: reports/preh4/draw.json existe deja (tirage unique)")
        return 2
    OUT.mkdir(parents=True, exist_ok=True)
    prov = provider.get_provider()
    raw = await prov.fetch("files/company_tickers_exchange.json", host="www", fresh_ttl=0)
    (OUT / "company_tickers_exchange.json").write_text(raw, encoding="utf-8", newline="")
    payload = json.loads(raw)
    idx = {k: i for i, k in enumerate(payload["fields"])}
    rows = [dict(cik=int(r[idx["cik"]]), name=r[idx["name"]], ticker=r[idx["ticker"]],
                 exchange=r[idx["exchange"]]) for r in payload["data"]]

    wikitext = SP500.read_text(encoding="utf-8")
    symbols = [s for s, _ in h3.parse_universe(wikitext)]
    names = sp500_names(wikitext)
    by_ticker = {r["ticker"]: r["cik"] for r in rows}
    excl_sym = {by_ticker[s.replace(".", "-")] for s in symbols if s.replace(".", "-") in by_ticker}
    sp_norm = {norm(n) for ns in names.values() for n in ns if norm(n)}
    excl_name = {r["cik"] for r in rows if any(norm(r["name"]).startswith(n) for n in sp_norm)}
    excluded = excl_sym | excl_name
    (OUT / "excluded_sp500.json").write_text(json.dumps({
        "sp500_symbols": len(symbols), "sp500_names": len(names),
        "by_symbol": sorted(excl_sym), "by_name": sorted(excl_name), "union": sorted(excluded),
    }, indent=1), encoding="utf-8")

    listed: dict[int, list[dict]] = {}
    for r in rows:
        if r["exchange"] in EXCHANGES:
            listed.setdefault(r["cik"], []).append(r)
    order = sorted(c for c in listed if c not in excluded)
    random.Random(SEED).shuffle(order)

    drawn, rejected, sub_hashes = [], [], {}
    for cik in order:
        if len(drawn) >= TARGET:
            break
        ticker = common_ticker([r["ticker"] for r in listed[cik]])
        if ticker is None:
            rejected.append({"cik": cik, "reason": "no_common_ticker"})
            continue
        try:
            text = await prov.fetch(f"submissions/CIK{cik:010d}.json", host="data",
                                    fresh_ttl=provider.TTL_SUBMISSIONS)
            sub = parsers.parse_submissions(text)
        except EdgarError as exc:
            print(f"ERROR: submissions CIK {cik} : {exc}")
            return 2
        sub_hashes[cik] = sha256(text)
        reason = eligibility(sub)
        if reason:
            rejected.append({"cik": cik, "reason": reason, "sic": sub["sic"]})
            continue
        drawn.append({"cik": cik, "ticker": ticker, "name": sub["name"], "sic": sub["sic"],
                      "exchange": next(r["exchange"] for r in listed[cik] if r["ticker"] == ticker)})
        if len(drawn) % 100 == 0:
            print(f"eligibles {len(drawn)} / parcourus {len(drawn) + len(rejected)}")

    if len(drawn) < TARGET:
        print(f"ERROR: seulement {len(drawn)} eligibles")
        return 3
    reasons: dict[str, int] = {}
    for r in rejected:
        reasons[r["reason"]] = reasons.get(r["reason"], 0) + 1
    (OUT / "draw.json").write_text(json.dumps({
        "seed": SEED, "python": sys.version.split()[0],
        "list_sha256": sha256(raw), "listed_companies": len(listed), "excluded_sp500": len(excluded),
        "candidates": len(order), "walked": len(drawn) + len(rejected),
        "rejected_by_reason": reasons, "drawn": drawn, "rejected": rejected,
        "submissions_sha256": {str(k): v for k, v in sub_hashes.items()},
    }, indent=1), encoding="utf-8")
    print(f"tirage : {len(drawn)} eligibles sur {len(drawn) + len(rejected)} parcourus ; "
          f"exclus S&P {len(excluded)} ; rejets {reasons}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
