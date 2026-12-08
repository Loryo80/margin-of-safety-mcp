import asyncio

import pytest

from value_machine import cli
from value_machine.providers.sec_edgar import provider as sec_provider
from value_machine.providers.sec_edgar.errors import EdgarError, ErrorCode


def test_placeholder_user_agent_rejected(monkeypatch):
    monkeypatch.setenv("SEC_USER_AGENT", "ValueMachine contact@example.com")
    assert cli.check_sec_user_agent() is False


def test_empty_user_agent_rejected(monkeypatch):
    monkeypatch.setenv("SEC_USER_AGENT", "")
    assert cli.check_sec_user_agent() is False


def test_real_user_agent_accepted(monkeypatch):
    monkeypatch.setenv("SEC_USER_AGENT", "ValueMachineResearch jane@real.org")
    assert cli.check_sec_user_agent() is True


def test_cli_exits_3_without_user_agent(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # aucun .env trouvable
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    assert cli.main([]) == 3


def test_legacy_variable_is_not_a_fallback(monkeypatch):
    """L'ancienne variable SEC_EDGAR_USER_AGENT ne doit pas contourner la garde."""
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    monkeypatch.setenv("SEC_EDGAR_USER_AGENT", "Someone real (a@b.org)")
    assert sec_provider.resolve_user_agent() is None


@pytest.mark.parametrize("ua", ["", "   ", "Your Project (you@example.com)", "changeme"])
def test_provider_refuses_to_build_a_client(monkeypatch, ua):
    """La garde vit dans le provider : aucune requete SEC sans contact reel."""
    monkeypatch.setenv("SEC_USER_AGENT", ua)
    fresh = sec_provider.EdgarProvider()
    with pytest.raises(EdgarError) as exc:
        asyncio.run(fresh._get_client())
    assert exc.value.code is ErrorCode.MISSING_IDENTITY


def test_readme_user_agent_example_is_refused(monkeypatch):
    """L'exemple du README, copie tel quel, est un modele : refuse avant toute requete."""
    import re
    from pathlib import Path

    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    examples = set(re.findall(r'SEC_USER_AGENT"?\s*[=:]\s*"([^"]+)"', readme))
    assert examples
    for ua in examples:
        monkeypatch.setenv("SEC_USER_AGENT", ua)
        assert sec_provider.resolve_user_agent() is None, ua
