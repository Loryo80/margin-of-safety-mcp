"""Derniers fichiers bruts d'un depot lus dans ce processus (``_pre.xml``, ``_lab.xml``, ``.xsd``).

Plusieurs lecteurs (structure de calcul dans un schema, etiquettes du cash-flow, presentation et etiquettes du bilan) lisent les memes fichiers
d'un meme depot l'un apres l'autre ; ils ne sont pas gardes sur disque (``store=False``). Cette memoire courte, en
processus seulement, evite de les telecharger deux ou trois fois. Un echec n'y est jamais garde.

Chaque appel (``scope``) a sa memoire, videe a sa fin : des appels paralleles ne se chassent pas leurs fichiers (0.1.32, REGISTER
S45.1). Un fichier absent de la sienne est d'abord cherche dans celles des autres appels ouverts (deux appels sur la meme societe
lisent les memes depots) ; il est alors garde dans la sienne, rien n'est retire chez l'autre. Hors de toute portee, une memoire
commune au processus.
"""
from __future__ import annotations

import contextlib
from collections import OrderedDict
from collections.abc import Iterator
from contextvars import ContextVar

from value_machine.providers.sec_edgar import provider

KEEP = 12                       # trois fichiers par depot, quatre exercices corriges a la fois (``pipeline.ROWS_AT_ONCE``)
Files = OrderedDict[tuple[str, str], str]
_recent: Files = OrderedDict()
_scoped: ContextVar[Files | None] = ContextVar("sec_raw_files", default=None)
_open: dict[int, Files] = {}    # memoires des appels en cours, par identite (deux memoires egales restent distinctes)


@contextlib.contextmanager
def scope() -> Iterator[Files]:
    """Memoire propre a un appel (ses taches filles en heritent) ; une portee deja ouverte est reprise telle quelle."""
    current = _scoped.get()
    if current is not None:
        yield current
        return
    files: Files = OrderedDict()
    token = _scoped.set(files)
    _open[id(files)] = files
    try:
        yield files
    finally:
        _scoped.reset(token)
        del _open[id(files)]
        files.clear()


async def fetch(folder: str, name: str) -> str:
    """Fichier ``name`` du dossier ``folder`` (lu par le provider s'il n'est pas parmi les derniers)."""
    key, scoped = (folder, name), _scoped.get()
    files = _recent if scoped is None else scoped
    if key in files:
        files.move_to_end(key)
        return files[key]
    other = next((o[key] for o in _open.values() if key in o), None) if scoped is not None else None
    text = other if other is not None else await provider.get_provider().fetch(
        f"{folder}/{name}", host="www", fresh_ttl=0, store=False)
    files[key] = text
    while len(files) > KEEP:
        files.popitem(last=False)
    return text


def clear() -> None:
    _recent.clear()
