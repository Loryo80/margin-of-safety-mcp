"""Aides communes aux tests du serveur MCP (client en memoire, lecture de l'enveloppe d'erreur).

Importable depuis les tests par ``from mcp_helpers import call, err_payload`` : ``tests`` est
dans ``pythonpath`` (pyproject.toml).
"""
from __future__ import annotations

import json
from typing import Any

from mcp import Client

from value_machine.mcp.server import build_server


async def call(name: str, args: dict[str, Any] | None = None) -> Any:
    """Appelle l'outil ``name`` sur un serveur neuf, par un client en memoire."""
    async with Client(build_server()) as c:
        return await c.call_tool(name, args or {})


def err_payload(result: Any) -> dict[str, Any]:
    """Enveloppe JSON d'une erreur d'outil (le SDK prefixe "Error executing tool <nom>: ")."""
    text = result.content[0].text
    return json.loads(text[text.index("{"):])


async def full_spec(tool: str) -> str:
    """Specification complete d'un outil (0.1.27, REGISTER S36) : le texte du guide d'abord (c'est la
    description 0.1.26, mot pour mot, donc ``index`` y garde l'ordre d'origine), puis la description
    courte ; blancs normalises. Un outil sans sujet de guide : sa description seule."""
    from value_machine.mcp import guide
    async with Client(build_server()) as c:
        desc = guide.normalize(next(t.description for t in (await c.list_tools()).tools if t.name == tool))
    return f"{guide.chain_text(tool)} {desc}" if tool in guide.CHAINS else desc


class AnnualIndexSec:
    """Faux fournisseur SEC pour ``full-index/<AAAA>/QTR<n>/form.idx`` : en-tete du vrai extrait
    (``tests/fixtures/form_idx_2025q1_extract.txt``), puis une ligne par depot annuel de GOOGL tire de la
    fixture companyfacts reelle (forme, date de depot, numero de depot : aucune valeur inventee).
    ``calls`` : trimestres demandes, dans l'ordre."""

    def __init__(self) -> None:
        import gzip
        from pathlib import Path

        from value_machine.providers.sec_edgar.datasets import ANNUAL_FORMS, quarter_of

        fixtures = Path(__file__).parent / "fixtures"
        raw = (fixtures / "form_idx_2025q1_extract.txt").read_bytes()
        cut = raw.index(b"-----")
        self.header = raw[:cut] + raw[cut:].split(b"\n", 1)[0] + b"\n"
        facts = json.loads(gzip.decompress((fixtures / "googl_companyfacts.json.gz").read_bytes()))
        filings = {(f["form"], f["filed"], f["accn"])
                   for tax in facts["facts"].values() for concept in tax.values()
                   for unit in concept["units"].values() for f in unit if f.get("form") in ANNUAL_FORMS}
        self.filings = sorted(filings, key=lambda x: x[1])
        self.lines: dict[tuple[int, int], list[bytes]] = {}
        for form, filed, accn in self.filings:
            from datetime import date
            line = f"{form:<17}{'Alphabet Inc.':<62}{1652044:<12}{filed}  edgar/data/1652044/{accn}.txt\n"
            self.lines.setdefault(quarter_of(date.fromisoformat(filed)), []).append(line.encode("latin-1"))
        self.calls: list[tuple[int, int]] = []

    async def fetch_bytes(self, path: str, *, host: str) -> bytes:
        assert host == "www" and path.startswith("Archives/edgar/full-index/"), path
        year, quarter = int(path.split("/")[3]), int(path.split("/")[4][3:])
        self.calls.append((year, quarter))
        return self.header + b"".join(self.lines.get((year, quarter), []))


def install_annual_index(monkeypatch: Any) -> AnnualIndexSec:
    """Installe ``AnnualIndexSec`` comme fournisseur SEC (le cache disque est celui du test)."""
    from value_machine.providers.sec_edgar import provider

    fake = AnnualIndexSec()
    monkeypatch.setattr(provider, "get_provider", lambda: fake)
    return fake
