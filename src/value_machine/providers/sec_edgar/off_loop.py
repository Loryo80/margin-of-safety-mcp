"""Analyse des gros fichiers d'un depot hors de la boucle asyncio (0.1.31).

Un XML de plusieurs Mo occupe la boucle des dixiemes de seconde : pendant ce temps aucune requete ne part et le rythme
SEC autorise (``provider._MIN_INTERVAL``) est perdu. Un seul fil : une seule analyse, donc un seul arbre XML en memoire, a
la fois. Les requetes restent toutes dans la boucle.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="filing-parse")


async def run(work: Callable[..., Any], *args: Any) -> Any:
    """Resultat (ou erreur) de ``work(*args)``, calcule dans l'unique fil d'analyse."""
    return await asyncio.get_running_loop().run_in_executor(_worker, work, *args)
