"""Titres courants lus dans la structure du bilan (REGISTER, serveur MCP 0.1.15, S3 a S6). Donnees
construites a la main, hors reseau."""
from datetime import date

import pytest

from value_machine.providers.sec_edgar.calculation import Arc, Role
from value_machine.providers.sec_edgar.instance import InstanceFact
from value_machine.quant import balance_structure as bs

END = date(2025, 12, 31)
CASH = "CashAndCashEquivalentsAtCarryingValue"
TOTAL = "us-gaap:AssetsCurrent"
EXT = "http://example.com/20251231"


def fact(name, value, *, taxonomy="us-gaap", end=END, start=None, unit="USD", dims=()):
    return InstanceFact(name, taxonomy, float(value), unit, start, end, tuple(dims))


def role(lines, *, parent=TOTAL, uri="http://x/role/BalanceSheet"):
    """``lines`` : (nom qualifie, poids)."""
    return Role(uri, tuple(Arc(parent, child, weight, False) for child, weight in lines))


def facts(total, **named):
    return [fact("AssetsCurrent", total), *(fact(n, v) for n, v in named.items())]


def run(roles, fs, cash=2812.0):
    return bs.current_securities(roles, fs, END, CASH, cash)


NEE_LINES = [(f"us-gaap:{CASH}", 1.0), ("us-gaap:InventoryNet", 1.0), ("us-gaap:DerivativeAssetsCurrent", 1.0),
             ("us-gaap:OtherAssetsCurrent", 1.0)]
NEE_FACTS = dict(**{CASH: 2812}, InventoryNet=2420, DerivativeAssetsCurrent=997, OtherAssetsCurrent=1171)


def test_no_securities_line_is_a_proven_zero():
    out = run([role(NEE_LINES)], facts(7400, **NEE_FACTS))
    assert (out.value, out.method, out.lines, out.unknown) == (0.0, "balance_structure_zero", (), None)


def test_securities_line_is_read():
    lines = [*NEE_LINES, ("us-gaap:MarketableSecuritiesCurrent", 1.0)]
    out = run([role(lines)], facts(7900, MarketableSecuritiesCurrent=500, **NEE_FACTS))
    assert (out.value, out.method, out.unknown) == (500.0, "balance_structure", None)
    assert out.lines == (("us-gaap:MarketableSecuritiesCurrent", 500.0),)


def test_two_securities_lines_are_added_with_their_weights():
    lines = [*NEE_LINES, ("us-gaap:ShortTermInvestments", 1.0), ("us-gaap:TradingSecurities", -1.0)]
    out = run([role(lines)], facts(7400 + 300 - 40, ShortTermInvestments=300, TradingSecurities=40, **NEE_FACTS))
    assert out.value == 260.0 and out.method == "balance_structure"
    assert out.lines == (("us-gaap:ShortTermInvestments", 300.0), ("us-gaap:TradingSecurities", 40.0))


def test_subtotal_is_opened_down_to_its_final_lines():
    """Intuit : les titres sont sous un sous-total ; sans l'ouvrir, la regle rendrait un faux zero."""
    top = role([("ext:CurrentAssetsBeforeFunds", 1.0), ("us-gaap:OtherAssetsCurrent", 1.0)])
    sub = role([(f"us-gaap:{CASH}", 1.0), ("us-gaap:DebtSecuritiesAvailableForSaleExcludingAccruedInterestCurrent", 1.0)],
               parent="ext:CurrentAssetsBeforeFunds")
    one = Role(top.uri, top.arcs + sub.arcs)
    fs = [*facts(4174, **{CASH: 2812}, OtherAssetsCurrent=897,
                 DebtSecuritiesAvailableForSaleExcludingAccruedInterestCurrent=465),
          fact("CurrentAssetsBeforeFunds", 3277, taxonomy=EXT)]
    out = run([one], fs)
    assert (out.value, out.method) == (465.0, "balance_structure")


def test_subtotal_weight_is_multiplied_down():
    top = role([(f"us-gaap:{CASH}", 1.0), ("ext:Net", -1.0)])
    sub = role([("us-gaap:ShortTermInvestments", -1.0)], parent="ext:Net")
    out = run([Role(top.uri, top.arcs + sub.arcs)], facts(2912, **{CASH: 2812}, ShortTermInvestments=100))
    assert out.value == 100.0


