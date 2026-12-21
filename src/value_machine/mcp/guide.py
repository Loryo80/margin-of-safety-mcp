"""Guide des champs (outil ``vm_guide``, 0.1.27, REGISTER S36).

La specification des champs de ``vm_financials`` et ``vm_valuation`` vivait dans leurs descriptions
(16 198 et 15 269 caracteres pour une limite client de 16 384). Elle est servie ici, sujet par sujet,
mot pour mot (``CHAINS``, S36.2) ; les descriptions des deux outils ne gardent que les regles de lecture.
Aucun appel reseau, aucun identifiant.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated, Any

from mcp.server import MCPServer
from pydantic import Field

from value_machine.mcp import guide_text as _t
from value_machine.mcp.errors import tool_errors
from value_machine.mcp.params import invalid, read_only
from value_machine.mcp.serialize import compact_json

TopicName = Annotated[str | None, Field(
    description="Topic name, e.g. valuation.warnings. Omit it for the list of topics.")]


@dataclass(frozen=True)
class Topic:
    """Un sujet du guide ; ``tool`` : l'outil decrit, None pour un sujet general."""
    name: str
    title: str
    tool: str | None
    text: str


FIN, VAL = "vm_financials", "vm_valuation"

TOPICS: tuple[Topic, ...] = (
    Topic("start", "Start here: tools, reading rules, what is not served", None, _t.START),
    Topic("financials.overview", "vm_financials: years, formats, sections", FIN, _t.FINANCIALS_OVERVIEW),
    Topic("financials.rows", "Yearly rows: debt, revenue, cash and securities, shares, capex, null reasons",
          FIN, _t.FINANCIALS_ROWS),
    Topic("financials.warnings_and_history", "Warnings, financial families, history gaps, latest_10q",
          FIN, _t.FINANCIALS_WARNINGS_AND_HISTORY),
    Topic("financials.quarterly", "Quarterly block and trailing twelve months", FIN, _t.FINANCIALS_QUARTERLY),
    Topic("financials.capital_and_trends", "Dividends, buybacks, capital allocation, trends",
          FIN, _t.FINANCIALS_CAPITAL_AND_TRENDS),
    Topic("financials.scores", "Piotroski F, Altman Z'', Beneish M and their inputs", FIN, _t.FINANCIALS_SCORES),
    Topic("valuation.overview", "vm_valuation: what is computed, owner earnings formula, mixed revenue",
          VAL, _t.VALUATION_OVERVIEW),
    Topic("valuation.market_cap", "Market cap: Alpaca, price or market_cap; share and split checks",
          VAL, _t.VALUATION_MARKET_CAP),
    Topic("valuation.epv_and_owner_earnings", "EPV, owner earnings, 10-Q balance, ttm_check, margin_of_safety",
          VAL, _t.VALUATION_EPV_AND_OWNER_EARNINGS),
    Topic("valuation.warnings", "Warnings of vm_valuation, in order", VAL, _t.VALUATION_WARNINGS),
    Topic("valuation.graham_and_scores", "Graham ratios, latest_10q, capital return, Altman Z",
          VAL, _t.VALUATION_GRAHAM_AND_SCORES),
    Topic("screen", "vm_screen: F1 conditions and price figures over a list", "vm_screen", _t.SCREEN),
    Topic("company_sheet", "vm_company_sheet: kept annual sheets over a list", "vm_company_sheet", _t.COMPANY_SHEET),
    Topic("prefilter", "vm_prefilter: revenue volume pre-filter over a list", "vm_prefilter", _t.PREFILTER),
)

# Sujets d'un outil, dans l'ordre du texte d'origine (S36.2).
CHAINS: dict[str, tuple[str, ...]] = {
    tool: tuple(t.name for t in TOPICS if t.tool == tool) for tool in (FIN, VAL)}

_BY_NAME = {t.name: t for t in TOPICS}


def normalize(text: str) -> str:
    """Blancs et retours a la ligne ramenes a une espace."""
    return " ".join(text.split())


def chain_text(tool: str) -> str:
    """Texte complet d'un outil : ses sujets normalises, joints par une espace."""
    return " ".join(normalize(_BY_NAME[name].text) for name in CHAINS[tool])


def base_topic_text(name: str, edits: Mapping[str, Any]) -> str:
    """S37.8 : texte normalise d'un sujet, remplacements defaits (dans l'ordre inverse). Un ``new`` absent ou repete
    dans son sujet leve ``ValueError``."""
    text = normalize(_BY_NAME[name].text)
    for e in reversed([e for e in edits.get("replace", ()) if e["topic"] == name]):
        new, old = normalize(e["new"]), normalize(e["old"])
        if text.count(new) != 1:
            raise ValueError(f"{name}: replacement text found {text.count(new)} times, expected once")
        text = text.replace(new, old)
    return text


def base_chain_text(tool: str, edits: Mapping[str, Any]) -> str:
    """S37.8 : texte d'un outil, remplacements defaits, a comparer a la description 0.1.26.
    ``edits`` : ``{"replace": [{"topic", "old", "new"}]}`` ; blancs normalises."""
    return " ".join(base_topic_text(name, edits) for name in CHAINS[tool])


def find(raw: str | None) -> Topic | None:
    """Sujet demande ; None pour l'index (absent ou vide). Casse et blancs de bord ignores ;
    un nom inconnu leve ``INVALID_PARAMS`` avec la liste des noms."""
    key = (raw or "").strip().lower()
    if not key:
        return None
    topic = _BY_NAME.get(key)
    if topic is None:
        raise invalid(f"unknown topic {raw!r}. Topics: {', '.join(_BY_NAME)}.")
    return topic


def index_payload() -> dict[str, Any]:
    """Liste des sujets, dans l'ordre de lecture."""
    return {"topics": [{"name": t.name, "title": t.title, "tool": t.tool, "chars": len(t.text)} for t in TOPICS],
            "usage": "Call vm_guide with topic set to one of these names."}


def topic_payload(t: Topic) -> dict[str, Any]:
    """Un sujet et les autres sujets du meme outil (``related``, vide pour un sujet general)."""
    related = [n for n in CHAINS.get(t.tool or "", ()) if n != t.name]
    return {"topic": t.name, "title": t.title, "tool": t.tool, "chars": len(t.text), "text": t.text,
            "related": related}


def register_guide(server: MCPServer) -> None:
    """Outil ``vm_guide`` : la specification des champs, a la demande."""

    @server.tool(**read_only("Field guide", network=False))
    @tool_errors
    @compact_json
    async def vm_guide(topic: TopicName = None) -> dict[str, Any]:
        """Field-by-field specification of this server: how each figure of vm_financials and vm_valuation is built, what each *_method, null reason and warning means, and what is not served. No network call.
        topic: omit it for the list of topics; else one of start, financials.overview, financials.rows, financials.warnings_and_history, financials.quarterly, financials.capital_and_trends, financials.scores, valuation.overview, valuation.market_cap, valuation.epv_and_owner_earnings, valuation.warnings, valuation.graham_and_scores, screen, company_sheet, prefilter.
        Read start once, then the topic of the field you are about to interpret."""
        found = find(topic)
        return index_payload() if found is None else topic_payload(found)
