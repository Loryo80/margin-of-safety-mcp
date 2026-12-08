"""Hold-out de couverture pre-Phase 5 (REGISTER "Pre-Phase 5", A2).

Tirage de 20 titres du S&P 500 (graine gelee) parmi ceux jamais vus dans le projet, puis
mesure en un passage de ce que le code sait calculer a T. Aucun seuil : la mesure alimente
la regle des donnees manquantes de H3.
"""
from __future__ import annotations

import random
import re
from pathlib import Path

SEED = 20261210
N_DRAW = 20
_SYMBOL = re.compile(r"^\|\|?\s*\{\{(?:NyseSymbol|NasdaqSymbol|BZX link|nyse|nasdaq|NYSE|NASDAQ)\|([A-Za-z.\-]+)\}\}",
                     re.MULTILINE)
_WORD = re.compile(r"[A-Z][A-Z.\-]*[A-Z]|[A-Z]")


def parse_symbols(wikitext: str) -> list[str]:
    """Symboles du premier tableau (id="constituents"), dans l'ordre, sans doublon."""
    start = wikitext.index('id="constituents"')
    end = wikitext.index("\n|}", start)
    out: list[str] = []
    for m in _SYMBOL.finditer(wikitext[start:end]):
        sym = m.group(1).upper()
        if sym not in out:
            out.append(sym)
    return out


def seen_symbols(doc_texts: list[str], label_keys: list[str]) -> set[str]:
    """Mots entiers en majuscules des documents + cles des tables de labels."""
    seen = set(label_keys)
    for text in doc_texts:
        seen.update(_WORD.findall(text))
    return seen


def draw(symbols: list[str], seen: set[str], seed: int = SEED, n: int = N_DRAW) -> list[str]:
    eligible = sorted(s for s in symbols if s not in seen and s.replace(".", "-") not in seen)
    return random.Random(seed).sample(eligible, n)


def sec_symbol(sym: str) -> str:
    return sym.replace(".", "-")


def coverage_row(vr) -> dict:
    """Mesures A2 pour un ``pipeline.ValuationReport``."""
    co = vr.company
    roic = co.buffett.roic_total
    flags = co.flags
    ig = vr.implied_growth
    ig_determined = ig.value is not None or ig.reason in ("below_bracket", "above_bracket")
    row = {
        "ticker": co.ticker, "rows": len(co.rows),
        "last_fy": co.rows[-1].fiscal_year_end.isoformat() if co.rows else None,
        "roic_known": roic.n, "roic_missing": roic.n_missing,
        "oe0": vr.oe0.value, "oe0_reason": vr.oe0.reason,
        "market_cap": vr.market_cap, "market_cap_reason": vr.market_cap_reason,
        "epv_equity": vr.epv.equity, "epv_reason": vr.epv.reason,
        "implied_growth": ig.value, "implied_growth_reason": ig.reason,
        "implied_growth_determined": ig_determined,
        "flags_unknown": list(flags.unknown), "flags_total": len(flags.flags),
        "flags_raised": list(flags.raised),
    }
    row["complete"] = (roic.n == 10 and roic.n_missing == 0 and vr.oe0.value is not None
                       and vr.market_cap is not None and vr.epv.equity is not None
                       and ig_determined and not flags.unknown)
    return row


def doc_texts(root: Path) -> list[str]:
    return [(Path(root) / "docs" / n).read_text(encoding="utf-8") for n in ("REGISTER.md", "METHODOLOGY.md")]


def summarize(rows: list[dict]) -> dict:
    """Couverture par mesure sur les titres traites (hors erreurs et hors perimetre)."""
    ok = [r for r in rows if "error" not in r]
    def share(key):
        return sum(1 for r in ok if key(r))
    return {
        "n_drawn": len(rows), "n_processed": len(ok),
        "n_errors": sum(1 for r in rows if "error" in r),
        "complete": share(lambda r: r["complete"]),
        "roic_10_of_10": share(lambda r: r["roic_known"] == 10),
        "oe0_known": share(lambda r: r["oe0"] is not None),
        "market_cap_known": share(lambda r: r["market_cap"] is not None),
        "epv_equity_known": share(lambda r: r["epv_equity"] is not None),
        "implied_growth_determined": share(lambda r: r["implied_growth_determined"]),
        "no_unknown_flag": share(lambda r: not r["flags_unknown"]),
    }
