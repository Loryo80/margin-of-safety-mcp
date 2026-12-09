"""OE de Buffett (1986) et amortissements : definition gelee REGISTER H4.3.

Deplacee de `backtest/h4.py` a l'identique (lot 0bis) ; reutilisee par le dossier
(REGISTER amendement 7, M8) et par le backtest H4, qui la reexporte.
"""
from __future__ import annotations

from datetime import date

from value_machine.quant import buffett_metrics as bm
from value_machine.quant import parser_xbrl as px

# H4.3 : chaine d'amortissement ; `Depreciation` seul -> inconnu ; conflit -> inconnu
DA_CHAIN = ("DepreciationDepletionAndAmortization", "DepreciationAndAmortization",
            "DepreciationAmortizationAndAccretionNet")
DA_SPLIT = ("Depreciation", "AmortizationOfIntangibleAssets")


def _read_da(cf, tag: str, row) -> float | None:
    """Valeur du tag dans le 10-K d'origine de la ligne ; XbrlError "conflict:" propagee."""
    fact = px.fact_in_filing(cf, tag, unit="USD", end=row.fiscal_year_end,
                             accession=row.original.accession)
    return None if fact is None else fact.value


def depreciation(cf, row) -> tuple[float | None, str]:
    """Amortissements (D&A) de l'exercice, lus dans le 10-K d'origine, chaine gelee H4.3.

    La chaine s'arrete au premier tag qui donne une valeur ou un conflit : voie 1 prime sur
    voie 2, etc., et un conflit sur un tag examine rend (None, "conflict") sans repli.
    Voie 4 : Depreciation + AmortizationOfIntangibleAssets (somme, meme depot) ; Depreciation
    seul -> (None, "depreciation_only") ; un conflit sur l'un des deux -> (None, "conflict")."""
    if row.original is None:
        return None, "no_original_filing"
    try:
        for tag in DA_CHAIN:
            value = _read_da(cf, tag, row)
            if value is not None:
                return value, tag
        dep, amort = (_read_da(cf, tag, row) for tag in DA_SPLIT)
    except px.XbrlError as exc:
        if str(exc).startswith("conflict:"):
            return None, "conflict"
        raise
    if dep is not None and amort is not None:
        return dep + amort, "Depreciation+AmortizationOfIntangibleAssets"
    if dep is not None:
        return None, "depreciation_only"
    return None, "missing"


def owner_earnings_b(cf, rows, history=()) -> dict[date, float | None]:
    """OE de Buffett (1986) = resultat net + amortissements - CapEx de maintenance ;
    None si un terme manque. ``history`` : exercices anterieurs, utilises pour la mediane seulement."""
    maint = bm.maint_capex([*history, *rows])
    out: dict[date, float | None] = {}
    for r in sorted(rows, key=lambda x: x.fiscal_year_end):
        da, _method = depreciation(cf, r)
        m, ni = maint[r.fiscal_year_end], r["net_income"]
        out[r.fiscal_year_end] = None if da is None or m is None or ni is None else ni + da - m
    return out
