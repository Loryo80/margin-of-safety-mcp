"""Notifications de progression d'un appel d'outil (0.1.32, REGISTER S45.1).

Envoyees seulement si le client a donne un jeton de progression. La valeur est le nombre de requetes SEC terminees de l'appel ; quand
rien n'avance, un battement ajoute une fraction (< 1) : la valeur croit toujours strictement. Le total est inconnu, donc
absent. Une panne d'envoi arrete les notifications, jamais l'outil ; la tache d'envoi finit avec l'appel.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Iterator
from contextvars import ContextVar
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver import Context

from value_machine.providers.sec_edgar.request_queue import Call

EVERY_S = 2.0                   # une notification au plus par periode
HEARTBEAT_S = 10.0              # sans requete terminee depuis la derniere notification
TASK_NAME = "mcp-progress"

log = logging.getLogger("value_machine.mcp")
_context: ContextVar[Context | None] = ContextVar("mcp_tool_context", default=None)


class ProgressServer(MCPServer):
    """``MCPServer`` qui garde le contexte de l'appel pour ``tool_errors`` : aucun parametre de plus dans les outils."""

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Context | None = None) -> Any:
        with tool_context(context):
            return await super().call_tool(name, arguments, context)


@contextlib.contextmanager
def tool_context(context: Context | None) -> Iterator[None]:
    token = _context.set(context)
    try:
        yield
    finally:
        _context.reset(token)


def _requested() -> Context | None:
    """Contexte de l'appel en cours si le client a demande la progression, sinon None."""
    context = _context.get()
    try:
        meta = context.request_context.meta if context is not None else None
    except ValueError:                                # contexte sans requete (appel direct du serveur)
        return None
    return context if meta and meta.get("progress_token") is not None else None


async def _report(context: Context, call: Call) -> None:
    loop = asyncio.get_running_loop()
    sent, sent_at, beats = -1, loop.time(), 0         # -1 : la premiere periode envoie toujours
    try:
        while True:
            await asyncio.sleep(EVERY_S)
            done = call.completed
            if done == sent:
                if loop.time() - sent_at < HEARTBEAT_S:
                    continue
                beats += 1
                value, message = done + beats / (beats + 1), f"Still working: {done} SEC requests completed"
            else:
                beats, value, message = 0, float(done), f"{done} SEC requests completed"
            await context.report_progress(value, None, message)
            sent, sent_at = done, loop.time()
    except Exception as exc:  # noqa: BLE001 - un avis perdu ne change rien a la reponse
        log.debug("progress notifications stopped: %s", type(exc).__name__)


@contextlib.asynccontextmanager
async def reporting(call: Call) -> AsyncIterator[None]:
    """Notifications pendant le bloc ; la tache est annulee et terminee a la sortie."""
    context = _requested()
    if context is None:
        yield
        return
    task = asyncio.create_task(_report(context, call), name=TASK_NAME)
    try:
        yield
    finally:
        task.cancel()
        await asyncio.wait({task})
