"""Un seul lecteur a la fois par depot (0.1.31).

Les exercices sont corriges plusieurs a la fois (``pipeline``) et deux exercices peuvent lire le meme depot : le second
lecteur attend le premier, puis trouve ses fichiers en cache. Jamais deux telechargements du meme fichier. Un verrou
est propre a sa boucle asyncio et disparait avec son dernier utilisateur.
"""
from __future__ import annotations

import asyncio
import functools
from collections.abc import Awaitable, Callable
from typing import TypeVar
from weakref import WeakValueDictionary

T = TypeVar("T")
_locks: WeakValueDictionary[tuple[asyncio.AbstractEventLoop, int, str], asyncio.Lock] = WeakValueDictionary()


def one_reader(fetch: Callable[[int, str], Awaitable[T]]) -> Callable[[int, str], Awaitable[T]]:
    """``fetch(cik, accession)`` sous le verrou du depot. Non reentrant : une fonction decoree n'en appelle pas une autre."""
    @functools.wraps(fetch)
    async def locked(cik: int, accession: str) -> T:
        key = (asyncio.get_running_loop(), cik, accession)
        lock = _locks.get(key)
        if lock is None:
            lock = _locks[key] = asyncio.Lock()
        async with lock:
            return await fetch(cik, accession)
    return locked
