"""Point unique des identifiants : surcouche contextvar, repli sur l'environnement."""
from __future__ import annotations

import asyncio

import pytest

from value_machine import credentials
from value_machine.providers.fred import provider as fred_provider
from value_machine.providers.prices import alpaca
from value_machine.providers.sec_edgar import provider as sec_provider


def test_env_is_default(monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", " k1 ")
    assert credentials.lookup("FRED_API_KEY") == "k1"


def test_override_wins_and_is_removed(monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", "env")
    with credentials.use({"FRED_API_KEY": "ctx"}):
        assert credentials.lookup("FRED_API_KEY") == "ctx"
    assert credentials.lookup("FRED_API_KEY") == "env"


def test_empty_is_none(monkeypatch):
    monkeypatch.setenv("ALPACA_API_KEY", "  ")
    assert credentials.lookup("ALPACA_API_KEY") is None


def test_unknown_name_raises():
    with pytest.raises(KeyError):
        credentials.lookup("HOME")


def test_configured_has_no_values(monkeypatch):
    monkeypatch.setenv("SEC_USER_AGENT", "Jane jane@real.org")
    out = credentials.configured()
    assert out["SEC_USER_AGENT"] is True and "jane" not in repr(out)


def test_secret_values_lists_context_and_env(monkeypatch):
    for n in credentials.ENV_NAMES:
        monkeypatch.delenv(n, raising=False)
    monkeypatch.setenv("FRED_API_KEY", "envval")
    with credentials.use({"ALPACA_API_KEY": "ctxval"}):
        vals = credentials.secret_values()
    assert set(vals) == {"envval", "ctxval"}


async def test_contexts_do_not_leak():
    async def read(v):
        with credentials.use({"FRED_API_KEY": v}):
            await asyncio.sleep(0)
            return credentials.lookup("FRED_API_KEY")

    assert await asyncio.gather(read("a"), read("b")) == ["a", "b"]


def test_dotenv_search_stops_at_project_root(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    pkg = proj / "src" / "pkg"
    pkg.mkdir(parents=True)
    fake = pkg / "provider.py"
    fake.write_text("")
    (tmp_path / ".env").write_text("X=1")  # etranger, au-dessus de la racine
    monkeypatch.setattr(fred_provider, "__file__", str(fake))

    # sans pyproject.toml sur le chemin : paquet installe -> None
    assert fred_provider._find_dotenv() is None

    # racine de checkout, sans .env : la remontee s'arrete, le .env etranger est ignore
    (proj / "pyproject.toml").write_text("")
    assert fred_provider._find_dotenv() is None

    # avec un .env a la racine : ce fichier
    (proj / ".env").write_text("Y=2")
    assert fred_provider._find_dotenv() == (proj / ".env").resolve()


def test_providers_read_through_lookup(monkeypatch):
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    with credentials.use({"SEC_USER_AGENT": "Jane jane@real.org",
                          "ALPACA_API_KEY": "k", "ALPACA_SECRET_KEY": "s"}):
        assert sec_provider.resolve_user_agent() == "Jane jane@real.org"
        assert alpaca.credentials()["APCA-API-KEY-ID"] == "k"


@pytest.mark.parametrize("raw", ["${user_config.fred_api_key}", "  ${user_config.x}  ", "${}"])
def test_unsubstituted_placeholder_is_absent(monkeypatch, raw):
    """Extension .mcpb : un champ facultatif vide peut arriver comme ${user_config.KEY} brut."""
    monkeypatch.setenv("FRED_API_KEY", raw)
    assert credentials.lookup("FRED_API_KEY") is None
    assert credentials.configured()["FRED_API_KEY"] is False
    assert raw.strip() not in credentials.secret_values()


def test_value_with_dollar_inside_is_kept(monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", "abc${def")
    assert credentials.lookup("FRED_API_KEY") == "abc${def"


@pytest.mark.parametrize("raw", ["${abc", "${x}suffix", "pre${x}"])
def test_partial_placeholder_forms_are_kept_as_values(monkeypatch, raw):
    """Seule la forme complete ${...} est un placeholder non remplace."""
    monkeypatch.setenv("FRED_API_KEY", raw)
    assert credentials.lookup("FRED_API_KEY") == raw
