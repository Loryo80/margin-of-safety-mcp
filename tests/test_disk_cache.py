"""Cache disque HTTP : fraicheur respectee, corruption toleree, desactivable."""
from __future__ import annotations

import os
import time

from value_machine import disk_cache


def test_roundtrip_and_ttl(tmp_path, monkeypatch):
    monkeypatch.setenv("VALUE_MACHINE_CACHE", str(tmp_path))
    monkeypatch.setenv(disk_cache.ENV_DISABLE, "1")
    disk_cache.put("sec", "data:api/x", "corps")
    text, age = disk_cache.get("sec", "data:api/x", 60)
    assert text == "corps" and 0 <= age < 5
    assert disk_cache.get("sec", "data:api/x", 0) is None               # fresh_ttl 0 : jamais le cache
    p = next((tmp_path / "http" / "sec").iterdir())
    old = time.time() - 120
    os.utime(p, (old, old))
    assert disk_cache.get("sec", "data:api/x", 60) is None               # perime
    assert disk_cache.get("fred", "data:api/x", 600) is None             # autre espace de noms


def test_corrupted_file_is_a_miss_and_disabled_is_a_noop(tmp_path, monkeypatch):
    monkeypatch.setenv("VALUE_MACHINE_CACHE", str(tmp_path))
    monkeypatch.setenv(disk_cache.ENV_DISABLE, "1")
    disk_cache.put("sec", "k", "v")
    next((tmp_path / "http" / "sec").iterdir()).write_bytes(b"pas du gzip")
    assert disk_cache.get("sec", "k", 60) is None
    monkeypatch.setenv(disk_cache.ENV_DISABLE, "0")
    disk_cache.put("sec", "k2", "v")
    assert disk_cache.get("sec", "k2", 60) is None
