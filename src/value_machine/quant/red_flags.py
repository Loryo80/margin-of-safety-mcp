"""Drapeaux rouges (PROJECT_PLAN 4.2). Seuils geles dans docs/REGISTER.md le 2026-12-07,
AVANT tout calcul de drapeau. Un drapeau est un fait a examiner, jamais un score.

Statuts :
- ``raised``  : la regle est franchie ;
- ``clear``   : la regle est evaluee et non franchie ;
- ``unknown`` : donnee manquante ou couverture insuffisante -- jamais lu comme ``clear`` ;
- ``info``    : publie tel quel, sans seuil (engagements de baux).

Fenetre = les exercices fournis (10 en pratique). Les mesures "a date" utilisent le
dernier exercice de la fenetre.
"""
from __future__ import annotations

import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

from value_machine.quant import buffett_metrics as bm
from value_machine.quant import financials_10y as f10
from value_machine.quant import graham_metrics as gm
from value_machine.quant import revenue as rv

# --- geles (docs/REGISTER.md, "Seuils red_flags") -------------------------------------
DILUTION_CAGR_MAX = 0.02            # net_dilution : TCAM > +2.0 %/an
DEBT_PAYBACK_MAX_YEARS = 4.0        # debt_payback : dette / FCF moyen > 4
DEBT_PAYBACK_FCF_YEARS = 3          # FCF moyen sur 3 exercices
CAPEX_SURGE_MULTIPLE = 1.5          # capex_surge : > 1.5 x mediane des annees PRECEDENTES
CAPEX_SURGE_LOOKBACK_YEARS = 10
CAPEX_SURGE_MIN_YEARS = 5
RD_INTENSIVE_MIN = 0.05             # rd_intensive : R&D/CA moyen >= 5 %
RD_INTENSIVE_YEARS = 3
CURRENT_RATIO_MIN = 2.0             # low_current_ratio : < 2.0 (Graham ch. 14)
AUDITOR_CHANGE_ITEM = "4.01"        # 8-K : changement d'auditeur
NON_RELIANCE_ITEM = "4.02"          # 8-K : etats financiers anterieurs non fiables

Status = Literal["raised", "clear", "unknown", "info"]


@dataclass(frozen=True)
class Flag:
    name: str
    status: Status
    value: float | None = None
    threshold: float | None = None
    detail: str = ""


@dataclass(frozen=True)
class RedFlagReport:
    fiscal_year_end: date
    flags: tuple[Flag, ...]

    def __getitem__(self, name: str) -> Flag:
        return next(f for f in self.flags if f.name == name)

    @property
    def raised(self) -> tuple[str, ...]:
        return tuple(f.name for f in self.flags if f.status == "raised")

    @property
    def unknown(self) -> tuple[str, ...]:
        return tuple(f.name for f in self.flags if f.status == "unknown")


def _ordered(rows: Sequence[f10.FinancialYear]) -> list[f10.FinancialYear]:
    if not rows:
        raise ValueError("red_flags: no fiscal year")
    return sorted(rows, key=lambda r: r.fiscal_year_end)


# ------------------------------------------------------------------ drapeaux

def net_dilution(rows: Sequence[f10.FinancialYear]) -> Flag:
    d = bm.net_dilution(rows)
    if d.cagr is None:
        return Flag("net_dilution", "unknown", None, DILUTION_CAGR_MAX, "fewer than 2 fiscal years with shares")
    return Flag("net_dilution", "raised" if d.cagr > DILUTION_CAGR_MAX else "clear", d.cagr,
                DILUTION_CAGR_MAX, f"diluted shares CAGR {d.first_year}-{d.last_year}")


def debt_payback(rows: Sequence[f10.FinancialYear]) -> Flag:
    ordered = _ordered(rows)
    last = ordered[-1]
    tail = ordered[-DEBT_PAYBACK_FCF_YEARS:]
    debt = last["debt"]
    fcf = [None if r["ocf"] is None or r["capex"] is None else r["ocf"] - r["capex"] for r in tail]
    if debt is None:
        return Flag("debt_payback", "unknown", None, DEBT_PAYBACK_MAX_YEARS, "debt unknown")
    if debt <= 0:
        return Flag("debt_payback", "clear", 0.0, DEBT_PAYBACK_MAX_YEARS, "no debt")
    if len(tail) < DEBT_PAYBACK_FCF_YEARS or any(v is None for v in fcf):
        return Flag("debt_payback", "unknown", None, DEBT_PAYBACK_MAX_YEARS,
                    f"FCF incomplete over {DEBT_PAYBACK_FCF_YEARS} fiscal years")
    mean_fcf = statistics.mean(fcf)          # moyenne exacte (fractions) : bornes nettes
    if mean_fcf <= 0:
        return Flag("debt_payback", "raised", None, DEBT_PAYBACK_MAX_YEARS, "debt > 0 and mean FCF <= 0")
    years = debt / mean_fcf
    return Flag("debt_payback", "raised" if years > DEBT_PAYBACK_MAX_YEARS else "clear", years,
                DEBT_PAYBACK_MAX_YEARS, f"debt / mean FCF over {DEBT_PAYBACK_FCF_YEARS} years (OCF - CapEx)")