@pytest.mark.parametrize("name", [
    "ext:ShortTermInvestmentsExcludingEquitySecurities",      # eBay : extension
    "ext:MarketableSecuritiesCurrent",                        # nom de la liste, mais hors us-gaap
    "us-gaap:EquityMethodInvestments", "us-gaap:InterestBearingDepositsInBanks",
    "us-gaap:CertificatesOfDepositAtCarryingValue", "us-gaap:TimeDepositsAtCarryingValue",
    "us-gaap:CommercialPaperAtCarryingValue", "ext:MoneyMarketFunds", "ext:UsTreasuryBills",
    "ext:Shortterminvestments",                               # casse : douteux quand meme
    "us-gaap:DepositsAssets", "ext:ShortTermDeposits", "ext:SortTermDeposit",     # NovaGold, Genpact, My Size
    "ext:CorporateBonds", "ext:USGovernmentObligations", "ext:MutualFunds", "ext:TBills", "ext:FixedDeposits",
    "ext:ReceivablesAndMarketableSecurities", "ext:InvestmentsAndAccountsReceivable", "us-gaap:EscrowDeposit",
    "ext:BankPlacements", "ext:DebentureAssets", "ext:CashHeldInTrustAccount", "ext:FinancialAssetsCurrent",
])
def test_doubtful_line_stays_unknown(name):
    prefix, _, local = name.partition(":")
    fs = [*facts(7900, **NEE_FACTS), fact(local, 500, taxonomy="us-gaap" if prefix == "us-gaap" else EXT)]
    out = run([role([*NEE_LINES, (name, 1.0)])], fs)
    assert (out.value, out.method, out.unknown) == (None, None, "doubtful_line")


@pytest.mark.parametrize("name", [
    "us-gaap:NetInvestmentInLeaseCurrent", "us-gaap:FinancingReceivableRecordedInvestmentCurrent",
])
def test_receivable_and_lease_lines_are_neutral(name):
    fs = [*facts(7900, **NEE_FACTS), fact(name.partition(":")[2], 500)]
    assert run([role([*NEE_LINES, (name, 1.0)])], fs).method == "balance_structure_zero"


def test_lowercase_restricted_or_lease_is_not_neutral():
    fs = [*facts(7900, **NEE_FACTS), fact("ReleasedInvestments", 500, taxonomy=EXT)]
    assert run([role([*NEE_LINES, ("ext:ReleasedInvestments", 1.0)])], fs).unknown == "doubtful_line"


def test_doubtful_line_at_zero_does_not_block():
    fs = [*facts(7400, **NEE_FACTS), fact("OtherInvestmentsThing", 0, taxonomy=EXT)]
    assert run([role([*NEE_LINES, ("ext:OtherInvestmentsThing", 1.0)])], fs).method == "balance_structure_zero"


@pytest.mark.parametrize("total, ok", [(7400 * (1 + 0.00009), True), (7400 * (1 - 0.00009), True),
                                       (7400 * (1 + 0.00011), False), (7400 * (1 - 0.00011), False)])
def test_sum_must_match_total_within_one_hundredth_of_a_percent(total, ok):
    out = run([role(NEE_LINES)], facts(total, **NEE_FACTS))
    assert (out.unknown is None) is ok and (ok or out.unknown == "sum_mismatch")


def test_line_without_fact_counts_zero_and_the_sum_check_catches_a_missing_amount():
    lines = [*NEE_LINES, ("us-gaap:PrepaidExpenseCurrent", 1.0)]
    assert run([role(lines)], facts(7400, **NEE_FACTS)).method == "balance_structure_zero"
    assert run([role(lines)], facts(7500, **NEE_FACTS)).unknown == "sum_mismatch"


def test_cash_line_must_be_the_cash_already_read():
    assert run([role(NEE_LINES)], facts(7400, **NEE_FACTS), cash=2800.0).unknown == "cash_line_missing"
    other = [("us-gaap:Cash", 1.0), *NEE_LINES[1:]]
    fs = [*facts(7400, InventoryNet=2420, DerivativeAssetsCurrent=997, OtherAssetsCurrent=1171), fact("Cash", 2812)]
    assert run([role(other)], fs).unknown == "cash_line_missing"


def test_extension_line_named_like_cash_is_not_the_cash_line():
    lines = [(f"ext:{CASH}", 1.0), *NEE_LINES[1:]]
    fs = [*facts(7400, InventoryNet=2420, DerivativeAssetsCurrent=997, OtherAssetsCurrent=1171),
          fact(CASH, 2812, taxonomy=EXT)]
    assert run([role(lines)], fs).unknown == "cash_line_missing"


