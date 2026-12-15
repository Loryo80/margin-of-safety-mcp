"""M-score de Beneish (REGISTER "Serveur MCP 0.1.9") dans le bloc scores de vm_financials, de bout
en bout, hors reseau.

Emetteurs reels charges par la fabrique issuer_offline : msft_companyfacts.json.gz,
msft_filings.json, nvda_companyfacts.json.gz, nvda_filings.json, keys_companyfacts.json.gz,
keys_filings.json, jpm_companyfacts.json.gz, jpm_filings.json (SIC 6021 lu dans ce fichier :
emetteur financier) ; GOOGL par la fixture googl_offline : googl_companyfacts.json.gz. Les valeurs
MSFT epinglees sont recalculees a la main depuis les faits annuels us-gaap bruts de
msft_companyfacts.json.gz (premier depot 10-K de chaque exercice), sans passer par le module des
scores.
"""
from datetime import date

import pytest
from mcp_helpers import call

from value_machine.mcp.serialize import MAX_RESPONSE_CHARS, json_text
from value_machine.mcp.tools_numbers import BLOCKS
from value_machine.providers.fred import service as fred

INDICES = ("dsri", "gmi", "aqi", "sgi", "depi", "sgai", "lvgi", "tata")
BENEISH_KEYS = {"score", "reason", "components_known", "indices"}
INDEX_KEYS = {"value", "reason", "current", "prior"}
TATA_KEYS = {"value", "reason"}
BENEISH_FIELDS = ("receivables", "ppe_net", "depreciation", "sga")
SERVICE_FIELDS = ("depreciation_and_amortization", "selling_marketing", "general_admin")
# Mots de classement interdits (REGISTER 0.1.8 point 9, 0.1.9 en tete)
JUDGEMENT_WORDS = ("zone", "safe", "grey", "gray", "distress", "strong", "weak", "good", "bad",
                   "buy", "sell", "healthy", "risky", "bankrupt", "pass", "fail", "manipulat",
                   "flag", "fraud", "likely", "suspect")

# ---------------------------------------------------------------- MSFT FY2026, calcul a la main
# Faits bruts (USD, millions), premier 10-K de chaque exercice :
#   FY2025 (10-K 0000950170-25-100235) : AccountsReceivableNetCurrent 69 905 ;
#     PropertyPlantAndEquipmentNet 204 966 ; Depreciation 22 000 ;
#     SellingGeneralAndAdministrativeExpense absente -> SellingAndMarketingExpense 25 654
#     + GeneralAndAdministrativeExpense 7 223 = 32 877 (meme depot) ;
#     RevenueFromContractWithCustomerExcludingAssessedTax 281 724 ; GrossProfit 193 893 ;
#     AssetsCurrent 191 131 ; Assets 619 003 ; LiabilitiesCurrent 141 218 ;
#     dette = LongTermDebtNoncurrent 40 152 + LongTermDebtCurrent 2 999
#             + FinanceLeaseLiability 46 172 + CommercialPaper 0 = 89 323.
#   FY2026 (10-K 0001193125-26-323660) : AccountsReceivableNetCurrent 80 876 ;
#     PropertyPlantAndEquipmentNet 313 076 ; Depreciation 34 300 ;
#     SellingAndMarketingExpense 26 710 + GeneralAndAdministrativeExpense 7 956 = 34 666 ;
#     CA 331 839 ; GrossProfit 225 465 ; AssetsCurrent 207 710 ; Assets 758 376 ;
#     LiabilitiesCurrent 168 825 ; NetIncomeLoss 133 749 ;
#     NetCashProvidedByUsedInOperatingActivities 182 935 ;
#     dette = 31 067 + 9 227 + 66 594 (+ papier commercial non tague : 0) = 106 888.
# Indices (t = FY2026, t-1 = FY2025) :
#   dsri = (80 876 / 331 839) / (69 905 / 281 724) = 0.243721 / 0.248133 = 0.982218
#   gmi  = (193 893 / 281 724) / (225 465 / 331 839) = 0.688237 / 0.679441 = 1.012947
#   aqi  = [1 - (207 710 + 313 076) / 758 376] / [1 - (191 131 + 204 966) / 619 003]
#        = 0.313288 / 0.360105 = 0.869991
#   sgi  = 331 839 / 281 724 = 1.177887
#   depi = [22 000 / (22 000 + 204 966)] / [34 300 / (34 300 + 313 076)]
#        = 0.096931 / 0.098740 = 0.981675
#   sgai = (34 666 / 331 839) / (32 877 / 281 724) = 0.104466 / 0.116699 = 0.895175
#   lvgi = [(168 825 + 106 888) / 758 376] / [(141 218 + 89 323) / 619 003]
#        = 0.363557 / 0.372439 = 0.976152
#   tata = (133 749 - 182 935) / 758 376 = -0.064857
#   M = -4.84 + 0.920 x 0.982218 + 0.528 x 1.012947 + 0.404 x 0.869991 + 0.892 x 1.177887
#       + 0.115 x 0.981675 - 0.172 x 0.895175 + 4.679 x (-0.064857) - 0.327 x 0.976152
#     = -2.663117
MSFT_END = "2026-06-30"
MSFT_RATIOS_2026 = {  # (current = ratio de t, prior = ratio de t-1)
    "dsri": (80_876 / 331_839, 69_905 / 281_724),
    "gmi": (225_465 / 331_839, 193_893 / 281_724),
    "aqi": (1 - (207_710 + 313_076) / 758_376, 1 - (191_131 + 204_966) / 619_003),
    "sgi": (331_839e6, 281_724e6),
    "depi": (34_300 / (34_300 + 313_076), 22_000 / (22_000 + 204_966)),
    "sgai": ((26_710 + 7_956) / 331_839, (25_654 + 7_223) / 281_724),
    "lvgi": ((168_825 + 106_888) / 758_376, (141_218 + 89_323) / 619_003),
}
MSFT_INDICES_2026 = {"dsri": 0.982218, "gmi": 1.012947, "aqi": 0.869991, "sgi": 1.177887,
                     "depi": 0.981675, "sgai": 0.895175, "lvgi": 0.976152, "tata": -0.064857}
