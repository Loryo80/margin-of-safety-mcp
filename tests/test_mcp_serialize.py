"""Conversion JSON des rapports (serveur MCP) : types connus seulement, NaN -> None."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from enum import Enum

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from value_machine import pipeline
from value_machine.mcp.serialize import compact_json, fit, json_text, to_jsonable
from value_machine.quant import parser_xbrl as px


def test_to_jsonable_basic():
    @dataclass(frozen=True)
    class R:
        d: date
        x: float
        t: tuple

    assert to_jsonable(R(date(2025, 1, 2), float("nan"), (1, 2))) == {"d": "2025-01-02", "x": None, "t": [1, 2]}


def test_to_jsonable_inf_enum_dict_list():
    class E(Enum):
        A = "a"

    out = to_jsonable({1: [E.A, float("inf"), -float("inf"), 1.5, None, True, "s"]})
    assert out == {"1": ["a", None, None, 1.5, None, True, "s"]}


def test_to_jsonable_fact():
    f = px.Fact("Tag", "USD", 12.0, None, date(2024, 12, 31), date(2025, 2, 5), "10-K", "0001-25-000001", 2024, "FY")
    assert to_jsonable(f) == {"value": 12.0, "filed": "2025-02-05", "form": "10-K", "accession": "0001-25-000001"}


def test_to_jsonable_rejects_unknown():
    with pytest.raises(TypeError):
        to_jsonable(object())
    with pytest.raises(TypeError):
        to_jsonable({"a": {1, 2}})


def test_company_report_is_json(googl_offline):
    import asyncio

    rep = asyncio.run(pipeline.company_report("GOOGL"))
    data = json.dumps(to_jsonable(rep), allow_nan=False)
    assert "Alphabet" in data


# ------------------------------------------------------------------ JSON compact (0.1.14)

def test_json_text_is_compact_and_keeps_unicode():
    assert json_text({"a": [1.5, None, "\u00e9 : x, y"], "b": {}}) == '{"a":[1.5,null,"\u00e9 : x, y"],"b":{}}'


def test_fit_measures_the_text_actually_sent():
    payload = {"a": [1, 2, 3], "b": "\u00e9"}
    n = len(json_text(payload))
    assert n < len(json.dumps(payload))
    assert fit(payload, limit=n) is payload
    with pytest.raises(ToolError):
        fit(payload, limit=n - 1)


async def test_compact_json_gives_the_same_data_twice():
    @compact_json
    async def tool():
        return {"d": date(2025, 1, 2), "x": float("nan"), "t": (1, 2)}

    r = await tool()
    assert r.structured_content == {"d": "2025-01-02", "x": None, "t": [1, 2]}
    assert r.content[0].text == '{"d":"2025-01-02","x":null,"t":[1,2]}'
