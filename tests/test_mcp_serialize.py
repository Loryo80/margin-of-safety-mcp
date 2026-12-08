"""Conversion JSON des rapports (serveur MCP) : types connus seulement, NaN -> None."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from enum import Enum

import pytest

from value_machine import pipeline
from value_machine.mcp.serialize import to_jsonable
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
