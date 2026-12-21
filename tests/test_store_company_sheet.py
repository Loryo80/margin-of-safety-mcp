"""Fiche durable d'une societe (tache 3 du lot 1) : cle, relecture, erreurs gardees.

Charge utile : tests/fixtures/googl_10k_real.json (chiffres imprimes des 10-K d'Alphabet), jamais de valeur inventee.
Cle : le 10-K d'Alphabet de l'extrait reel form.idx n'y figure pas ; on prend ALBEMARLE (CIK 915913) et ses deux depots de
l'extrait tests/fixtures/form_idx_2025q1_extract.txt (10-K 0000915913-25-000026, 10-K/A 0000915913-25-000077).
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from value_machine.store import company_sheet, db
from value_machine.store.company_sheet import (
    MAX_UPSTREAM_TRIES,
    RETRY_AFTER_NEW_FILING,
    SheetKey,
)

PAYLOAD = json.loads((Path(__file__).parent / "fixtures" / "googl_10k_real.json").read_text(encoding="utf-8"))
CIK, TENK, AMEND = 915913, "0000915913-25-000026", "0000915913-25-000077"
V, NEXT = "0.1.36", "0.1.37"
KEY = SheetKey(CIK, TENK, 10, V)


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv("VALUE_MACHINE_CACHE", str(tmp_path))
    return tmp_path


async def test_put_then_get_gives_the_same_dict():
    assert await company_sheet.get(KEY) is None
    await company_sheet.put(KEY, "ALB", PAYLOAD)
    assert await company_sheet.get(KEY) == PAYLOAD


@pytest.mark.parametrize("other", [SheetKey(CIK, AMEND, 10, V), SheetKey(CIK, TENK, 5, V),
                                   SheetKey(CIK, TENK, 10, NEXT), SheetKey(896262, TENK, 10, V)])
async def test_another_key_reads_nothing(other):
    await company_sheet.put(KEY, "ALB", PAYLOAD)
    assert await company_sheet.get(other) is None
    assert await company_sheet.get(KEY) == PAYLOAD                 # l'ancienne fiche reste


async def test_put_again_replaces_the_sheet():
    await company_sheet.put(KEY, "ALB", {"company": PAYLOAD["company"]})
    await company_sheet.put(KEY, "ALB", PAYLOAD)
    assert await company_sheet.get(KEY) == PAYLOAD
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*), MAX(ticker) FROM company_sheet").fetchone() == (1, "ALB")
    conn.close()


async def test_the_payload_is_stored_compressed():
    await company_sheet.put(KEY, "ALB", PAYLOAD)
    with db.connect() as conn:
        blob = conn.execute("SELECT payload FROM company_sheet").fetchone()[0]
    conn.close()
    assert blob[:2] == b"\x1f\x8b" and len(blob) < len(json.dumps(PAYLOAD))


async def test_a_damaged_payload_reads_as_absent():
    await company_sheet.put(KEY, "ALB", PAYLOAD)
    with db.connect() as conn:
        conn.execute("UPDATE company_sheet SET payload = ?", (b"\x1f\x8bnot gzip",))
    conn.close()
    assert await company_sheet.get(KEY) is None


def test_constants_frozen():
    assert RETRY_AFTER_NEW_FILING == ("NO_ANNUAL_FINANCIALS", "OUT_OF_SCOPE", "UNSUPPORTED_FILER")
    assert MAX_UPSTREAM_TRIES == 3


@pytest.mark.parametrize("code", RETRY_AFTER_NEW_FILING)
async def test_an_error_waiting_for_a_new_filing_is_kept_for_that_filing_only(code):
    assert await company_sheet.error(CIK, TENK, V) is None
    await company_sheet.put_error(CIK, TENK, V, code)
    stored = await company_sheet.error(CIK, TENK, V)
    assert stored is not None and stored.code == code and stored.tries == 1
    assert await company_sheet.error(CIK, AMEND, V) is None        # nouveau depot annuel : rien de garde
    assert await company_sheet.error(896262, TENK, V) is None


@pytest.mark.parametrize("code", (*RETRY_AFTER_NEW_FILING, "UPSTREAM_ERROR"))
async def test_an_error_of_another_server_version_is_ignored(code):
    await company_sheet.put_error(CIK, TENK, V, code)
    assert await company_sheet.error(CIK, TENK, NEXT) is None      # la version suivante ne la voit pas
    await company_sheet.put_error(CIK, TENK, NEXT, code)
    assert (await company_sheet.error(CIK, TENK, NEXT)).tries == 1  # compte propre a la version
    assert (await company_sheet.error(CIK, TENK, V)).code == code   # l'ancienne reste pour l'ancienne version


async def test_upstream_error_tries_climb_and_stop_at_three():
    seen = []
    for _ in range(5):
        await company_sheet.put_error(CIK, TENK, V, "UPSTREAM_ERROR")
        seen.append((await company_sheet.error(CIK, TENK, V)).tries)
    assert seen == [1, 2, 3, 3, 3]


async def test_another_code_starts_the_count_again():
    await company_sheet.put_error(CIK, TENK, V, "UPSTREAM_ERROR")
    await company_sheet.put_error(CIK, TENK, V, "UPSTREAM_ERROR")
    await company_sheet.put_error(CIK, TENK, V, "NO_ANNUAL_FINANCIALS")
    stored = await company_sheet.error(CIK, TENK, V)
    assert (stored.code, stored.tries) == ("NO_ANNUAL_FINANCIALS", 1)


async def test_a_stored_sheet_clears_the_error_of_its_filing_and_version():
    await company_sheet.put_error(CIK, TENK, V, "UPSTREAM_ERROR")
    await company_sheet.put_error(CIK, TENK, NEXT, "UPSTREAM_ERROR")
    await company_sheet.put_error(CIK, AMEND, V, "UPSTREAM_ERROR")
    await company_sheet.put(KEY, "ALB", PAYLOAD)
    assert await company_sheet.error(CIK, TENK, V) is None
    assert await company_sheet.error(CIK, TENK, NEXT) is not None
    assert await company_sheet.error(CIK, AMEND, V) is not None


async def test_the_database_is_never_used_on_the_event_loop(monkeypatch):
    loop_thread, threads, connect = threading.current_thread(), [], db.connect

    def spy(*a, **kw):
        threads.append(threading.current_thread())
        return connect(*a, **kw)
    monkeypatch.setattr(db, "connect", spy)
    await company_sheet.put(KEY, "ALB", PAYLOAD)
    await company_sheet.get(KEY)
    await company_sheet.put_error(CIK, AMEND, V, "UPSTREAM_ERROR")
    await company_sheet.error(CIK, AMEND, V)
    assert len(threads) == 4 and loop_thread not in threads


def test_the_reuse_rule_is_in_the_docstring():
    assert ("la fiche d'une societe est la reponse annuelle de `vm_financials` ; sa cle est le dernier depot annuel "
            "connu a la date demandee.") in " ".join(company_sheet.__doc__.split())
