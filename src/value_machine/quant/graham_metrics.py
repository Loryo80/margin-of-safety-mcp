"""Mesures de sante Graham (PROJECT_PLAN 4.2), sans prix et sans seuil.

Mesures brutes uniquement ; les seuils de jugement (geles dans docs/REGISTER.md) sont
dans quant/red_flags.py. P/E x P/B demande des prix : Phase 2.

- Cash net = cash excedentaire - dette (REGISTER).
- Current ratio = actifs courants / passifs courants.
- NCAV = actifs courants - passifs totaux - actions preferentielles (Graham ch. 15 ; REGISTER A5.4 ;
  preferentielles inconnues -> None).
- Continuite : exercices avec EBIT > 0 sur les exercices connus ; les manquants sont
  comptes a part, jamais supposes positifs.
- R&D / CA (brut ; la R&D est en charge en US-GAAP, piege 3).
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from value_machine.quant import financials_10y as f10
from value_machine.quant import normalizer as nz
from value_machine.quant.buffett_metrics import DebtOf, Ratio, default_debt
from value_machine.quant.debt_filing import lease_only
from value_machine.quant.debt_rules import LEASES_INSIDE_UNKNOWN


def net_cash(r: f10.FinancialYear, *, debt_of: DebtOf = default_debt) -> Ratio:
    provisional = not f10.DEBT_DEFINITION_FROZEN
    cash, debt = r["excess_cash"], debt_of(r)
    if cash is None or debt is None:
        return Ratio(None, "missing_input", provisional)
    return Ratio(cash - debt, None, provisional)


INCLUDES_FINANCE_LEASES = frozenset({nz.DEBT_NONCURRENT_INCL_FINANCE_LEASES, nz.DEBT_CURRENT_INCL_FINANCE_LEASES})


def net_cash_excl_finance_leases(r: f10.FinancialYear, *, debt_of: DebtOf = default_debt) -> Ratio:
    """Cash excedentaire - (dette - composantes de location-financement) (REGISTER 0.1.19, S25).

    Une composante qui inclut les loyers de financement dans son montant les rend inseparables : None."""
    provisional = not f10.DEBT_DEFINITION_FROZEN
    cash, debt = r["excess_cash"], debt_of(r)
    components = getattr(getattr(r, "debt", None), "components", None)
    if cash is None or debt is None or not components:
        return Ratio(None, "missing_input", provisional)
    if (any(tag in INCLUDES_FINANCE_LEASES for tag, _ in components)
            or getattr(r.debt, "note", None) == LEASES_INSIDE_UNKNOWN):
        return Ratio(None, "finance_leases_not_separated", provisional)
    leases = sum(v for tag, v in components if lease_only(nz._local(tag)))
    leases += getattr(r.debt, "leases_inside", None) or 0.0       # S29.11.2 : deja dans les lignes de dette
    return Ratio(cash - (debt - leases), None, provisional)


def current_ratio(r: f10.FinancialYear) -> Ratio:
    ca, cl = r["current_assets"], r["current_liabilities"]
    if ca is None or cl is None:
        return Ratio(None, "missing_input")
    if cl <= 0:
        return Ratio(None, "non_positive_denominator")
    return Ratio(ca / cl)


def ncav(r: f10.FinancialYear) -> Ratio:
    ca, tl, pref = r["current_assets"], r["total_liabilities"], r["preferred_stock"]
    if ca is None or tl is None or pref is None:
        return Ratio(None, "missing_input")
    return Ratio(ca - tl - pref)


def ncav_per_share(r: f10.FinancialYear) -> Ratio:
    """Base de split la plus recente (comparable entre exercices, pas a un prix historique)."""
    n, sh = ncav(r), r["diluted_shares_latest_basis"]
    if n.value is None or sh is None:
        return Ratio(None, "missing_input")
    if sh <= 0:
        return Ratio(None, "non_positive_denominator")
    return Ratio(n.value / sh)


def rd_to_revenue(r: f10.FinancialYear) -> Ratio:
    rd, rev = r["rd_expense"], r["revenue"]
    if rd is None or rev is None:
        return Ratio(None, "missing_input")
    if rev <= 0:
        return Ratio(None, "non_positive_denominator")
    return Ratio(rd / rev)


@dataclass(frozen=True)
class Continuity:
    positive: int
    negative_or_zero: int
    missing: int
    all_known_positive: bool        # vrai seulement si AUCUN exercice manquant ni <= 0


def ebit_continuity(rows: Sequence[f10.FinancialYear]) -> Continuity:
    vals = [r["ebit"] for r in rows]
    pos = sum(1 for v in vals if v is not None and v > 0)
    neg = sum(1 for v in vals if v is not None and v <= 0)
    miss = sum(1 for v in vals if v is None)
    return Continuity(pos, neg, miss, bool(vals) and neg == 0 and miss == 0)


@dataclass(frozen=True)
class GrahamYear:
    net_cash: Ratio
    current_ratio: Ratio
    ncav: Ratio
    ncav_per_share: Ratio
    rd_to_revenue: Ratio


@dataclass(frozen=True)
class GrahamReport:
    by_year: dict[date, GrahamYear]
    ebit_continuity: Continuity
    provisional: bool


def graham_report(rows: Sequence[f10.FinancialYear], *, debt_of: DebtOf = default_debt) -> GrahamReport:
    by_year = {
        r.fiscal_year_end: GrahamYear(
            net_cash(r, debt_of=debt_of), current_ratio(r), ncav(r), ncav_per_share(r), rd_to_revenue(r)
        )
        for r in sorted(rows, key=lambda r: r.fiscal_year_end)
    }
    return GrahamReport(by_year, ebit_continuity(rows), provisional=not f10.DEBT_DEFINITION_FROZEN)


# ------------------------------------------------------------------ au prix (REGISTER amendement G)
# Affichage seulement. Les reperes publies sont montres a cote des valeurs ; AUCUNE
# comparaison n'est faite en code (pas de booleen, pas d'effet sur les codes de sortie).

PE_YEARS = 3                    # Graham ch. 14 : benefices moyens des 3 dernieres annees
NCAV_TO_CAP_REFERENCE = 1.5     # ch. 15 : achat sous 2/3 du NCAV
PE_X_PB_REFERENCE = 22.5        # ch. 14 : P/E 15 x P/B 1.5


def _per_cap(x: Ratio, market_cap: float | None) -> Ratio:
    if market_cap is None or market_cap <= 0:
        return Ratio(None, "missing_market_cap", x.provisional)
    if x.value is None:
        return Ratio(None, x.reason, x.provisional)
    return Ratio(x.value / market_cap, None, x.provisional)


def pe_graham(rows: Sequence[f10.FinancialYear], price: float | None) -> Ratio:
    """Cours / moyenne du BPA dilue des 3 derniers exercices (REGISTER A5.5, sans repli).

    Chaque BPA est mis dans la base de la derniere ligne : BPA_i / (facteur_i / facteur_derniere).
    Le facteur est celui du DEPOT QUI A FOURNI le BPA (``eps_split_factor``, REGISTER A6.1),
    pas celui du depot des actions (``split_factor``) : le P/E ne depend plus des actions.
    """
    if price is None or price <= 0:
        return Ratio(None, "missing_price")
    tail = sorted(rows, key=lambda r: r.fiscal_year_end)[-PE_YEARS:]
    if len(tail) < PE_YEARS or any(r["eps_diluted"] is None or r.eps_split_factor is None for r in tail):
        return Ratio(None, "missing_input")
    last_factor = tail[-1].eps_split_factor
    if last_factor <= 0 or any(r.eps_split_factor <= 0 for r in tail):
        return Ratio(None, "missing_input")
    adjusted = [r["eps_diluted"] / (r.eps_split_factor / last_factor) for r in tail]
    mean = sum(adjusted) / PE_YEARS
    if mean <= 0:
        return Ratio(None, "non_positive_earnings")
    return Ratio(price / mean)


def pb(r: f10.FinancialYear, market_cap: float | None) -> Ratio:
    if market_cap is None or market_cap <= 0:
        return Ratio(None, "missing_market_cap")
    eq = r["equity"]
    if eq is None:
        return Ratio(None, "missing_input")
    if eq <= 0:
        return Ratio(None, "non_positive_book")
    return Ratio(market_cap / eq)


@dataclass(frozen=True)
class GrahamAtPrice:
    fiscal_year_end: date
    net_cash: Ratio
    net_cash_to_cap: Ratio
    net_cash_excl_finance_leases: Ratio
    current_ratio: Ratio
    ncav: Ratio
    ncav_to_cap: Ratio
    pe: Ratio
    pb: Ratio
    pe_x_pb: Ratio


def at_price(rows: Sequence[f10.FinancialYear], market_cap: float | None, price: float | None, *,
             debt_of: DebtOf = default_debt) -> GrahamAtPrice:
    """Mesures Graham du DERNIER exercice de la fenetre, rapportees a la capitalisation a T."""
    last = max(rows, key=lambda r: r.fiscal_year_end)
    nc, n = net_cash(last, debt_of=debt_of), ncav(last)
    pe, b = pe_graham(rows, price), pb(last, market_cap)
    product = (Ratio(pe.value * b.value) if pe.value is not None and b.value is not None
               else Ratio(None, pe.reason or b.reason))
    return GrahamAtPrice(last.fiscal_year_end, nc, _per_cap(nc, market_cap),
                         net_cash_excl_finance_leases(last, debt_of=debt_of), current_ratio(last),
                         n, _per_cap(n, market_cap), pe, b, product)