def test_roles_must_agree_on_the_securities_amount():
    main = role([*NEE_LINES, ("us-gaap:ShortTermInvestments", 1.0)])
    same = role([(f"us-gaap:{CASH}", 1.0), ("us-gaap:ShortTermInvestments", 1.0), ("ext:ReceivableA", 1.0)], uri="http://x/role/Other")
    none = role([(f"us-gaap:{CASH}", 1.0), ("ext:ReceivableB", 1.0)], uri="http://x/role/Summary")
    fs = [*facts(7900, ShortTermInvestments=500, **NEE_FACTS), fact("ReceivableA", 4588, taxonomy=EXT),
          fact("ReceivableB", 5088, taxonomy=EXT)]
    assert run([main, same], fs).value == 500.0
    assert run([main, none], fs).unknown == "roles_disagree"


def test_every_role_must_pass_the_sum_check():
    bad = role([(f"us-gaap:{CASH}", 1.0), ("us-gaap:InventoryNet", 1.0)], uri="http://x/role/Other")
    assert run([role(NEE_LINES), bad], facts(7400, **NEE_FACTS)).unknown == "sum_mismatch"


def test_roles_without_current_assets_are_ignored_and_none_left_is_unknown():
    other = role([("us-gaap:AssetsCurrent", 1.0)], parent="us-gaap:Assets", uri="http://x/role/Other")
    assert run([other, role(NEE_LINES)], facts(7400, **NEE_FACTS)).method == "balance_structure_zero"
    assert run([other], facts(7400, **NEE_FACTS)).unknown == "no_current_assets_role"
    assert run([], facts(7400, **NEE_FACTS)).unknown == "no_current_assets_role"
    assert run(None, facts(7400, **NEE_FACTS)).unknown == "no_structure"


def test_extension_total_is_not_the_current_assets_total():
    assert run([role(NEE_LINES, parent="ext:AssetsCurrent")], facts(7400, **NEE_FACTS)).unknown == "no_current_assets_role"


def test_prohibited_or_unreadable_arc_is_unknown():
    r = role(NEE_LINES)
    extra = Arc("us-gaap:Assets", "us-gaap:Goodwill", 1.0, True)
    assert run([Role(r.uri, (*r.arcs, extra))], facts(7400, **NEE_FACTS)).unknown == "broken_arc"
    noweight = Arc(TOTAL, "us-gaap:PrepaidExpenseCurrent", None, False)
    assert run([Role(r.uri, (*r.arcs, noweight))], facts(7400, **NEE_FACTS)).unknown == "broken_arc"


def test_cycle_is_unknown():
    r = role([*NEE_LINES, ("ext:A", 1.0)])
    loop = (Arc("ext:A", "ext:B", 1.0, False), Arc("ext:B", "ext:A", 1.0, False))
    assert run([Role(r.uri, r.arcs + loop)], facts(7400, **NEE_FACTS)).unknown == "cycle"


def test_missing_zero_or_conflicting_total_is_unknown():
    assert run([role(NEE_LINES)], [fact(n, v) for n, v in NEE_FACTS.items()]).unknown == "no_total"
    assert run([role(NEE_LINES)], facts(0, **NEE_FACTS)).unknown == "no_total"
    assert run([role(NEE_LINES)], [*facts(7400, **NEE_FACTS), fact("AssetsCurrent", 7300)]).unknown == "duplicate_fact"


def test_two_different_facts_for_one_line_is_unknown_but_a_repeated_fact_is_fine():
    assert run([role(NEE_LINES)], [*facts(7400, **NEE_FACTS), fact("InventoryNet", 2000)]).unknown == "duplicate_fact"
    assert run([role(NEE_LINES)], [*facts(7400, **NEE_FACTS), fact("InventoryNet", 2420)]).method == "balance_structure_zero"


def test_only_non_dimensional_usd_balances_at_the_balance_date_are_line_values():
    noise = [fact("InventoryNet", 9, dims=(("a", "b"),)), fact("InventoryNet", 9, unit="EUR"),
             fact("InventoryNet", 9, end=date(2024, 12, 31)), fact("InventoryNet", 9, start=date(2025, 1, 1)),
             fact("InventoryNet", 9, taxonomy=EXT)]
    assert run([role(NEE_LINES)], [*facts(7400, **NEE_FACTS), *noise]).method == "balance_structure_zero"