MSFT_M_2026 = -2.663117
MSFT_FIELDS_2026 = {"receivables": 80_876e6, "ppe_net": 313_076e6, "depreciation": 34_300e6,
                    "sga": 34_666e6}


@pytest.fixture(autouse=True)
def dgs10(monkeypatch):
    async def obs(series, t):
        return (4.0, date(2026, 1, 2))
    monkeypatch.setattr(fred, "observation_before", obs)


async def _tool(name, args):
    """Ces tests verifient le bloc ``scores`` complet : tous les blocs sont demandes, donc le detail
    (0.1.14 : la reponse par defaut n'en donne qu'un resume, voir test_mcp_sections.py)."""
    if name == "vm_financials":
        args = {**args, "sections": list(BLOCKS)}
    r = await call(name, args)
    assert not r.is_error, r.content[0].text
    s = dict(r.structured_content)
    assert s.pop("sections_omitted", []) == []
    return s


def _year(scores, end):
    return next(y for y in scores["years"] if y["fiscal_year_end"] == end)


def _row(rows, end):
    return next(r for r in rows if r["fiscal_year_end"] == end)


# ------------------------------------------------------------------ MSFT (SG&A par repli)

async def test_msft_pinned_beneish(issuer_offline):
    issuer_offline("MSFT")
    c = await _tool("vm_financials", {"ticker": "MSFT"})
    s = c["scores"]
    assert s["beneish_reference"] == -1.78
    b = _year(s, MSFT_END)["beneish"]
    assert b["reason"] is None and b["components_known"] == 8
    assert tuple(b["indices"]) == INDICES
    for k in INDICES:
        assert b["indices"][k]["reason"] is None, k
        assert b["indices"][k]["value"] == pytest.approx(MSFT_INDICES_2026[k], abs=1e-6), k
    for k, (cur, prior) in MSFT_RATIOS_2026.items():
        assert (b["indices"][k]["current"], b["indices"][k]["prior"]) == pytest.approx((cur, prior)), k
    assert set(b["indices"]["tata"]) == TATA_KEYS
    assert b["score"] == pytest.approx(MSFT_M_2026, abs=1e-6)
    d = await _tool("vm_financials", {"ticker": "MSFT", "response_format": "detailed"})
    assert d["scores"] == s
    row = _row(d["rows"], MSFT_END)
    assert row["sga_method"] == "selling_plus_ga" and row["depreciation_method"] == "depreciation"
    assert row["receivables_method"] == "accounts_receivable"
    assert {k: row["values"][k] for k in BENEISH_FIELDS} == MSFT_FIELDS_2026
    assert all(row[f"{k}_reason"] is None for k in BENEISH_FIELDS)


async def test_msft_existing_scores_unchanged(issuer_offline):
    issuer_offline("MSFT")
    y = _year((await _tool("vm_financials", {"ticker": "MSFT"}))["scores"], MSFT_END)
    assert y["piotroski"]["score"] == 6
    assert y["altman_z2"]["score"] == pytest.approx(4.593026, abs=1e-6)


async def test_first_displayed_year_uses_history(issuer_offline):
    issuer_offline("MSFT")
    s = (await _tool("vm_financials", {"ticker": "MSFT"}))["scores"]
    first = s["years"][0]
    assert first["fiscal_year_end"] == "2017-06-30"
    b = first["beneish"]
    # t-1 (FY2016) vient de l'historique, hors fenetre affichee
    assert all(b["indices"][k]["prior"] is not None for k in INDICES if k != "tata")
    assert b["components_known"] == 8 and b["score"] is not None and b["reason"] is None


# ------------------------------------------------------------------ GOOGL (depreciation absente)

