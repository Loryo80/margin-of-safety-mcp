"""Outil ``vm_guide`` (0.1.27, REGISTER S36) : le texte des descriptions 0.1.26 deplace mot pour mot,
l'index, les sujets, les descriptions courtes et leurs plafonds."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from mcp import Client
from mcp_helpers import call, err_payload

from value_machine.mcp import guide
from value_machine.mcp.server import build_server

FROZEN = json.loads((Path(__file__).parent / "fixtures" / "mcp_descriptions_0_1_26.json").read_text(encoding="utf-8"))
TOPIC_NAMES = ["start",
               "financials.overview", "financials.rows", "financials.warnings_and_history",
               "financials.quarterly", "financials.capital_and_trends", "financials.scores",
               "valuation.overview", "valuation.market_cap", "valuation.epv_and_owner_earnings",
               "valuation.warnings", "valuation.graham_and_scores"]


@pytest.mark.parametrize("tool", ["vm_financials", "vm_valuation"])
def test_guide_chain_is_the_0126_description_word_for_word(tool):
    """S36.2 : les sujets d'un outil, bout a bout, redonnent la description 0.1.26."""
    assert guide.chain_text(tool) == guide.normalize(FROZEN[tool])


def test_topics_are_named_ordered_and_bounded():
    assert [t.name for t in guide.TOPICS] == TOPIC_NAMES
    assert all(0 < len(t.text) <= 9_000 for t in guide.TOPICS)                 # S36.3
    assert all(t.title and len(t.title) <= 80 for t in guide.TOPICS)
    assert guide.CHAINS == {"vm_financials": tuple(TOPIC_NAMES[1:7]), "vm_valuation": tuple(TOPIC_NAMES[7:])}


# ------------------------------------------------------------------ l'outil vm_guide

async def test_guide_without_topic_lists_every_topic():
    s = (await call("vm_guide", {})).structured_content
    assert [t["name"] for t in s["topics"]] == TOPIC_NAMES
    assert all(t["chars"] == len(guide.TOPICS[i].text) for i, t in enumerate(s["topics"]))
    assert s["topics"][0]["tool"] is None and s["topics"][1]["tool"] == "vm_financials"


@pytest.mark.parametrize("raw", [None, "", "   "])
async def test_guide_empty_topic_is_the_index(raw):
    assert "topics" in (await call("vm_guide", {"topic": raw})).structured_content


@pytest.mark.parametrize("raw", ["valuation.warnings", " Valuation.Warnings "])
async def test_guide_topic_is_found_whatever_the_case(raw):
    s = (await call("vm_guide", {"topic": raw})).structured_content
    assert s["topic"] == "valuation.warnings" and "epv_10q_gap" in s["text"]
    assert s["chars"] == len(s["text"]) and s["tool"] == "vm_valuation"
    assert s["related"] == ["valuation.overview", "valuation.market_cap",
                            "valuation.epv_and_owner_earnings", "valuation.graham_and_scores"]


async def test_guide_unknown_topic_names_the_topics():
    r = await call("vm_guide", {"topic": "valuation.dcf"})
    e = err_payload(r)["error"]
    assert r.is_error and e["code"] == "INVALID_PARAMS" and "financials.rows" in e["message"]


async def test_guide_needs_no_credential(monkeypatch):
    for n in ("SEC_USER_AGENT", "FRED_API_KEY", "ALPACA_API_KEY", "ALPACA_SECRET_KEY"):
        monkeypatch.delenv(n, raising=False)
    s = (await call("vm_guide", {"topic": "start"})).structured_content
    assert s["tool"] is None and s["related"] == [] and "no lookup by issuer" in s["text"]


async def description(tool: str) -> str:
    async with Client(build_server()) as c:
        return next(t.description for t in (await c.list_tools()).tools if t.name == tool)


async def test_guide_description_is_short_and_lists_the_topics():
    d = await description("vm_guide")
    assert len(d) <= 700 and all(name in d for name in TOPIC_NAMES)            # S36.3


# ------------------------------------------------------------------ descriptions courtes (S36.3)

@pytest.mark.parametrize("tool", ["vm_financials", "vm_valuation"])
async def test_short_descriptions_fit_the_frozen_ceiling(tool):
    assert len(await description(tool)) <= 3_000


async def test_short_descriptions_keep_the_reading_rules():
    """Un modele qui n'appelle jamais vm_guide lit quand meme les regles critiques."""
    fin, val = await description("vm_financials"), await description("vm_valuation")
    for d in (fin, val):
        assert "null with a reason, never 0" in d and "vm_guide" in d and "No recommendation" in d
    assert "-6.66 means market cap is 7.66 times EPV equity" in val
    assert "LAST FISCAL YEAR" in val and "epv_latest_10q_balance" in val and "growth_capex_excluded" in val
    assert "family_not_validated" in fin and "unaudited" in fin
    for tool, d in (("vm_financials", fin), ("vm_valuation", val)):
        assert [n for n in guide.CHAINS[tool][1:] if n not in d] == []


async def test_instructions_point_to_the_guide():
    assert "vm_guide" in build_server().instructions


async def test_buffett_review_prompt_starts_with_the_guide():
    from value_machine.mcp.prompts import BUFFETT_REVIEW
    assert BUFFETT_REVIEW.index("0. vm_guide") < BUFFETT_REVIEW.index("1. vm_company")


# ------------------------------------------------------------------ revue finale 0.1.27 : phrases fausses corrigees

async def test_start_names_exactly_the_tools_that_take_as_of():
    """START disait "as_of makes any analysis point in time" : quatre outils n'ont pas ce parametre."""
    async with Client(build_server()) as c:
        tools = (await c.list_tools()).tools
    line = next(ln for ln in guide.TOPICS[0].text.splitlines() if ln.startswith("- as_of"))
    named, rest = line.split("The other tools")
    with_as_of = {t.name for t in tools if "as_of" in t.input_schema.get("properties", {})}
    assert with_as_of and {t.name for t in tools if t.name in named} == with_as_of
    assert "any analysis" not in line and "no as_of" in rest


async def test_short_valuation_description_is_true_for_financial_issuers():
    """Reference gelee : BXP et RYAN ont un oe0 chiffre, margin_of_safety_reason vaut missing_epv,
    graham et capital_return sont rendus. La description courte disait le contraire."""
    val = await description("vm_valuation")
    assert "epv, oe0 and margin_of_safety are null" not in val and "price ratios only" not in val
    assert "margin_of_safety is null (missing_epv)" in val and "oe0, when null," in val
    assert "graham and capital_return are still returned" in val


async def test_short_valuation_description_ties_the_oe0_warning_to_twelve_months():
    """oe0_above_fcf_after_sbc compare oe0 au flux des douze derniers mois (ttm_check), pas a celui de l'exercice."""
    val = await description("vm_valuation")
    assert "oe0_above_fcf_after_sbc (oe0 against ttm_check.fcf_after_sbc_ttm" in val