@pytest.mark.parametrize("name, blocks", [
    ("MarketableSecuritiesCurrent", True), ("ShortTermInvestments", True), ("OtherShortTermInvestments", True),
    ("HeldToMaturitySecuritiesCurrent", True), ("AvailableForSaleSecuritiesDebtSecurities", False),
    ("MarketableSecurities", False), ("MarketableSecuritiesNoncurrent", False), ("RestrictedInvestmentsCurrent", False),
])
def test_zero_is_refused_when_a_current_securities_fact_sits_outside_the_lines(name, blocks):
    out = run([role(NEE_LINES)], [*facts(7400, **NEE_FACTS), fact(name, 300)])
    assert (out.unknown == "current_fact_outside_lines") is blocks and (blocks or out.value == 0.0)


def test_outside_fact_guard_ignores_zero_dimensional_and_other_dates_but_not_extensions():
    quiet = [fact("ShortTermInvestments", 0), fact("ShortTermInvestments", 5, dims=(("a", "b"),)),
             fact("ShortTermInvestments", 5, end=date(2024, 12, 31)), fact("ShortTermInvestments", 5, unit="EUR")]
    assert run([role(NEE_LINES)], [*facts(7400, **NEE_FACTS), *quiet]).value == 0.0
    ext = fact("ShortTermInvestments", 5, taxonomy=EXT)
    assert run([role(NEE_LINES)], [*facts(7400, **NEE_FACTS), ext]).unknown == "current_fact_outside_lines"


def test_outside_fact_guard_does_not_apply_when_a_line_is_read():
    lines = [*NEE_LINES, ("us-gaap:AvailableForSaleSecuritiesDebtSecuritiesCurrent", 1.0)]
    fs = [*facts(7900, AvailableForSaleSecuritiesDebtSecuritiesCurrent=500, **NEE_FACTS), fact("ShortTermInvestments", 500)]
    assert run([role(lines)], fs).value == 500.0


def test_frozen_list_has_the_22_names_of_the_register():
    assert len(bs.SECURITIES_LINES) == 22 and bs.TOLERANCE == 1e-4
    assert {"Investments", "EquitySecuritiesFvNi", "DebtSecuritiesHeldToMaturityAmortizedCostAfterAllowanceForCreditLossCurrent",
            "MarketableSecuritiesFixedMaturitiesCurrent"} <= bs.SECURITIES_LINES


@pytest.mark.parametrize("name", ["ext:MarketableDebtCurrent", "ext:NonRestrictedInvestments"])
def test_marketable_and_non_leading_restricted_are_doubtful(name):
    fs = [*facts(7900, **NEE_FACTS), fact(name.partition(":")[2], 500, taxonomy=EXT)]
    assert run([role([*NEE_LINES, (name, 1.0)])], fs).unknown == "doubtful_line"


def test_lines_that_net_to_zero_are_still_lines_read():
    lines = [*NEE_LINES, ("us-gaap:ShortTermInvestments", 1.0), ("us-gaap:TradingSecurities", -1.0)]
    out = run([role(lines)], facts(7400, ShortTermInvestments=40, TradingSecurities=40, **NEE_FACTS))
    assert (out.value, out.method, len(out.lines)) == (0.0, "balance_structure", 2)


# ------------------------------------------------------------------ revision S10-S14 (REGISTER, apres la relecture)
@pytest.mark.parametrize("name", [
    "us-gaap:CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
    "ext:FundsHeldForClients", "ext:CustomerCollateralAssets", "ext:AmountsHeldForCustomers",
    "us-gaap:DerivativeInstrumentsAndHedges", "us-gaap:AccountsReceivableFromSecuritization",
    "us-gaap:AccountsNotesAndLoansReceivableNetCurrent", "us-gaap:NotesReceivableNetCurrent",
    "us-gaap:LoansReceivableNet", "us-gaap:SalesTypeLeaseNetInvestmentInLeaseCurrent",
    "ext:NotesReceivableNetCurrent", "ext:CurrentAssetsDerviatives",                 # HPE, NEE : mots reconnus
    "ext:InsuranceCostsCurrent", "ext:StockpileAssets", "ext:MaterialsAndSupplies", "ext:DeferredCharges",
    "ext:FuelOil", "ext:Merchandise", "ext:FinishedGoodsAndWorkInProcess", "ext:IncentivesCurrent", "ext:TaxAssets",
    "ext:AdvancesToSuppliers", "ext:ContractAssetNet", "ext:DueFromAffiliates", "ext:UnbilledRevenue",
    "us-gaap:DisposalGroupCurrent", "ext:AssetsHeldForSaleX", "ext:Prepayments", "ext:OtherAssetsCurrentX",
    "ext:RegulatoryBalancing", "ext:Allowances", "ext:ExpensesPaid",
])
def test_recognized_non_securities_lines_are_neutral(name):
    local = name.partition(":")[2]
    fs = [*facts(7900, **NEE_FACTS), fact(local, 500, taxonomy="us-gaap" if name.startswith("us-gaap") else EXT)]
    out = run([role([*NEE_LINES, (name, 1.0)])], fs)
    assert (out.value, out.method, out.unknown) == (0.0, "balance_structure_zero", None)


