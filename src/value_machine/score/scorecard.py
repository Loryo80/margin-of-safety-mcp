"""Scorecard a 4 cadrans (REGISTER "Scorecard vm analyze") : affichage, AUCUN score.

Chaque cadran est une liste de mesures (Python) et, pour les cadrans 1 et 3, de faits
management verifies (fiche ``facts_sheet``, autorisee par H2.8-M). Aucun total, aucune note,
aucun classement ; le moat LLM n'y figure pas (Decision post-H2').
"""
from __future__ import annotations

from value_machine.qual import facts_sheet as fs
from value_machine.quant import graham_metrics as gm

FLAGS_BY_QUADRANT: dict[int, tuple[str, ...]] = {
    1: ("auditor_change", "non_reliance", "rd_intensive"),
    2: ("ebit_discontinuity", "capex_surge"),
    3: ("debt_payback", "low_current_ratio", "debt_exceeds_ncav", "operating_lease_commitments",
        "net_dilution"),
}
TITLES = {1: "Competence et risques existentiels", 2: "Qualite",
          3: "Sante financiere et allocation du capital", 4: "Valorisation"}
MOAT_NOTE = "moat LLM absent (H2/H2' non valides ; fiche vm evidence hors scorecard)"


def _flag(report, name: str) -> dict:
    f = report[name]
    return {"name": f.name, "status": f.status, "value": f.value, "threshold": f.threshold,
            "detail": f.detail}


def _ratios(g: gm.GrahamAtPrice, *names: str) -> dict:
    """Valeur + raison de chaque mesure Graham (REGISTER amendement G), sans verdict."""
    out: dict = {}
    for n in names:
        r = getattr(g, n)
        out[n], out[f"{n}_reason"] = r.value, r.reason
    return out


def graham_blocks(vr) -> tuple[dict, dict]:
    """Blocs Graham des cadrans 3 (sante) et 4 (au prix) pour un ValuationReport."""
    price = None if vr.raw_close is None or vr.split_factor is None else vr.raw_close * vr.split_factor
    g = gm.at_price(vr.company.rows, vr.market_cap, price)
    return (_ratios(g, "net_cash", "current_ratio", "ncav"),
            {**_ratios(g, "net_cash_to_cap", "ncav_to_cap", "pe", "pb", "pe_x_pb"),
             "ncav_to_cap_reference": gm.NCAV_TO_CAP_REFERENCE, "pe_x_pb_reference": gm.PE_X_PB_REFERENCE,
             "rd_intensive": vr.company.flags["rd_intensive"].status})


def build(vr, facts: fs.FactsSheet | None, facts_reason: str | None) -> dict:
    """Carte JSON-able. ``facts`` n'est utilise que si toutes ses parties sont au contrat."""
    co, last = vr.company, vr.company.rows[-1]
    flags = co.flags
    usable = facts is not None and bool(facts.parts) and all(p.status == fs.OK for p in facts.parts)
    if facts is not None and not usable:
        bad = [p.case_id for p in facts.parts if p.status != fs.OK]
        facts_reason = "parties hors contrat ou non lancees : " + (", ".join(bad) or "aucune partie")

    def mgmt(q: int):
        if not usable:
            return None
        cats = fs.QUADRANTS[q]
        return [{"category": f.category, "section": f.section, "quote": f.quote}
                for f in sorted((f for f in facts.facts if f.category in cats),
                                key=lambda f: cats.index(f.category))]

    roic_t, roic_x = co.buffett.roic_total, co.buffett.roic_ex_cash
    g3, g4 = graham_blocks(vr)
    card = {
        "ticker": co.ticker, "name": co.name, "as_of": vr.t.isoformat(),
        "fiscal_year": last.fiscal_year_end.isoformat(), "filed": last.original_filing_date.isoformat(),
        "mgmt_sheet": {"shown": usable, "reason": None if usable else (facts_reason or "absente"),
                       "accession_10k": facts.accession_10k if usable else None,
                       "accession_proxy": facts.accession_proxy if usable else None},
        "quadrants": {
            1: {"flags": [_flag(flags, n) for n in FLAGS_BY_QUADRANT[1]], "mgmt_facts": mgmt(1)},
            2: {"roic_total_median": roic_t.median, "roic_ex_cash_median": roic_x.median,
                "roic_n": roic_t.n, "roic_missing": roic_t.n_missing,
                "flags": [_flag(flags, n) for n in FLAGS_BY_QUADRANT[2]], "moat": MOAT_NOTE},
            3: {"debt_method": last.debt_method,
                "dilution_cagr": co.buffett.dilution.cagr,
                "flags": [_flag(flags, n) for n in FLAGS_BY_QUADRANT[3]], "mgmt_facts": mgmt(3),
                "graham": g3},
            4: {"market_cap": vr.market_cap, "market_cap_reason": vr.market_cap_reason, "rf": vr.rf,
                "epv_operations": vr.epv.operations, "epv_equity": vr.epv.equity, "epv_reason": vr.epv.reason,
                "oe0": vr.oe0.value, "oe0_reason": vr.oe0.reason,
                "oe_yield": vr.oe_yield.value, "oe_yield_spread_vs_rf": vr.oe_yield.spread_vs_rf,
                "implied_growth": vr.implied_growth.value, "implied_growth_reason": vr.implied_growth.reason,
                "graham": g4},
        },
        "flags_raised": list(flags.raised), "flags_unknown": list(flags.unknown),
    }
    return card