def _capex_intensity(r: f10.FinancialYear) -> float | None:
    if r["capex"] is None or r["revenue"] is None or r["revenue"] <= 0:
        return None
    return r["capex"] / r["revenue"]


def capex_surge(rows: Sequence[f10.FinancialYear], history: Sequence[f10.FinancialYear] = ()) -> Flag:
    """``history`` : exercices anterieurs a ``rows`` ; ils fournissent les annees de comparaison."""
    ordered = _ordered([*history, *rows])
    last = _ordered(rows)[-1]
    current = _capex_intensity(last)
    compared = [r for r in ordered
                if 1 <= bm.fiscal_years_between(r.fiscal_year_end, last.fiscal_year_end) <= CAPEX_SURGE_LOOKBACK_YEARS
                and _capex_intensity(r) is not None]
    prior = [_capex_intensity(r) for r in compared]
    if current is None or len(prior) < CAPEX_SURGE_MIN_YEARS:
        return Flag("capex_surge", "unknown", None, CAPEX_SURGE_MULTIPLE,
                    f"{len(prior)} prior years (>= {CAPEX_SURGE_MIN_YEARS} required)")
    if rv.is_mixed([*compared, last]):
        return Flag("capex_surge", "unknown", None, CAPEX_SURGE_MULTIPLE, rv.MIXED_DEFINITIONS)
    median = statistics.median(prior)
    if median <= 0:
        return Flag("capex_surge", "unknown", None, CAPEX_SURGE_MULTIPLE, "median CapEx/revenue is zero")
    multiple = current / median
    return Flag("capex_surge", "raised" if multiple > CAPEX_SURGE_MULTIPLE else "clear", multiple,
                CAPEX_SURGE_MULTIPLE,
                f"CapEx/revenue {current:.1%} vs median {median:.1%} over {len(prior)} prior years")


def rd_intensive(rows: Sequence[f10.FinancialYear]) -> Flag:
    tail = _ordered(rows)[-RD_INTENSIVE_YEARS:]
    ratios = [gm.rd_to_revenue(r).value for r in tail]
    if len(tail) < RD_INTENSIVE_YEARS or any(v is None for v in ratios):
        return Flag("rd_intensive", "unknown", None, RD_INTENSIVE_MIN,
                    f"R&D/revenue incomplete over {RD_INTENSIVE_YEARS} fiscal years")
    if rv.is_mixed(tail):
        return Flag("rd_intensive", "unknown", None, RD_INTENSIVE_MIN, rv.MIXED_DEFINITIONS)
    mean = statistics.mean(ratios)
    return Flag("rd_intensive", "raised" if mean >= RD_INTENSIVE_MIN else "clear", mean, RD_INTENSIVE_MIN,
                f"mean R&D/revenue over {RD_INTENSIVE_YEARS} years")


def ebit_discontinuity(rows: Sequence[f10.FinancialYear]) -> Flag:
    """REGISTER F1.8 : EBIT <= 0 OU inconnu leve le drapeau ; amendement 0.1.20 (S28.3) : ``unknown`` seulement
    quand AUCUN exercice n'a un EBIT connu."""
    c = gm.ebit_continuity(rows)
    bad = c.negative_or_zero + c.missing
    detail = f"{c.positive} positive, {c.negative_or_zero} <= 0, {c.missing} unknown"
    if c.positive + c.negative_or_zero == 0:
        return Flag("ebit_discontinuity", "unknown", None, 0.0, detail)
    return Flag("ebit_discontinuity", "raised" if bad else "clear", float(bad), 0.0, detail)


def low_current_ratio(rows: Sequence[f10.FinancialYear]) -> Flag:
    cr = gm.current_ratio(_ordered(rows)[-1])
    if cr.value is None:
        return Flag("low_current_ratio", "unknown", None, CURRENT_RATIO_MIN, cr.reason or "")
    return Flag("low_current_ratio", "raised" if cr.value < CURRENT_RATIO_MIN else "clear", cr.value,
                CURRENT_RATIO_MIN, "current assets / current liabilities")


