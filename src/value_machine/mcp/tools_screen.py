"""Outil ``vm_screen`` (S51.1) : les conditions F1 et les mesures de prix d'une liste de tickers.

Aucun second calcul : ``tools_numbers.valuation_payload`` (la reponse de ``vm_valuation``) et son rapport
comptable alimentent ``quant/screen.py``. Aucun verdict global, aucun classement.
"""
from __future__ import annotations

import asyncio
import time
from datetime import date
from typing import Annotated, Any

from mcp.server import MCPServer
from pydantic import Field

from value_machine import pipeline
from value_machine.mcp import tools_numbers as tn
from value_machine.mcp.errors import log, mask, payload_for, tool_errors
from value_machine.mcp.params import AsOf, as_of_date, invalid, read_only
from value_machine.mcp.serialize import compact_json, fit, to_jsonable
from value_machine.providers.sec_edgar import service
from value_machine.quant import screen

MAX_TICKERS = 10                  # cache vide : environ 12 s par societe (REGISTER S51.3)
AT_ONCE = 3                       # societes lues en meme temps ; le rythme des requetes reste celui du provider
BUDGET_S = 150.0                  # au-dela, les tickers non lus ou en cours de lecture sortent TIME_BUDGET (delai d'un client MCP)
clock = time.monotonic            # remplacable en test
NOTE = ("F1 thresholds are one lab's choices, shown for reading. In two backtests (H3, H4) numeric filters "
        "did not show that they rank future returns. No overall verdict is given.")
BUDGET_MESSAGE = ("Time budget of this call spent before this ticker was fully read; call vm_screen again with the "
                  "remaining tickers (what was read is cached).")


def _tickers(raw: list[str]) -> list[str]:
    """Majuscules, ``BRK.B`` -> ``BRK-B``, sans doublon, ordre alphabetique."""
    cleaned = [t.strip().upper().replace(".", "-") for t in raw]
    if not cleaned or not all(cleaned):
        raise invalid("tickers must be a non-empty list of ticker symbols.")
    unique = sorted(set(cleaned))
    if len(unique) > MAX_TICKERS:
        raise invalid(f"at most {MAX_TICKERS} tickers per call, got {len(unique)}.")
    return unique


async def _sic(ticker: str) -> str | None:
    try:
        return (await service.company_profile(ticker)).get("sic")
    except Exception as exc:  # noqa: BLE001 - le secteur devient inconnu, la ligne reste
        log.warning("SIC lookup failed for %s: %s: %s", ticker, type(exc).__name__, mask(str(exc)))
        return None


async def _row(ticker: str, t: date | None) -> dict[str, Any]:
    report, val = await tn.valuation_payload(ticker, t)
    sic = await _sic(report.ticker)          # apres le rapport : submissions deja en cache
    financial = report.family is not None or (str(sic or "").isdigit() and int(sic) in screen.FINANCIAL_SIC)
    cagr = tn.trends_payload(report.rows, report.buffett)["revenue_cagr"]
    conditions = screen.conditions(
        sic=sic, financial=financial,
        market_cap=val["market_cap"], market_cap_reason=val["market_cap_reason"],
        net_incomes=[r["net_income"] for r in report.rows],
        roic_median=report.buffett.roic_total.median, roic_years=report.buffett.roic_total.n,
        oe0=val["oe0"]["value"], oe0_reason=val["oe0"]["reason"],
        flags={f.name: f for f in report.flags.flags})
    warnings = list(val["warnings"])
    if pipeline.history_gaps(report.rows):
        warnings.append("fiscal_year_gap")
    return {
        "ticker": ticker, "name": report.name, "sic": sic,
        "conditions": to_jsonable(conditions),
        "price": {
            "market_cap": val["market_cap"], "market_cap_reason": val["market_cap_reason"],
            "margin_of_safety": val["margin_of_safety"], "margin_of_safety_reason": val["margin_of_safety_reason"],
            "oe_yield": val["oe_yield"]["value"], "oe_yield_reason": val["oe_yield"]["reason"],
            "rf": val["rf"],
            "implied_growth": val["implied_growth"]["value"], "implied_growth_reason": val["implied_growth"]["reason"],
            "revenue_cagr": cagr["value"], "revenue_cagr_reason": cagr["reason"],
        },
        "warnings": list(dict.fromkeys(warnings)),
    }


def register_screen(server: MCPServer) -> None:
    """Outil vm_screen."""

    @server.tool(**read_only("F1 conditions over a list"))
    @tool_errors
    @compact_json
    async def vm_screen(
            tickers: Annotated[list[str], Field(
                description=f"1 to {MAX_TICKERS} US-listed tickers, e.g. [\"MSFT\", \"KO\"].")],
            as_of: AsOf = None,
    ) -> dict[str, Any]:
        """For a list of US-listed issuers, the eight F1 elimination conditions one by one and the price figures, in one short row per company, alphabetical.
        Conditions: F1.1 SIC outside 6000-6799; F1.2 market cap >= 300 M USD; F1.3 net income > 0 in 9 of 10 known years; F1.4 median ROIC >= 0.10; F1.5 owner earnings > 0; F1.6 debt payback, F1.7 net dilution, F1.8 EBIT continuity flags clear.
        result is true, false or null (unknown, with reason): unknown is never false. No overall verdict, count or ranking: the user judges. price holds figures only, with no threshold.
        Figures are those of vm_financials and vm_valuation; call them for the detail, and vm_guide topic screen before interpreting. A row with error TIME_BUDGET: call again with those tickers.
        No recommendation."""
        names, t = _tickers(tickers), as_of_date(as_of)
        start, gate = clock(), asyncio.Semaphore(AT_ONCE)

        async def one(ticker: str) -> dict[str, Any]:
            async with gate:
                late = {"ticker": ticker, "error": {"code": "TIME_BUDGET", "message": BUDGET_MESSAGE, "retryable": True}}
                left = BUDGET_S - (clock() - start)
                if left <= 0:
                    return late
                try:
                    async with asyncio.timeout(left) as limit:      # une lecture bloquee ne fait pas perdre les autres lignes
                        return await _row(ticker, t)
                except Exception as exc:  # noqa: BLE001 - un ticker en erreur ne fait pas tomber la liste
                    if limit.expired():
                        return late
                    error = payload_for(exc)["error"]
                    return {"ticker": ticker, "error": {**error, "message": mask(str(error.get("message", "")))}}

        async with asyncio.TaskGroup() as group:          # appel annule : aucune lecture ne continue derriere
            tasks = [group.create_task(one(ticker)) for ticker in names]
        rows = [task.result() for task in tasks]
        return fit({"filters": screen.FILTERS, "as_of": (t or date.today()).isoformat(), "note": NOTE,
                    "rows": rows, "disclaimer": tn.DISCLAIMER}, hint="ask for fewer tickers.")
