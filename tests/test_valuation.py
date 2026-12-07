from fastapi.testclient import TestClient
import pytest

from financial_analyst import valuation
from financial_analyst.api import app
from financial_analyst.documents import Report, ReportChunk


_ANNUAL_INCOME = """31 ARALIK 2025 TARİHİNDE SONA EREN YILA AİT KONSOLİDE KÂR VEYA ZARAR VE DİĞER KAPSAMLI GELİR
TABLOSU
Tüm tutarlar aksi belirtilmedikçe 31 Aralık 2025 satın alma gücü cinsinden bin TL olarak sunulmuştur.
1 Ocak- 1 Ocak-
31 Aralık 2025 31 Aralık 2024
SÜRDÜRÜLEN FAALİYETLER DÖNEM KÂRI 13.000 10.000
Dönem Kârının Dağılımı 13.000 10.000
Kontrol Gücü Olmayan Paylar 1.000 500
Ana Ortaklık Payları 30 12.000 9.500"""


def _capital_note(year):
    day_month = "31 Aralık" if year == 2025 else "30 Eylül"
    count = "150.000.000" if year == 2025 else "200.000.000"
    return f"""{day_month} {year} tarihinde sona eren döneme ait konsolide finansal tablolara ilişkin dipnotlar
13. SERMAYE, YEDEKLER VE DİĞER ÖZKAYNAK KALEMLERİ
Şirket'in nominal sermayesi her biri 1 TL itibari değerde {count} adet
paya bölünmüştür."""


@pytest.fixture
def review_client(monkeypatch, tmp_path):
    monkeypatch.setenv("FINANCIAL_ANALYST_DATA_DIR", str(tmp_path))
    fetched = []

    def document(source, store):
        fetched.append(source.year)
        pages = [ReportChunk(35, _capital_note(source.year), [])]
        if source.year == 2025:
            pages.append(ReportChunk(12, _ANNUAL_INCOME, []))
        return Report("doc", "Test.pdf", 35, "", pages)

    monkeypatch.setattr(valuation, "_report_pages", document)
    with TestClient(app) as client:
        yield client, fetched


def _post(client, price_date):
    return client.post("/research/valuation", json={
        "company": "ASELS", "manual_price": {"amount": "12.00", "price_date": price_date, "source": "Test"},
    })


def test_valuation_keeps_total_pay_and_annual_parent_profit_distinct(review_client):
    client, fetched = review_client
    response = _post(client, "2026-11-01")
    assert response.status_code == 200
    result = response.json()
    assert result["market_cap"]["issued_shares"] == 200_000_000
    assert result["market_cap"]["value_try"] == "2400000000.00"
    assert result["market_cap"]["share_count_date"] == "2026-09-30"
    assert result["market_cap"]["source"]["page_number"] == 35
    assert result["annual_pe"]["earnings_year"] == 2025
    assert result["annual_pe"]["parent_profit_try"] == "12000000"
    assert result["annual_pe"]["multiple"] == "200.00"
    assert result["annual_pe"]["source"]["page_number"] == 12
    assert fetched == [2026, 2025]


def test_valuation_does_not_use_same_day_publication_without_a_time(review_client):
    client, fetched = review_client
    response = _post(client, "2026-10-27")
    assert response.status_code == 200
    assert response.json()["market_cap"]["issued_shares"] == 150_000_000
    assert fetched == [2025]


def test_unverified_parent_profit_preserves_the_market_cap(review_client, monkeypatch):
    client, fetched = review_client
    original = valuation._report_pages

    def document(source, store):
        report = original(source, store)
        if source.year == 2025:
            report.chunks[-1].text = _ANNUAL_INCOME.replace("12.000 9.500", "9.000 9.500")
        return report

    monkeypatch.setattr(valuation, "_report_pages", document)
    result = _post(client, "2026-11-01").json()
    assert result["market_cap"]["value_try"] == "2400000000.00"
    assert result["annual_pe"] is None
    assert "doğrulanamadı" in result["annual_pe_unavailable_reason"]


def test_unavailable_price_does_not_request_pdfs(review_client, monkeypatch):
    client, fetched = review_client
    monkeypatch.delenv("TWELVE_DATA_API_KEY", raising=False)
    result = client.post("/research/valuation", json={"company": "ASELS"}).json()
    assert result["price"] is None
    assert result["market_cap"] is None
    assert fetched == []


def test_historical_valuation_uses_the_reports_available_on_each_price_date(review_client):
    client, fetched = review_client
    response = client.post("/research/valuation", json={
        "company": "ASELS",
        "manual_price": {"amount": "12", "price_date": "2026-11-01", "source": "Test"},
        "reference_date": "2026-10-26",
        "reference_price": {"amount": "10", "price_date": "2026-10-26", "source": "Geçmiş test verisi"},
    })
    assert response.status_code == 200
    result = response.json()
    assert result["annual_pe"]["multiple"] == "200.00"
    assert result["historical"]["price"]["price_date"] == "2026-10-26"
    assert result["historical"]["market_cap"]["issued_shares"] == 150_000_000
    assert result["historical"]["annual_pe"]["multiple"] == "125.00"
    assert result["annual_pe_change"] == "75.00"
    assert fetched == [2026, 2025]


def test_missing_historical_price_preserves_current_valuation(review_client, monkeypatch):
    monkeypatch.delenv("TWELVE_DATA_API_KEY", raising=False)
    client, _ = review_client
    result = client.post("/research/valuation", json={
        "company": "ASELS",
        "manual_price": {"amount": "12", "price_date": "2026-11-01", "source": "Test"},
        "reference_date": "2026-10-26",
    }).json()
    assert result["annual_pe"]["multiple"] == "200.00"
    assert result["annual_pe_change"] is None
    assert result["historical"]["price"] is None
    assert "anahtarı" in result["historical_unavailable_reason"]


def test_reference_must_precede_current_price(review_client):
    client, fetched = review_client
    response = client.post("/research/valuation", json={
        "company": "ASELS",
        "manual_price": {"amount": "12", "price_date": "2026-11-01", "source": "Test"},
        "reference_date": "2026-11-01",
    })
    assert response.status_code == 422
    assert fetched == []
