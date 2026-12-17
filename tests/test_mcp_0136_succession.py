"""S50.1 : vm_company signale un declarant successeur sans rapport annuel (cas Brookfield, BN, 2026-12-01)."""
import pytest

from value_machine.providers.sec_edgar import service

# Depot reel de Brookfield Corp Ltd. (CIK 2161815).
K12B = {"accession": "0001104659-26-133401", "form": "8-K12B", "filing_date": "2026-12-01"}
FORM4 = {"accession": "0000000000-26-000000", "form": "4", "filing_date": "2026-12-15"}


def _offline(monkeypatch, filings):
    async def ticker_map():
        return {"BN": {"cik": 2161815, "name": "Brookfield Corp Ltd."}}

    async def submissions(cik_padded):
        return {"name": "Brookfield Corp Ltd.", "sic": "6512", "filings": filings}

    monkeypatch.setattr(service, "_ticker_map", ticker_map)
    monkeypatch.setattr(service, "_submissions", submissions)


@pytest.mark.parametrize("form", ["8-K12B", "8-K12G3"])
async def test_successor_without_annual_report_is_said(monkeypatch, form):
    _offline(monkeypatch, [FORM4, {**K12B, "form": form}])
    p = await service.company_profile("BN")
    assert p["last_annual_filing"] is None
    assert p["last_annual_filing_reason"] == "successor_registrant_no_annual_report_yet"
    assert p["successor_filing"] == {"form": form, "accession": "0001104659-26-133401", "filed": "2026-12-01"}


async def test_successor_with_its_own_annual_report_is_unchanged(monkeypatch):
    _offline(monkeypatch, [K12B, {"accession": "a", "form": "10-K", "filing_date": "2027-02-01"}])
    p = await service.company_profile("BN")
    assert "successor_filing" not in p and p["last_annual_filing_reason"] is None


async def test_no_annual_report_without_succession_keeps_its_reason(monkeypatch):
    _offline(monkeypatch, [FORM4])
    p = await service.company_profile("BN")
    assert "successor_filing" not in p
    assert p["last_annual_filing_reason"] == "no_annual_report_in_recent_filings"
