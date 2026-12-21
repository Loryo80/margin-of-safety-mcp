"""S53.3: the securities zero proof refuses the names the balance-structure route reads (rules on only)."""
from __future__ import annotations

from datetime import date

import pytest

from value_machine.quant import balance_structure as bs
from value_machine.quant import normalizer as nz

END = date(2025, 12, 31)
MISSED = ("Investments", "DebtSecuritiesCurrent", "EquitySecuritiesFvNi", "EquitySecuritiesFvNiCurrent")


def _inst(name, value, end=END, dims=(), unit="USD", start=None, taxonomy="us-gaap"):
    from value_machine.providers.sec_edgar.instance import InstanceFact
    return InstanceFact(name, taxonomy, value, unit, start, end, dims)


@pytest.mark.parametrize("name", MISSED)
def test_structure_list_name_blocks_the_zero_proof(name):
    assert nz.no_securities_reported([_inst(name, 601_756_000.0)], END, proven_tags=True) is False


@pytest.mark.parametrize("name", MISSED)
def test_rules_off_path_is_unchanged(name):
    assert nz.no_securities_reported([_inst(name, 601_756_000.0)], END) is True
    assert nz.no_securities_reported([_inst(name, 601_756_000.0)], END, proven_tags=False) is True


def test_every_structure_list_name_blocks_the_zero_proof():  # no drift between the two routes
    assert bs.SECURITIES_LINES is nz.SECURITIES_LINES and len(nz.SECURITIES_LINES) == 22
    for name in sorted(bs.SECURITIES_LINES):
        assert nz.no_securities_reported([_inst(name, 5.0)], END, proven_tags=True) is False, name


@pytest.mark.parametrize("fact", [
    _inst("Investments", 0.0),                                        # zero value
    _inst("Investments", 5.0, dims=(("axis", "member"),)),            # dimensional
    _inst("Investments", 5.0, unit="EUR"),
    _inst("Investments", 5.0, end=date(2024, 12, 31)),                # another date
    _inst("Investments", 5.0, start=date(2025, 1, 1)),                # a duration
    _inst("Investments", 5.0, taxonomy="wynn"),                       # extension of the same local name
    _inst("LongTermInvestments", 5.0),                                # not in the list, not matched by the regex
    _inst("EquityMethodInvestments", 5.0),
])
def test_facts_that_do_not_block(fact):
    assert nz.no_securities_reported([fact], END, proven_tags=True) is True


def test_restricted_cash_exception_still_holds():  # B6 unchanged
    dis = [_inst("RestrictedCashAndInvestmentsCurrent", 5.0)]
    assert nz.no_securities_reported(dis, END, proven_tags=True) is True


def test_classify_still_reads_the_list():
    assert bs.classify("us-gaap:Investments") == "securities"
    assert bs.classify("wynn:Investments") != "securities"