def test_unrecognized_line_stays_unknown_and_so_does_a_line_read_beside_it():
    fs = [*facts(7900, **NEE_FACTS), fact("WidgetsHeld", 500, taxonomy=EXT)]
    assert run([role([*NEE_LINES, ("ext:WidgetsHeld", 1.0)])], fs).unknown == "unrecognized_line"
    lines = [*NEE_LINES, ("us-gaap:ShortTermInvestments", 1.0), ("ext:WidgetsHeld", 1.0)]
    fs = [*facts(8400, ShortTermInvestments=500, **NEE_FACTS), fact("WidgetsHeld", 500, taxonomy=EXT)]
    out = run([role(lines)], fs)
    assert (out.value, out.unknown) == (None, "unrecognized_line")                  # montant partiel jamais affiche
    lines = [*NEE_LINES, ("us-gaap:ShortTermInvestments", 1.0), ("ext:CorporateBonds", 1.0)]
    fs = [*facts(8400, ShortTermInvestments=500, **NEE_FACTS), fact("CorporateBonds", 500, taxonomy=EXT)]
    assert run([role(lines)], fs).unknown == "doubtful_line"


def test_doubtful_beats_unrecognized_and_zero_valued_unknown_lines_do_not_block():
    fs = [*facts(8400, **NEE_FACTS), fact("WidgetsHeld", 500, taxonomy=EXT), fact("MutualFundX", 500, taxonomy=EXT)]
    both = [*NEE_LINES, ("ext:WidgetsHeld", 1.0), ("ext:MutualFundX", 1.0)]
    assert run([role(both)], fs).unknown == "doubtful_line"
    fs = [*facts(7400, **NEE_FACTS), fact("WidgetsHeld", 0, taxonomy=EXT)]
    assert run([role([*NEE_LINES, ("ext:WidgetsHeld", 1.0)])], fs).method == "balance_structure_zero"


@pytest.mark.parametrize("name", ["ext:Billed", "ext:BillingsInExcess", "ext:UnbilledReceivables"])
def test_billed_and_billing_are_not_bills(name):
    fs = [*facts(7900, **NEE_FACTS), fact(name.partition(":")[2], 500, taxonomy=EXT)]
    out = run([role([*NEE_LINES, (name, 1.0)])], fs)
    assert out.unknown == "unrecognized_line" or out.method == "balance_structure_zero"
    assert out.unknown != "doubtful_line"


BIG = {CASH: 2_812_000_000, "InventoryNet": 2_420_000_000, "DerivativeAssetsCurrent": 997_000_000,
       "OtherAssetsCurrent": 1_171_000_000}


def test_inexact_sum_with_a_securities_doubtful_or_unrecognized_line_without_fact_is_unknown():
    for name in ("us-gaap:TradingSecurities", "ext:BankDeposits", "ext:WidgetsHeld"):
        lines = [*NEE_LINES, (name, 1.0)]
        out = run([role(lines)], facts(7_400_000_100, **BIG), cash=2_812_000_000.0)
        assert out.unknown == "line_without_fact", name
    exact = run([role([*NEE_LINES, ("us-gaap:TradingSecurities", 1.0)])], facts(7_400_000_000, **BIG), cash=2_812_000_000.0)
    assert (exact.value, exact.method) == (0.0, "balance_structure_zero")        # somme exacte : ligne a zero
    neutral = run([role([*NEE_LINES, ("us-gaap:PrepaidExpenseCurrent", 1.0)])], facts(7_400_000_100, **BIG),
                  cash=2_812_000_000.0)
    assert neutral.method == "balance_structure_zero"                            # ligne neutre sans fait : permis


def test_exact_sum_means_less_than_half_a_dollar():
    lines = [*NEE_LINES, ("us-gaap:TradingSecurities", 1.0)]
    assert run([role(lines)], facts(7_400_000_000.4, **BIG), cash=2_812_000_000.0).method == "balance_structure_zero"
    assert run([role(lines)], facts(7_400_000_000.6, **BIG), cash=2_812_000_000.0).unknown == "line_without_fact"