def debt_exceeds_ncav(rows: Sequence[f10.FinancialYear]) -> Flag:
    """Graham ch. 14 : dette a long terme > actifs courants nets (AC - PC)."""
    last = _ordered(rows)[-1]
    lt, ca, cl = last["debt_noncurrent"], last["current_assets"], last["current_liabilities"]
    if lt is None or ca is None or cl is None:
        return Flag("debt_exceeds_ncav", "unknown", None, None, "long-term debt or current assets/liabilities unknown")
    nca = ca - cl
    return Flag("debt_exceeds_ncav", "raised" if lt > nca else "clear", lt - nca, 0.0,
                "long-term debt - (current assets - current liabilities)")


def regulatory_8k(
    filings: Sequence[Mapping] | None, window_start: date, window_end: date, *, history_complete: bool,
) -> tuple[Flag, Flag]:
    """8-K items 4.01 / 4.02 deposes dans [window_start, window_end].

    ``filings`` : lignes du provider SEC (``form``, ``filing_date``, ``items``).
    ``history_complete`` : l'appelant garantit que la liste couvre toute la fenetre
    (la page "recent" des submissions SEC est tronquee). Sinon, une absence est
    ``unknown`` ; une presence reste ``raised``.
    """
    out = []
    for name, item in (("auditor_change", AUDITOR_CHANGE_ITEM), ("non_reliance", NON_RELIANCE_ITEM)):
        if filings is None:
            out.append(Flag(name, "unknown", None, None, "8-K filings not provided"))
            continue
        hits = sorted(
            f["filing_date"] for f in filings
            if str(f.get("form", "")).startswith("8-K")
            and f.get("filing_date") and window_start.isoformat() <= f["filing_date"] <= window_end.isoformat()
            and item in [i.strip() for i in str(f.get("items") or "").split(",")]
        )
        if hits:
            out.append(Flag(name, "raised", float(len(hits)), None, f"8-K item {item}: {', '.join(hits)}"))
        elif history_complete:
            out.append(Flag(name, "clear", 0.0, None, f"no 8-K item {item}"))
        else:
            out.append(Flag(name, "unknown", None, None, "filing history incomplete over the window"))
    return out[0], out[1]


# ASC 842 : date d'entree en vigueur pour les societes cotees (exercices OUVERTS apres le
# 15 decembre 2018). Date d'une norme, pas un seuil de mesure : pas d'entree REGISTER.
ASC842_EFFECTIVE = date(2018, 12, 15)
LEASE_DETAIL = ("operating lease liabilities on the balance sheet; excludes leases not yet commenced "
                "and purchase commitments (excluded from debt)")
PRE_ASC842_SUFFIX = "; pre_asc842_possible: the standard may not have applied to this fiscal year"


def lease_commitments(rows: Sequence[f10.FinancialYear]) -> Flag:
    last = _ordered(rows)[-1]
    v = last["operating_lease_liabilities"]
    detail = LEASE_DETAIL
    if v == 0 and last.fiscal_year_end - timedelta(days=364) <= ASC842_EFFECTIVE:
        detail += PRE_ASC842_SUFFIX
    return Flag("operating_lease_commitments", "info" if v is not None else "unknown", v, None, detail)


def red_flags(
    rows: Sequence[f10.FinancialYear],
    *,
    history: Sequence[f10.FinancialYear] = (),
    filings: Sequence[Mapping] | None = None,
    filings_history_complete: bool = False,
    filings_until: date | None = None,
) -> RedFlagReport:
    """``filings_until`` : fin de la fenetre 8-K = date d'analyse (``as_of`` ou aujourd'hui).
    Par defaut : depot du 10-K du dernier exercice. Un 8-K 4.02 depose APRES ce 10-K mais
    connu a la date d'analyse doit compter."""
    ordered = _ordered(rows)
    # fenetre 8-K : du debut du premier exercice a la date d'analyse
    start = ordered[0].fiscal_year_end - timedelta(days=364)
    last = ordered[-1]
    end = filings_until or (last.original_filing_date if "revenue" in last.sources else last.fiscal_year_end)
    auditor, non_reliance = regulatory_8k(filings, start, end, history_complete=filings_history_complete)
    flags = (
        net_dilution(ordered), debt_payback(ordered), capex_surge(ordered, history), rd_intensive(ordered),
        ebit_discontinuity(ordered), low_current_ratio(ordered), debt_exceeds_ncav(ordered),
        auditor, non_reliance, lease_commitments(ordered),
    )
    return RedFlagReport(ordered[-1].fiscal_year_end, flags)
