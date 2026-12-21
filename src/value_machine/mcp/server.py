"""Serveur MCP ``margin-of-safety-mcp`` (stdio, lecture seule).

``build_server`` cree le serveur et enregistre les outils famille par famille (une fonction
``register_<famille>(server)`` par module d'outils). ``main`` est le point d'entree du script :
cache par defaut, journal sur stderr (stdout est reserve au protocole), transport stdio.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import date, timedelta
from typing import Any

from mcp.server import MCPServer

from value_machine import __version__, credentials
from value_machine.mcp import cachedir
from value_machine.mcp.errors import mask, tool_errors
from value_machine.mcp.guide import register_guide
from value_machine.mcp.params import read_only
from value_machine.mcp.progress import ProgressServer
from value_machine.mcp.prompts import register_prompts
from value_machine.mcp.serialize import compact_json
from value_machine.mcp.tools_batch import register_batch
from value_machine.mcp.tools_numbers import register_numbers
from value_machine.mcp.tools_screen import register_screen
from value_machine.mcp.tools_sources import register_sources
from value_machine.mcp.tools_text import register_text
from value_machine.providers.fred import service as fred_service
from value_machine.providers.fred.errors import FredError
from value_machine.providers.prices import alpaca
from value_machine.providers.sec_edgar import service as sec_service
from value_machine.providers.sec_edgar.errors import EdgarError
from value_machine.providers.sec_edgar.instance import cache_dir

PROG = "margin-of-safety-mcp"
SERVER_NAME = "margin-of-safety"
INSTRUCTIONS = (
    "Read-only research data on US-listed companies (SEC filings, FRED macro series, prices): "
    "it computes and quotes, makes no recommendation, rating or class, and the user judges; "
    "for a full company review, start from the buffett_review prompt and follow its order "
    "(numbers, then sources, then quoted text). "
    "Before interpreting a field, a null reason or a warning of vm_financials or vm_valuation, "
    "call vm_guide (without a topic it lists them; read topic start once)."
)
NOT_CONFIGURED = "not_configured"
ALPACA_PROBE_SYMBOL = "SPY"
ALPACA_PROBE_DAYS = 10

log = logging.getLogger("value_machine.mcp")


# ------------------------------------------------------------------ outils de base

async def _probe(run) -> dict[str, Any]:
    """Une sonde : ``{"ok": True, "detail": ...}`` ou l'echec masque, jamais une exception."""
    try:
        return {"ok": True, "detail": mask(await run())}
    except (EdgarError, FredError) as exc:
        return {"ok": False, "detail": mask(f"{exc.code.value}: {exc.message}")}
    except Exception as exc:  # noqa: BLE001 - une sonde rend son echec, elle ne casse pas l'outil
        return {"ok": False, "detail": mask(f"{type(exc).__name__}: {exc}")}


async def _sec_probe() -> str:
    # Le resultat complet porte l'identite declaree (SEC_USER_AGENT) : on ne garde que "probed".
    return str((await sec_service.selftest()).get("probed", "ok"))


async def _fred_probe() -> str:
    result = await fred_service.selftest()
    latest = result.get("latest") or {}
    return f"{result.get('probed', 'ok')} (DGS10 {latest.get('date')}: {latest.get('value')})"


async def _alpaca_probe() -> str:
    today = date.today()
    bars = await alpaca.fetch_bars(ALPACA_PROBE_SYMBOL, today - timedelta(days=ALPACA_PROBE_DAYS), today)
    return f"GET daily bars {ALPACA_PROBE_SYMBOL} over the last {ALPACA_PROBE_DAYS} days -> {len(bars)} bars"


def register_core(server: MCPServer) -> None:
    """Outils du serveur lui-meme : version et auto-test des sources."""

    @server.tool(**read_only("Server version and setup", network=False))
    @tool_errors
    @compact_json
    async def vm_version() -> dict[str, Any]:
        """Server version, which credentials are configured (yes/no, never a value), cache directory."""
        return {"version": __version__, "sources": credentials.configured(), "cache_dir": str(cache_dir())}

    @server.tool(**read_only("Test the data sources"))
    @tool_errors
    @compact_json
    async def vm_selftest() -> dict[str, Any]:
        """One live request per configured source (SEC, FRED, Alpaca); an unconfigured source is
        reported as not_configured without any request. FRED is always probed: without a key it
        uses its public keyless path, and the detail says which path answered."""
        have = credentials.configured()
        nc = {"ok": False, "detail": NOT_CONFIGURED}
        return {
            "sec": await _probe(_sec_probe) if have["SEC_USER_AGENT"] else nc,
            "fred": await _probe(_fred_probe),
            "alpaca": (await _probe(_alpaca_probe)
                       if have["ALPACA_API_KEY"] and have["ALPACA_SECRET_KEY"] else nc),
        }


# ------------------------------------------------------------------ assemblage

def build_server() -> MCPServer:
    """Serveur complet. Chaque famille d'outils s'enregistre ici, et seulement ici."""
    server = ProgressServer(SERVER_NAME, instructions=INSTRUCTIONS, version=__version__)
    register_core(server)
    register_guide(server)
    # Familles d'outils (taches suivantes) : une ligne register_<famille>(server) chacune.
    register_numbers(server)
    register_screen(server)
    register_batch(server)
    register_sources(server)
    register_text(server)
    register_prompts(server)
    return server


# Journaux tiers qui ecrivent l'URL complete de chaque requete (cle FRED en parametre) des INFO.
QUIET_LOGGERS = ("httpx", "httpcore")


class SecretMaskFilter(logging.Filter):
    """Filtre de handler : message (arguments formates compris), trace et pile passes par
    ``mask`` ; aucune valeur d'identifiant connue n'atteint le journal."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = mask(record.getMessage())
        record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = mask(record.exc_text)
        if record.stack_info:
            record.stack_info = mask(record.stack_info)
        return True


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="Read-only MCP server (stdio) for value-investing research data. No trading.",
    )
    parser.add_argument("--version", action="version", version=f"{PROG} {__version__}")
    parser.parse_args(argv)
    cachedir.apply_default()
    level = os.environ.get("VM_LOG_LEVEL", "WARNING").strip().upper()
    if not isinstance(logging.getLevelName(level), int):  # niveau inconnu -> defaut
        level = "WARNING"
    logging.basicConfig(
        stream=sys.stderr,
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, SecretMaskFilter) for f in handler.filters):
            handler.addFilter(SecretMaskFilter())
    build_server().run("stdio")


if __name__ == "__main__":
    main()