def _chain(depth):
    """Total -> s1 -> ... -> leaf : la ligne finale est a ``depth`` niveaux sous l'actif courant."""
    names = [TOTAL, *(f"ext:S{i}" for i in range(1, depth))]
    arcs = [Arc(a, b, 1.0, False) for a, b in zip(names, names[1:])] + [Arc(names[-1], f"us-gaap:{CASH}", 1.0, False)]
    return Role("r", tuple(arcs))


def test_structure_deeper_than_fifty_levels_is_unknown():
    fs = [fact("AssetsCurrent", 2812), fact(CASH, 2812)]
    assert run([_chain(50)], fs).method == "balance_structure_zero"
    assert run([_chain(51)], fs).unknown == "abnormal_structure"
    assert run([_chain(3000)], fs).unknown == "abnormal_structure"                    # pas de RecursionError


def test_structure_with_more_than_5000_opened_lines_is_unknown_without_exploding():
    def wide(n):
        return Role("r", tuple(Arc(TOTAL, f"ext:L{i}", 1.0, False) for i in range(n)))
    fs = [fact("AssetsCurrent", 0.0 + 1)]
    assert run([wide(5000)], fs).unknown != "abnormal_structure"
    assert run([wide(5001)], fs).unknown == "abnormal_structure"
    arcs = []
    for i in range(30):                                                              # 2**30 chemins sans limite
        a = TOTAL if i == 0 else f"ext:D{i}"
        arcs += [Arc(a, f"ext:D{i + 1}", 1.0, False)] * 2
    arcs.append(Arc("ext:D30", f"us-gaap:{CASH}", 1.0, False))
    assert run([Role("r", tuple(arcs))], [fact("AssetsCurrent", 2812), fact(CASH, 2812)]).unknown == "abnormal_structure"


def test_cash_tags_come_from_the_cash_chain_of_the_register():
    assert CASH in bs.CASH_TAGS and "Cash" in bs.CASH_TAGS


# listes du REGISTER (S11), recopiees a la main : un mot retire ou ajoute dans le code casse un test
S11_PREFIXES = ("Derivative AccountsReceivable AccountsNotes NotesReceivable NotesAndLoansReceivable LoansReceivable "
                "LoansAndLeasesReceivable FinancingReceivable NetInvestmentInLease CapitalLeases SalesTypeLease "
                "DirectFinancingLease").split()
S11_DOUBTFUL = ("Securit Invest Marketable Treasur Paper MoneyMarket Certificate Deposit Bond Fund Bill Obligation "
                "Placement Instrument Equit Debenture Loan Cash Financial Escrow Trust").split()
S11_NEUTRAL = ("Receivable Inventor Prepaid Prepayment OtherAssets OtherCurrentAssets Regulatory Derivative Derviative "
               "HeldForSale DisposalGroup DiscontinuedOperation Tax ContractWithCustomer ContractAsset Cost DueFrom "
               "Unbilled Supplies Materials Stockpile Deferred Advance Expense Fuel Merchandise FinishedGoods WorkInProc "
               "Incentive Allowances").split()


@pytest.mark.parametrize("word", S11_DOUBTFUL)
def test_each_doubtful_word_wins_over_a_recognized_one(word):
    assert bs.classify(f"ext:Xx{word}zzReceivable") == bs.classify(f"ext:Xx{word.lower()}zz") == "doubtful"


@pytest.mark.parametrize("word", S11_NEUTRAL)
def test_each_recognized_word_alone_is_neutral_in_any_case(word):
    assert bs.classify(f"ext:Xx{word}zz") == bs.classify(f"ext:Xx{word.upper()}zz") == "neutral"


@pytest.mark.parametrize("prefix", S11_PREFIXES)
def test_each_us_gaap_prefix_is_neutral_only_in_us_gaap_and_only_first(prefix):
    assert bs.classify(f"us-gaap:{prefix}zzBond") == "neutral"
    assert bs.classify(f"ext:{prefix}zzBond") == bs.classify(f"us-gaap:Xx{prefix}zzBond") == "doubtful"


def test_the_lists_hold_nothing_more_than_the_register():
    assert bs.NEUTRAL_PREFIXES == tuple(S11_PREFIXES)
    assert bs.RECOGNIZED.pattern.split("|") == S11_NEUTRAL
    assert bs.DOUBTFUL.pattern.replace("(?!ed|ing)", "").split("|") == S11_DOUBTFUL
    assert bs.classify("ext:Cash") == "doubtful" and bs.classify("us-gaap:Cash") == "neutral"
    assert bs.classify("ext:Zz") == "unrecognized"


