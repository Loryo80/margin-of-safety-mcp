"""OE de Buffett (1986) et amortissements : definition gelee H4.3, deplacee dans `quant/`
(lot 0bis) pour servir au dossier (amendement 7, M8). Le backtest H4 la reutilise telle quelle."""
from value_machine.backtest import h4
from value_machine.quant import owner_earnings as oe


def test_h4_reuses_quant_owner_earnings():
    assert h4.depreciation is oe.depreciation
    assert h4.owner_earnings_b is oe.owner_earnings_b
    assert h4.DA_CHAIN is oe.DA_CHAIN
    assert h4.DA_SPLIT is oe.DA_SPLIT
