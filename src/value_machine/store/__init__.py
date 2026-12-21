"""Base locale du serveur : donnees TRAITEES seulement (index des depots annuels, fiches durables, erreurs gardees).

Fichier ``<cache>/store/vm_store.sqlite`` (cache = ``VALUE_MACHINE_CACHE``, comme le cache disque HTTP). Aucun import
de ``value_machine.managers`` ni de ``scripts`` : le serveur reste publiable seul.
"""
