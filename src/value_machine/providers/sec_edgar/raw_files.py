"""Derniers fichiers bruts d'un depot lus dans ce processus (``_pre.xml``, ``_lab.xml``, ``.xsd``).

Plusieurs lecteurs (structure de calcul dans un schema, etiquettes du cash-flow, presentation et etiquettes du bilan) lisent les memes fichiers
d'un meme depot l'un apres l'autre ; ils ne sont pas gardes sur disque (``store=False``). Cette memoire courte, en
processus seulement, evite de les telecharger deux ou trois fois. Un echec n'y est jamais garde.
"""
from __future__ import annotations

from collections import OrderedDict

from value_machine.providers.sec_edgar import provider

KEEP = 12                       # trois fichiers par depot, quatre exercices corriges a la fois (``pipeline.ROWS_AT_ONCE``)
_recent: OrderedDict[tuple[str, str], str] = OrderedDict()


async def fetch(folder: str, name: str) -> str:
    """Fichier ``name`` du dossier ``folder`` (lu par le provider s'il n'est pas parmi les derniers)."""
    key = (folder, name)
    if key in _recent:
        _recent.move_to_end(key)
        return _recent[key]
    text = await provider.get_provider().fetch(f"{folder}/{name}", host="www", fresh_ttl=0, store=False)
    _recent[key] = text
    while len(_recent) > KEEP:
        _recent.popitem(last=False)
    return text


def clear() -> None:
    _recent.clear()
