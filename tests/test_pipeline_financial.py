"""REGISTER 0.1.23, S31.4 : preuve d'absence lue dans le document XBRL ; jamais une erreur pour l'outil."""
from __future__ import annotations

import asyncio
from datetime import date

import pytest
from test_financial_family import ASSETS, BASE_BANK, INCOME, PRIOR_BANK, mk

from value_machine import pipeline
from value_machine.providers.sec_edgar import instance
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode
from value_machine.providers.sec_edgar.instance import InstanceFact

E0, E1 = date(2025, 12, 31), date(2024, 12, 31)
NAMES = ("preferred", "goodwill")


def fact(name, value, end=E0):
    return InstanceFact(name, "us-gaap", value, "USD", None, end, ())


async def test_prove_absent_separates_proven_present_and_absent(monkeypatch):
    async def fetch(cik, accession):
        return [fact("PreferredStockValue", 9.0), fact("Goodwill", 0.0)]
    monkeypatch.setattr(instance, "fetch_instance", fetch)
    out = await pipeline.prove_absent("X", 1, "acc", NAMES, (E0, E1))
    assert out == {"preferred": False, "goodwill": True}


async def test_an_unreadable_document_leaves_every_proof_unknown(monkeypatch):
    async def fetch(cik, accession):
        raise EdgarError(ErrorCode.PARSE_FAILED, "bad xml")
    monkeypatch.setattr(instance, "fetch_instance", fetch)
    assert await pipeline.prove_absent("X", 1, "acc", NAMES, (E0, E1)) == {"preferred": None, "goodwill": None}


async def test_a_missing_document_leaves_every_proof_unknown(monkeypatch):
    async def fetch(cik, accession):
        return None
    monkeypatch.setattr(instance, "fetch_instance", fetch)
    assert await pipeline.prove_absent("X", 1, "acc", NAMES, (E0, E1)) == {"preferred": None, "goodwill": None}


async def test_a_slow_document_leaves_every_proof_unknown(monkeypatch):
    async def fetch(cik, accession):
        await asyncio.sleep(1)
        return []
    monkeypatch.setattr(instance, "fetch_instance", fetch)
    monkeypatch.setattr(pipeline, "ABSENCE_READ_TIMEOUT_SECONDS", 0.01)
    assert await pipeline.prove_absent("X", 1, "acc", NAMES, (E0, E1)) == {"preferred": None, "goodwill": None}


async def test_an_empty_document_is_not_a_proof(monkeypatch):
    """Un document sans aucun fait n'est pas la preuve d'une absence : c'est un document vide ou mal lu."""
    async def fetch(cik, accession):
        return []
    monkeypatch.setattr(instance, "fetch_instance", fetch)
    assert await pipeline.prove_absent("X", 1, "acc", NAMES, (E0, E1)) == {"preferred": None, "goodwill": None}


# --- bloc de la famille (S31.5 a S31.8, S31.12)



def no_instance(monkeypatch):
    async def boom(cik, accession):
        raise AssertionError("le document XBRL ne devait pas etre lu")
    monkeypatch.setattr(instance, "fetch_instance", boom)


async def test_family_block_computes_the_bank_figures_without_reading_the_document(monkeypatch):
    no_instance(monkeypatch)

    async def no_proof(*args):
        raise AssertionError("aucune preuve d'absence ne devait etre demandee")
    monkeypatch.setattr(pipeline, "prove_absent", no_proof)
    cf = mk(*ASSETS, *BASE_BANK, *PRIOR_BANK, *INCOME)
    block = await pipeline.family_block("X", 1, cf, "bank", None)
    assert block.family == "bank" and block.fiscal_year_end == E0 and block.accession == "0000000001-26-000001"
    assert block.figures["tce"].value == 65.0
    assert block.figures["rotce"].value == pytest.approx(12.0 / 60.0)          # l'ouverture est lue dans le meme depot


async def test_family_block_reads_the_document_only_for_an_unknown_component(monkeypatch):
    seen = []

    async def prove(ticker, cik, accession, names, ends):
        seen.append((tuple(names), tuple(sorted(ends))))
        return {n: True for n in names}
    monkeypatch.setattr(pipeline, "prove_absent", prove)
    items = [i for i in BASE_BANK if i[0] != "PreferredStockValue"]
    prior = [i for i in PRIOR_BANK if i[0] != "PreferredStockValue"]
    block = await pipeline.family_block("X", 1, mk(*ASSETS, *items, *prior, *INCOME), "bank", None)
    assert seen == [(("preferred",), (E1, E0))]
    assert block.figures["tce"].value == 75.0 and block.figures["preferred"].method == "none_reported_instance"


async def test_family_block_keeps_the_reason_when_the_proof_is_unknown(monkeypatch):
    async def prove(ticker, cik, accession, names, ends):
        return dict.fromkeys(names)
    monkeypatch.setattr(pipeline, "prove_absent", prove)
    items = [i for i in BASE_BANK if i[0] != "PreferredStockValue"]
    block = await pipeline.family_block("X", 1, mk(*ASSETS, *items, *INCOME), "bank", None)
    assert block.figures["tce"].value is None and block.figures["tce"].reason == "preferred_unknown"


async def test_family_block_other_has_no_figures_and_no_family_has_no_block(monkeypatch):
    no_instance(monkeypatch)
    cf = mk(*ASSETS, *BASE_BANK)
    other = await pipeline.family_block("X", 1, cf, "financial_other", None)
    assert other.family == "financial_other" and other.figures == {}
    assert await pipeline.family_block("X", 1, cf, None, None) is None
    assert await pipeline.family_block("X", 1, mk(*BASE_BANK), "bank", None) is None        # aucun 10-K lisible


async def test_family_block_respects_as_of(monkeypatch):
    no_instance(monkeypatch)
    cf = mk(*ASSETS, *BASE_BANK)
    assert await pipeline.family_block("X", 1, cf, "bank", date(2026, 2, 12)) is None        # le 10-K est depose le 2026-02-13
    assert (await pipeline.family_block("X", 1, cf, "bank", date(2026, 2, 13))).figures["tce"].value == 65.0
