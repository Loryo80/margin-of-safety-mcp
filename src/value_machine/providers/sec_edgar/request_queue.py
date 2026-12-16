"""File unique des requetes SEC du processus (0.1.32, REGISTER S45.1).

Une requete part quand une place est libre (nombre de requetes ouvertes borne) ET que l'intervalle minimal depuis le depart
precedent est ecoule. La suivante est choisie a ce moment-la : d'abord les ``FIRST`` premieres requetes de chaque appel, puis
l'ordre d'arrivee des appels. Une requete faite hors de tout appel (commande ``vm``) compte comme un appel d'une requete : ordre d'arrivee.

Une lecture bornee en duree (``bounded``) ne compte pas le temps passe a attendre un tour ici : la reponse d'un appel ne depend pas des
autres appels en cours.
"""
from __future__ import annotations

import asyncio
import contextlib
import itertools
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TypeVar

FIRST = 10                      # requetes prioritaires de chaque appel (S45.1)
_arrivals = itertools.count()   # appels et requetes hors appel : un seul ordre d'arrivee

Rank = tuple[bool, int]         # (au-dela des premieres, arrivee) : le plus petit part d'abord
T = TypeVar("T")


@dataclass
class Call:
    """Un appel d'outil : son rang d'arrivee, ses requetes mises en file et ses requetes terminees (progression)."""
    order: int = field(default_factory=lambda: next(_arrivals))
    queued: int = 0
    completed: int = 0


_call: ContextVar[Call | None] = ContextVar("sec_call", default=None)


@contextlib.contextmanager
def call_scope() -> Iterator[Call]:
    """Identite d'un appel d'outil ; un appel deja ouvert est repris tel quel. Les taches filles en heritent."""
    current = _call.get()
    if current is not None:
        yield current
        return
    call = Call()
    token = _call.set(call)
    try:
        yield call
    finally:
        _call.reset(token)


def current() -> Call | None:
    return _call.get()


def rank() -> Rank:
    """Rang d'une nouvelle requete de l'appel en cours (garde pour ses nouveaux essais)."""
    call = _call.get()
    if call is None:
        return False, next(_arrivals)
    call.queued += 1
    return call.queued > FIRST, call.order


# ------------------------------------------------------------------ borne d'une lecture, hors attente dans la file

# Qui attend quoi : tache -> None (son tour dans la file) ou objet dont ``task`` est la tache attendue (lecture partagee, verrou de depot).
_waits: dict[asyncio.Task, object | None] = {}
_bounds: set[_Bound] = set()


def _queued(task: asyncio.Task | None) -> bool:
    """``task`` attend un tour dans la file : elle-meme, ou celle qu'elle attend (de proche en proche)."""
    while task in _waits:
        on = _waits[task]
        if on is None:
            return True
        task = on.task
    return False


def _changed() -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return                                    # coroutine fermee par le ramasse-miettes, hors de toute boucle
    for bound in _bounds:
        if bound.task.get_loop() is loop:
            bound.update()


@contextlib.contextmanager
def waiting_for(on: object | None = None) -> Iterator[None]:
    """La tache en cours attend ``on`` (``on.task`` : la tache qui fait le travail attendu) ; None : son tour dans la file."""
    task = asyncio.current_task()
    _waits[task] = on
    _changed()
    try:
        yield
    finally:
        del _waits[task]
        _changed()


@dataclass(eq=False)
class _Bound:
    task: asyncio.Task
    timeout: asyncio.Timeout
    left: float                                   # temps de lecture restant
    since: float | None = None                    # horloge en marche depuis ; None : arretee

    def update(self) -> None:
        if self.timeout.expired():
            return
        now = self.task.get_loop().time()
        if _queued(self.task):
            if self.since is not None:
                self.left, self.since = self.left - (now - self.since), None
                self.timeout.reschedule(None)
        elif self.since is None:
            self.since = now
            self.timeout.reschedule(now + self.left)


async def bounded(read: Awaitable[T], seconds: float) -> T:
    """``read``, coupee (``TimeoutError``) apres ``seconds`` de lecture. Ne compte pas le temps passe a attendre un tour dans la file
    (rythme, places, ordre des appels), pour ses requetes ou pour celles qu'elle attend (``waiting_for``) ; HTTP, nouveaux essais
    et leurs attentes comptent."""
    async with asyncio.timeout(None) as timeout:
        bound = _Bound(asyncio.current_task(), timeout, seconds)
        _bounds.add(bound)
        try:
            bound.update()
            return await read
        finally:
            _bounds.discard(bound)


@dataclass(eq=False)
class _Waiter:
    rank: Rank
    slot: bool                  # faux : nouvel essai d'une requete qui a deja sa place
    turn: asyncio.Future


class RequestQueue:
    """Propre a une boucle asyncio (le provider en cree une par boucle et transmet ``last_at``)."""

    def __init__(self, slots: int, interval: Callable[[], float], last_at: float = 0.0) -> None:
        self.free, self.interval, self.last_at = slots, interval, last_at
        self.waiting: list[_Waiter] = []              # ordre d'arrivee ; ``min`` garde le premier a rang egal
        self.granted: _Waiter | None = None           # choisi, pas encore reparti : un seul a la fois
        self._timer: asyncio.TimerHandle | None = None

    @contextlib.asynccontextmanager
    async def request(self) -> AsyncIterator[Rank]:
        """Une place, du premier depart a la fin de la requete ; rend son rang pour ``turn`` (nouveaux essais)."""
        mine = rank()
        await self.turn(mine, slot=True)
        try:
            yield mine
        finally:
            self.free += 1
            self._next()

    async def turn(self, mine: Rank, *, slot: bool = False) -> None:
        """Attend le depart. Annulee a n'importe quel moment, l'attente rend son tour et sa place."""
        me = _Waiter(mine, slot, asyncio.get_running_loop().create_future())
        self.waiting.append(me)
        self._next()
        try:
            with waiting_for():
                await me.turn
        except BaseException:
            if self.granted is me:
                self.granted = None
                self.free += slot
            else:
                self.waiting.remove(me)
            self._next()
            raise
        self.granted = None
        self.last_at = time.monotonic()               # depart reel, pas l'heure ou le tour a ete donne
        self._next()

    def _next(self) -> None:
        """Donne le tour suivant si c'est possible maintenant, sinon s'en remet au minuteur ou a la prochaine place rendue."""
        if self.granted is not None or (self.waiting and self.waiting[0].turn.get_loop().is_closed()):
            return                                    # boucle fermee : ses attentes sont jetees, rien a donner
        ready = [w for w in self.waiting if not w.turn.done() and (self.free > 0 or not w.slot)]
        if not ready:
            return
        wait = self.last_at + self.interval() - time.monotonic()
        if wait > 0:
            if self._timer is None:
                self._timer = asyncio.get_running_loop().call_later(wait, self._on_time)
            return
        best = min(ready, key=lambda w: w.rank)
        self.waiting.remove(best)
        self.free -= best.slot
        self.granted = best
        best.turn.set_result(None)

    def _on_time(self) -> None:
        self._timer = None
        self._next()