# ------------------------------------------------------------------ revision S15 (REGISTER, apres l'ecart VSA de S13)
@pytest.mark.parametrize("name, kind", [
    ("us-gaap:RestrictedCash", "neutral"), ("us-gaap:RestrictedCashAndCashEquivalentsAtCarryingValue", "neutral"),
    ("ext:RestrictedCashAndCashEquivalentsU.S.LitigationEscrow", "neutral"),            # Visa
    ("ext:RestrictedcashCurrent", "neutral"),
    ("us-gaap:RestrictedInvestmentsCurrent", "doubtful"), ("us-gaap:RestrictedCashAndInvestmentsCurrent", "doubtful"),
    ("ext:RestrictedCashAndTermDeposits", "doubtful"), ("ext:RestrictedMarketableSecurities", "doubtful"),
    ("ext:RestrictedCashHeldInTrust", "doubtful"), ("ext:RestrictedEscrow", "doubtful"),
    ("ext:RestrictedReceivables", "neutral"), ("ext:RestrictedFoo", "unrecognized"),
    ("ext:UnrestrictedCash", "doubtful"), ("ext:NonRestrictedCash", "doubtful"), ("ext:RestrictedFundsHeldForClients", "neutral"),
])
def test_restricted_line_is_neutral_only_for_cash(name, kind):
    assert bs.classify(name) == kind


@pytest.mark.parametrize("securities", [{}, {"ShortTermInvestments": 100}])
def test_restricted_placement_gives_neither_a_zero_nor_an_amount(securities):
    """Tarena (VSA) 2021 : depots a terme sans restriction, tagues RestrictedInvestmentsCurrent."""
    lines = [*NEE_LINES, ("us-gaap:RestrictedInvestmentsCurrent", 1.0), *((f"us-gaap:{n}", 1.0) for n in securities)]
    fs = facts(7900 + sum(securities.values()), RestrictedInvestmentsCurrent=500, **securities, **NEE_FACTS)
    out = run([role(lines)], fs)
    assert (out.value, out.method, out.unknown) == (None, None, "doubtful_line")


# --- S18 (REGISTER 0.1.16) : avertissement sur un zero dont des titres peuvent se cacher dans une ligne "autres" ---
CAT_LINES = [(f"us-gaap:{CASH}", 1.0), ("us-gaap:InventoryNet", 1.0), ("us-gaap:PrepaidExpenseAndOtherAssetsCurrent", 1.0)]
CAT_FACTS = dict(**{CASH: 4000}, InventoryNet=3000, PrepaidExpenseAndOtherAssetsCurrent=3000)


def _note(extra, lines=CAT_LINES, base=CAT_FACTS, total=10_000):
    out = run([role(lines)], [*facts(total, **base), *extra], cash=4000.0)
    assert (out.value, out.method) == (0.0, "balance_structure_zero")
    return out.note


@pytest.mark.parametrize("value, flagged", [(300, True), (299, False), (-300, True), (1, False)])
def test_note_threshold_is_three_percent_of_current_assets_on_the_absolute_value(value, flagged):
    note = _note([fact("AvailableForSaleSecuritiesDebtSecurities", value)])
    assert note == ("possibly_in_other_lines" if flagged else None)


def test_note_is_absent_without_a_catch_all_line_with_a_nonzero_amount():
    lines = [(f"us-gaap:{CASH}", 1.0), ("us-gaap:InventoryNet", 1.0), ("us-gaap:AccountsReceivableNetCurrent", 1.0)]
    base = dict(**{CASH: 4000}, InventoryNet=3000, AccountsReceivableNetCurrent=3000)
    assert _note([fact("AvailableForSaleSecuritiesDebtSecurities", 900)], lines, base) is None
    zero_prepaid = dict(**{CASH: 4000}, InventoryNet=3000, AccountsReceivableNetCurrent=3000, PrepaidExpenseAndOtherAssetsCurrent=0)
    assert _note([fact("AvailableForSaleSecuritiesDebtSecurities", 900)], [*lines, CAT_LINES[2]], zero_prepaid) is None


@pytest.mark.parametrize("name", ["TradingSecurities", "MarketableSecurities", "ShortTermInvestmentsAtCost",
                                  "HeldToMaturitySecurities", "TimeDepositsAtCarryingValue",
                                  "AvailableForSaleDebtSecuritiesAmortizedCostBasis"])
def test_note_fires_on_each_family_of_the_proof_regex(name):
    assert _note([fact(name, 900)]) == "possibly_in_other_lines"