async def test_googl_before_2021_depi_missing(googl_offline):
    end = "2020-12-31"
    c = await _tool("vm_financials", {"ticker": "GOOGL"})
    b = _year(c["scores"], end)["beneish"]
    depi = b["indices"]["depi"]
    assert depi["value"] is None and depi["reason"] == "missing_input"
    assert all(b["indices"][k]["value"] is not None for k in INDICES if k != "depi")
    assert b["score"] is None and b["reason"] == "incomplete_components"
    assert b["components_known"] == 7
    d = await _tool("vm_financials", {"ticker": "GOOGL", "response_format": "detailed"})
    row = _row(d["rows"], end)
    assert row["values"]["depreciation"] is None and row["depreciation_reason"] == "not_reported"
    assert row["depreciation_method"] is None


# ------------------------------------------------------------------ JPM (emetteur financier)

async def test_jpm_financial_issuer_has_no_beneish(issuer_offline):
    issuer_offline("JPM")
    for fmt in ("concise", "detailed"):
        s = (await _tool("vm_financials", {"ticker": "JPM", "as_of": "2026-11-20",
                                            "response_format": fmt}))["scores"]
        assert s["reason"] == "financial_issuer" and s["years"] == []
        assert s["beneish_reference"] == -1.78


# ------------------------------------------------------------------ point in time

async def test_as_of_beneish_uses_only_known_filings(issuer_offline):
    issuer_offline("NVDA")
    as_of = "2020-06-30"
    c = await _tool("vm_financials", {"ticker": "NVDA", "as_of": as_of})
    ends = [y["fiscal_year_end"] for y in c["scores"]["years"]]
    assert ends == [r["fiscal_year_end"] for r in c["rows"]] and max(ends) <= as_of
    assert all("beneish" in y for y in c["scores"]["years"])
    d = await _tool("vm_financials", {"ticker": "NVDA", "as_of": as_of, "response_format": "detailed"})
    assert d["scores"] == c["scores"]
    for r in d["rows"]:
        for name in BENEISH_FIELDS:
            src = r["sources"].get(name)
            assert src is None or src["filed"] <= as_of, (r["fiscal_year_end"], name)


# ------------------------------------------------------------------ forme

@pytest.mark.parametrize("ticker", ["MSFT", "NVDA", "KEYS"])
async def test_block_shape_and_rows(ticker, issuer_offline):
    issuer_offline(ticker)
    c = await _tool("vm_financials", {"ticker": ticker})
    d = await _tool("vm_financials", {"ticker": ticker, "response_format": "detailed"})
    assert c["scores"] == d["scores"]
    keys = list(c["scores"])   # reperes en tete du bloc, avant reason et years
    assert keys.index("beneish_reference") < keys.index("reason") < keys.index("years")
    for y in c["scores"]["years"]:
        b = y["beneish"]
        assert set(b) == BENEISH_KEYS and tuple(b["indices"]) == INDICES
        for k in INDICES:
            assert set(b["indices"][k]) == (TATA_KEYS if k == "tata" else INDEX_KEYS)
        # jamais de score partiel ; jamais d'indice remplace par 1
        known = sum(b["indices"][k]["value"] is not None for k in INDICES)
        assert b["components_known"] == known
        assert (b["score"] is None) == (known < 8)
        assert (b["reason"] == "incomplete_components") == (known < 8)
    for r in c["rows"]:
        assert not set(r) & {*BENEISH_FIELDS, *SERVICE_FIELDS, "depreciation_method", "sga_method", "receivables_method",
                             *(f"{k}_reason" for k in BENEISH_FIELDS)}
    for r in d["rows"]:
        assert set(BENEISH_FIELDS) <= set(r["values"])
        assert not set(SERVICE_FIELDS) & (set(r["values"]) | set(r["sources"]) | set(r["conflicts"]))
        assert {"depreciation_method", "sga_method", "receivables_method", *(f"{k}_reason" for k in BENEISH_FIELDS)} <= set(r)
        for k in BENEISH_FIELDS:
            assert (r[f"{k}_reason"] is None) == (r["values"][k] is not None), (r["fiscal_year_end"], k)


async def test_no_judgement_words_in_beneish(issuer_offline):
    issuer_offline("MSFT")
    s = (await _tool("vm_financials", {"ticker": "MSFT"}))["scores"]
    words = ["beneish_reference"]
    for y in s["years"]:
        b = y["beneish"]
        words += [*b, str(b["reason"]), *b["indices"]]
        for ix in b["indices"].values():
            words += [*ix, str(ix["reason"])]
    text = " ".join(words).lower()
    assert not [w for w in JUDGEMENT_WORDS if w in text]


@pytest.mark.parametrize("fmt", ["concise", "detailed"])
@pytest.mark.parametrize("ticker", ["MSFT", "NVDA", "KEYS"])
async def test_fifteen_years_fit_with_beneish(ticker, fmt, issuer_offline):
    issuer_offline(ticker)
    s = await _tool("vm_financials", {"ticker": ticker, "years": 15, "response_format": fmt})
    assert "truncated" not in s and len(json_text(s)) < MAX_RESPONSE_CHARS      # la mesure de fit
    assert len(s["scores"]["years"]) == len(s["rows"])
    assert all("current" in y["beneish"]["indices"]["dsri"] for y in s["scores"]["years"])