def exit_code(card: dict) -> int:
    """3 si une mesure de valorisation manque ; 1 si un drapeau est leve ; 0 sinon."""
    q4 = card["quadrants"][4]
    if None in (q4["market_cap"], q4["rf"], q4["epv_equity"], q4["oe_yield"]) or (
            q4["implied_growth"] is None and q4["implied_growth_reason"] not in ("below_bracket", "above_bracket")):
        return 3
    return 1 if card["flags_raised"] else 0


def _num(x, pct=False) -> str:
    if x is None:
        return "-"
    if pct:
        return f"{x * 100:.2f} %"
    if abs(x) >= 1e6:
        return f"{x / 1e6:,.0f} M$"
    return f"{x:,.2f}"


def _flags_md(items: list[dict]) -> list[str]:
    return [f"- `{f['name']}` : {f['status']}" + (f" ({_num(f['value'])})" if f["value"] is not None else "")
            for f in items]


def _facts_md(items, reason: str | None) -> list[str]:
    if items is None:
        return [f"- fiche mgmt non affichee : {reason}"]
    if not items:
        return ["- fiche mgmt : aucun fait verifie dans ce cadran"]
    from value_machine.qual.evidence_sheet import _ASCII
    return [f"- [{f['category']} | {f['section']}] \"{f['quote'].translate(_ASCII)}\"" for f in items]


def _g(blk: dict, name: str, pct: bool = False) -> str:
    """Mesure Graham : valeur, ou '-' suivi de la raison."""
    v = blk[name]
    if v is None:
        return f"- ({blk[name + '_reason']})"
    return _num(v, pct) if pct or abs(v) >= 1e6 else f"{v:.2f}"


def graham_lines(g3: dict, g4: dict) -> tuple[str, str]:
    """Lignes Graham des cadrans 3 et 4 (memes textes pour vm analyze et vm value)."""
    l3 = f"- Graham : cash net {_g(g3, 'net_cash')} ; current ratio {_g(g3, 'current_ratio')} ; NCAV {_g(g3, 'ncav')}"
    l4 = (f"- Graham : NCAV / capitalisation {_g(g4, 'ncav_to_cap')} (repere publie "
          f"{g4['ncav_to_cap_reference']}, ch. 15) ; cash net / capitalisation {_g(g4, 'net_cash_to_cap', True)} ; "
          f"P/E Graham (BPA dilue moyen 3 ans) {_g(g4, 'pe')} x P/B {_g(g4, 'pb')} = {_g(g4, 'pe_x_pb')} "
          f"(repere publie {g4['pe_x_pb_reference']}, ch. 14 ; rd_intensive {g4['rd_intensive']})")
    return l3, l4


def render_md(card: dict) -> str:
    q = card["quadrants"]
    g3, g4 = graham_lines(q[3]["graham"], q[4]["graham"])
    ms = card["mgmt_sheet"]
    out = [f"# {card['ticker']} - {card['name']} - scorecard au {card['as_of']}",
           "",
           f"Comptes FY{card['fiscal_year'][:4]} (10-K depose le {card['filed']}). Affichage sans score : "
           "aucune note, aucun total, aucune decision.",
           "",
           f"## Cadran 1 - {TITLES[1]}", *_flags_md(q[1]["flags"]), *_facts_md(q[1]["mgmt_facts"], ms["reason"]),
           "",
           f"## Cadran 2 - {TITLES[2]}",
           f"- ROIC median : total {_num(q[2]['roic_total_median'], True)}, ex-cash "
           f"{_num(q[2]['roic_ex_cash_median'], True)} (n={q[2]['roic_n']}, manquants={q[2]['roic_missing']})",
           *_flags_md(q[2]["flags"]), f"- {q[2]['moat']}",
           "",
           f"## Cadran 3 - {TITLES[3]}",
           f"- dette : methode {q[3]['debt_method'] or '-'} ; dilution nette TCAM {_num(q[3]['dilution_cagr'], True)}",
           g3, *_flags_md(q[3]["flags"]), *_facts_md(q[3]["mgmt_facts"], ms["reason"]),
           "",
           f"## Cadran 4 - {TITLES[4]}",
           f"- capitalisation {_num(q[4]['market_cap'])}" + (f" ({q[4]['market_cap_reason']})" if q[4]["market_cap_reason"] else "")
           + f" ; r_f {_num(q[4]['rf'], True)}",
           f"- EPV operations {_num(q[4]['epv_operations'])} ; EPV fonds propres {_num(q[4]['epv_equity'])}"
           + (f" ({q[4]['epv_equity'] / q[4]['market_cap']:.2f} x capitalisation)"
              if q[4]["epv_equity"] and q[4]["market_cap"] else "")
           + (f" ({q[4]['epv_reason']})" if q[4]["epv_reason"] else ""),
           f"- OE_0 {_num(q[4]['oe0'])}" + (f" ({q[4]['oe0_reason']})" if q[4]["oe0_reason"] else "")
           + f" ; OE yield {_num(q[4]['oe_yield'], True)}, ecart vs r_f {_num(q[4]['oe_yield_spread_vs_rf'], True)}",
           f"- croissance implicite des OE (Reverse DCF, hurdle 10 %) {_num(q[4]['implied_growth'], True)}"
           + (f" ({q[4]['implied_growth_reason']})" if q[4]["implied_growth_reason"] else ""),
           g4,
           "",
           f"Drapeaux leves : {', '.join(card['flags_raised']) or 'aucun'} ; inconnus : "
           f"{', '.join(card['flags_unknown']) or 'aucun'}"]
    return "\n".join(out)