@pytest.mark.parametrize("name", ["DeferredTaxAssetsUnrealizedLossesOnAvailableforSaleSecuritiesGross",
                                  "AccumulatedOtherComprehensiveIncomeLossAvailableForSaleSecuritiesAdjustmentNetOfTax",
                                  "AvailableForSaleSecuritiesDebtSecuritiesNoncurrent",
                                  "AvailableForSaleSecuritiesDebtMaturitiesWithinOneYearFairValue",
                                  "AvailableForSaleSecuritiesGrossUnrealizedGain",
                                  "AvailableForSaleSecuritiesSupplementalExecutiveBenefitPlans",
                                  "RestrictedCashAndInvestmentsCurrent",
                                  "TotalAvailableForSaleSecuritiesEquitySecurities",
                                  "AvailableForSalePensionAssets"])
def test_note_ignores_names_that_are_not_a_current_placement(name):
    assert _note([fact(name, 900)]) is None


def test_note_ignores_dimensional_non_usd_other_date_period_and_zero_facts_but_not_extensions():
    other = date(2024, 12, 31)
    ignored = [fact("MarketableSecurities", 900, dims=(("axis", "m"),)), fact("MarketableSecurities", 900, unit="EUR"),
               fact("MarketableSecurities", 900, end=other), fact("MarketableSecurities", 0),
               fact("MarketableSecurities", 900, start=date(2025, 1, 1))]
    assert _note(ignored) is None
    assert _note([fact("TimeDepositsOther", 900, taxonomy=EXT)]) == "possibly_in_other_lines"


def test_note_is_only_for_the_zero_and_never_changes_the_value():
    lines = [*CAT_LINES, ("us-gaap:MarketableSecuritiesCurrent", 1.0)]
    out = run([role(lines)], [*facts(10_500, MarketableSecuritiesCurrent=500, **CAT_FACTS),
                              fact("AvailableForSaleSecuritiesDebtSecurities", 900)], cash=4000.0)
    assert (out.value, out.method, out.note) == (500.0, "balance_structure", None)
    plain = run([role(CAT_LINES)], facts(10_000, **CAT_FACTS), cash=4000.0)
    assert (plain.value, plain.method, plain.note) == (0.0, "balance_structure_zero", None)
    assert bs.Outcome(None, None).note is None


@pytest.mark.parametrize("name", ["MarketableSecuritiesUnrealized", "MarketableSecuritiesGross", "MarketableSecuritiesDeferredTax",
                                  "MarketableSecuritiesAllowance", "MarketableSecuritiesSupplemental",
                                  "MarketableSecuritiesBenefitPlan", "MarketableSecuritiesNoncurrent",
                                  "MarketableSecuritiesMaturities", "MarketableSecuritiesEquity"])
def test_each_exclusion_word_alone_silences_the_note(name):
    assert _note([fact(name, 900)]) is None


@pytest.mark.parametrize("name", ["MarketableSecuritiesDeferred", "MarketableSecuritiesAccumulatedOther"])
def test_deferred_and_accumulated_other_exclude_only_at_the_start_of_the_name(name):
    assert _note([fact(name, 900)]) == "possibly_in_other_lines"


@pytest.mark.parametrize("line", ["PrepaidExpenseCurrent", "PrepaymentsCurrent", "OtherAssetsMisc", "OtherCurrentAssets",
                                  "AdvancesToSuppliers"])
def test_each_catch_all_word_alone_makes_the_note_possible(line):
    lines = [(f"us-gaap:{CASH}", 1.0), ("us-gaap:InventoryNet", 1.0), (f"us-gaap:{line}", 1.0)]
    base = dict(**{CASH: 4000}, InventoryNet=3000, **{line: 3000})
    assert _note([fact("AvailableForSaleSecuritiesDebtSecurities", 900)], lines, base) == "possibly_in_other_lines"


def test_note_is_given_when_any_current_assets_role_has_a_catch_all_line():
    plain = [(f"us-gaap:{CASH}", 1.0), ("us-gaap:InventoryNet", 1.0), ("us-gaap:AccountsReceivableNetCurrent", 1.0)]
    base = dict(**{CASH: 4000}, InventoryNet=3000, AccountsReceivableNetCurrent=3000, PrepaidExpenseAndOtherAssetsCurrent=3000)
    out = run([role(plain), role(CAT_LINES, uri="http://x/role/Parenthetical")],
              [*facts(10_000, **base), fact("AvailableForSaleSecuritiesDebtSecurities", 900)], cash=4000.0)
    assert (out.value, out.method, out.note) == (0.0, "balance_structure_zero", "possibly_in_other_lines")
