"""DGS10 connu a T : strictement avant T, jamais une valeur posterieure."""
from __future__ import annotations

from datetime import date

from value_machine.providers.fred import service

ROWS = [
    {"date": "2026-11-27", "value": 4.10},
    {"date": "2026-11-30", "value": None},      # jour ferie : pas une observation
    {"date": "2026-12-01", "value": 4.20},
    {"date": "2026-12-07", "value": 4.35},      # le jour T : pas encore publie
    {"date": "2026-12-08", "value": 4.50},      # posterieur
]


def test_last_observation_is_strictly_before_t():
    assert service.last_observation_before(ROWS, date(2026, 12, 7)) == (4.20, date(2026, 12, 1))
    assert service.last_observation_before(ROWS, date(2026, 12, 8)) == (4.35, date(2026, 12, 7))
    assert service.last_observation_before(ROWS, date(2026, 12, 1)) == (4.10, date(2026, 11, 27))


def test_stale_or_missing_series_is_unknown():
    assert service.last_observation_before(ROWS, date(2027, 2, 1)) is None
    assert service.last_observation_before([], date(2026, 12, 7)) is None
    assert service.last_observation_before(ROWS, date(2026, 11, 27)) is None
