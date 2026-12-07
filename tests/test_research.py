from datetime import date

from fastapi.testclient import TestClient
import pytest

from financial_analyst import kap_discovery
from financial_analyst.api import app
from financial_analyst.balance_sheet import DebtIndicator, DebtReview
from financial_analyst.documents import Report, ReportChunk, ReportStore
from financial_analyst.official_reports import _kap_source, catalog_official_reports
from financial_analyst.research import _assess_financials


INTERIM_INCOME = """30 EYLÜL2026 TARİHİNDE SONA EREN DÖNEME AİT KONSOLİDE KÂR VEYA ZARAR VE DİĞER KAPSAMLI
GELİR TABLOSU
Tüm tutarlar aksi belirtilmedikçe 30 Eylül 2026 satın alma gücü cinsinden bin TL olarak sunulmuştur.
1 Ocak- 1 Temmuz- 1 Ocak- 1 Temmuz-
Dipnot
Referansları
30 Eylül
2026
30 Eylül
2026
30 Eylül
2025
30 Eylül
2025
Hasılat 14 200 99 100 88
Brüt kâr 60 36 40 16
Esas faaliyet kârı 40 41 30 17
Sürdürülen faaliyetler dönem kârı 22 25 14 9
Dönem kârının dağılımı 22 25 14 9
Kontrol gücü olmayan paylar (2) 2 1 1
Ana ortaklık payları 19 24 23 13 8"""
INTERIM_CASH_FLOW = """30 EYLÜL 2026 TARİHİNDE SONA EREN DÖNEME AİT KONSOLİDE NAKİT AKIŞ TABLOSU
Tüm tutarlar aksi belirtilmedikçe 30 Eylül 2026 satın alma gücü cinsinden bin TL olarak sunulmuştur.
Dipnot
Referansları
1 Ocak-
30 Eylül
2026
1 Ocak-
30 Eylül
2025
A. İşletme Faaliyetlerinden Nakit Akışları 75 100"""


@pytest.fixture(autouse=True)
def local_directory(monkeypatch, tmp_path):
    monkeypatch.setenv("FINANCIAL_ANALYST_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(kap_discovery, "list_issuers", lambda: (
        kap_discovery.issuer_by_code("ASELS"), kap_discovery.issuer_by_code("KCHOL"),
    ))
    monkeypatch.setattr("financial_analyst.research.refresh_issuer_reports", lambda *args, **kwargs: (0, 0))


@pytest.mark.parametrize(("question", "company", "year", "month", "report_types"), [
    ("ASELSAN almak mantıklı mı?", "ASELS", 2026, 9, ["q3_financial", "q3_activity"]),
    ("ASELS 2025 raporlarını bul", "ASELS", 2025, 12, ["annual_financial", "annual_activity"]),
    ("ASELSAN’ın 2026 üçüncü çeyrek raporlarını bul", "ASELS", 2026, 9, ["q3_financial", "q3_activity"]),
    ("ASELSAN 2026/09 finansal görünümü", "ASELS", 2026, 9, ["q3_financial", "q3_activity"]),
    ("ASELSAN 2024, yıllık rapor", "ASELS", 2024, 12, ["annual_financial"]),
    ("Koç Holding’in raporları", "KCHOL", 2025, 12, ["annual_financial", "annual_activity"]),
])
def test_research_returns_sources_for_the_same_company_and_period(question, company, year, month, report_types):
    with TestClient(app) as client:
        response = client.post("/research/sources", json={"question": question})
    assert response.status_code == 200
    result = response.json()
    assert (result["company"], result["year"], result["period_end_month"]) == (company, year, month)
    assert [source["report_type"] for source in result["reports"]] == report_types
    assert {(source["company"], source["year"], source["provider"]) for source in result["reports"]} == {
        (company, year, "KAP"),
    }
    assert all(source["source_url"].startswith("https://www.kap.org.tr/tr/Bildirim/") for source in result["reports"])


@pytest.mark.parametrize(("question", "status_code"), [
    ("Acıselsan almak mantıklı mı?", 422),
    ("ASELSAN mı Koç Holding mi?", 422),
    ("ASELSAN 2024 ve 2025", 422),
    ("ASELSAN yıllık ve 9 aylık rapor", 422),
    ("ASELSAN 2026 yıllık rapor", 404),
    ("ASELSAN 2026 6 aylık rapor", 404),
    ("ASELSAN 2026/06 finansal görünümü", 404),
    (" ", 422),
])
def test_research_rejects_unknown_or_ambiguous_requests(question, status_code):
    with TestClient(app) as client:
        response = client.post("/research/sources", json={"question": question})
    assert response.status_code == status_code


def test_six_month_review_skips_standalone_second_quarter_columns(tmp_path, monkeypatch):
    monkeypatch.setenv("FINANCIAL_ANALYST_DATA_DIR", str(tmp_path))
    source = _kap_source("ASELS", 2026, "q2_financial", "ASELS 6 aylık test raporu", "2026-08-11", 1643141, "a" * 32)
    ReportStore().save_discovered_sources([source])
    revenue_page = INTERIM_INCOME.replace("EYLÜL", "HAZİRAN").replace("Eylül", "Haziran").replace("Temmuz", "Nisan")
    monkeypatch.setattr("financial_analyst.official_reports._fetch_content", lambda *args: b"%PDF-1.4\n")
    monkeypatch.setattr("financial_analyst.official_reports.extract_pdf_chunks", lambda content: (
        7, [ReportChunk(7, revenue_page, [])],
    ))
    monkeypatch.setattr("financial_analyst.rag.embed_texts", lambda texts: [[1.0] for _ in texts])
    with TestClient(app) as client:
        response = client.post("/research/financial-review", json={"question": "ASELSAN 2026/06"})
        document = response.json()["document"]
        comparison = client.post("/comparisons", json={
            "document_id": document["document_id"], "metric": "revenue",
            "base_year": 2025, "current_year": 2026,
        })
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["period_end_month"] == 6
    revenue = next(item for item in data["indicators"] if item["metric"] == "revenue")
    assert revenue["price_basis_date"] == "2026-06-30"
    assert revenue["base_period"]["reported_value"] == "100"
    assert revenue["current_period"]["reported_value"] == "200"
    assert comparison.status_code == 200, comparison.text
    assert comparison.json() == revenue


def test_comparison_uses_saved_later_report_and_matching_nine_month_columns(monkeypatch):
    def unexpected_refresh(*args, **kwargs):
        pytest.fail("The requested year's report is already indexed.")

    monkeypatch.setattr("financial_analyst.api.refresh_issuer_reports", unexpected_refresh)
    store = ReportStore()
    catalog = catalog_official_reports("ASELS")
    annual = next(source for source in catalog if (source.year, source.report_type) == (2025, "annual_financial"))
    interim = next(source for source in catalog if (source.year, source.report_type) == (2026, "q3_financial"))
    store.record_official(annual, "annual", Report(
        "annual", "ASELSAN 2025.pdf", 1, "embeddinggemma", [ReportChunk(1, "2025", [1.0])],
    ))
    report = Report("quarter", "ASELSAN 9 aylık.pdf", 1, "embeddinggemma", [ReportChunk(1, INTERIM_INCOME, [1.0])])
    store.record_official(interim, report.document_id, report)
    store.save(Report("manual", "ara-donem.pdf", 1, "embeddinggemma", report.chunks))

    with TestClient(app) as client:
        lookup = client.get("/comparisons/report", params={"document_id": "annual", "current_year": 2026})
        assert lookup.status_code == 200
        assert lookup.json()["candidate_id"] == interim.candidate_id
        body = {"metric": "revenue", "base_year": 2025, "current_year": 2026}
        for document_id in ("manual", "quarter"):
            result = client.post("/comparisons", json={**body, "document_id": document_id, "period_end_month": 9})
            assert result.status_code == 200, result.text
            assert result.json()["period_end_month"] == 9
            assert result.json()["base_period"]["reported_value"] == "100"
            assert result.json()["current_period"]["reported_value"] == "200"
        assert client.post("/comparisons", json={**body, "document_id": "quarter", "period_end_month": 6}).status_code == 422


@pytest.mark.parametrize("with_cumulative_columns", [True, False])
def test_review_imports_financial_pdf_and_only_uses_same_period_columns(
    tmp_path, monkeypatch, with_cumulative_columns,
):
    monkeypatch.setenv("FINANCIAL_ANALYST_DATA_DIR", str(tmp_path))
    revenue_page = INTERIM_INCOME
    if not with_cumulative_columns:
        revenue_page = revenue_page.replace("1 Ocak- 1 Temmuz-", "1 Temmuz- 1 Temmuz-")
    downloads = []

    def fetch(url, purpose):
        downloads.append((url, purpose))
        return b"%PDF-1.4\n"

    monkeypatch.setattr("financial_analyst.official_reports._fetch_content", fetch)
    monkeypatch.setattr("financial_analyst.official_reports.extract_pdf_chunks", lambda content: (
        9, [ReportChunk(6, revenue_page, []), ReportChunk(9, INTERIM_CASH_FLOW, [])],
    ))
    monkeypatch.setattr("financial_analyst.rag.embed_texts", lambda texts: [[1.0] for _ in texts])
    with TestClient(app) as client:
        request = {"question": "ASELSAN almak mantıklı mı?"}
        response = client.post("/research/financial-review", json=request)
        assert response.status_code == 200, response.text
        result = response.json()
        duplicate = client.post("/research/financial-review", json=request).json()
        assert duplicate["reused"] is True
        assert duplicate["document"]["document_id"] == result["document"]["document_id"]
        assert len(client.get("/documents").json()) == 1
    assert result["company"] == "ASELS"
    assert result["period_end_month"] == 9
    assert result["reused"] is False
    assert result["document"]["official_source"]["report_type"] == "q3_financial"
    assert downloads == [(result["document"]["official_source"]["pdf_url"], "pdf")]
    assert "İşletme faaliyetlerinden nakit akışları azaldı." in result["summary"]
    assert result["debt"] is None
    assert result["debt_unavailable_reason"]
    indicators = {item["metric"]: item for item in result["indicators"]}
    assert indicators["operating_cash_flow"]["percentage_change"] == "-25.00"
    assert indicators["operating_cash_flow"]["sources"][0]["page_number"] == 9
    assert all(item["price_basis_date"] == "2026-09-30" for item in indicators.values())
    assessment = result["assessment"]
    cash_finding = {"metric": "operating_cash_flow", "direction": "decrease", "effect": "watch"}
    assert cash_finding in assessment["findings"]
    if not with_cumulative_columns:
        assert list(indicators) == ["operating_cash_flow"]
        assert len(result["unavailable"]) == 5
        assert assessment == {"outlook": "watch", "findings": [cash_finding]}
        return
    assert result["unavailable"] == []
    assert assessment["outlook"] == "mixed"
    assert {"metric": "revenue", "direction": "increase", "effect": "supportive"} in assessment["findings"]
    assert {"metric": "operating_margin", "direction": "decrease", "effect": "watch"} in assessment["findings"]
    assert indicators["revenue"]["base_period"]["reported_value"] == "100"
    assert indicators["revenue"]["current_period"]["reported_value"] == "200"
    assert indicators["revenue"]["sources"][0]["page_number"] == 6
    assert indicators["revenue"]["percentage_change"] == "100.00"
    assert indicators["operating_margin"]["percentage_point_change"] == "-10.00"
    assert indicators["net_margin"]["current_period"]["margin_percent"] == "11.00"
    assert indicators["net_margin"]["base_period"]["margin_percent"] == "14.00"


def test_review_keeps_conflicting_indicators_out(tmp_path, monkeypatch):
    monkeypatch.setenv("FINANCIAL_ANALYST_DATA_DIR", str(tmp_path))
    other_income = INTERIM_INCOME.replace("200 99 100 88", "250 99 100 88")
    monkeypatch.setattr("financial_analyst.official_reports._fetch_content", lambda url, purpose: b"%PDF-1.4\n")
    monkeypatch.setattr("financial_analyst.official_reports.extract_pdf_chunks", lambda content: (
        9, [ReportChunk(6, INTERIM_INCOME, []), ReportChunk(7, other_income, []), ReportChunk(9, INTERIM_CASH_FLOW, [])],
    ))
    monkeypatch.setattr("financial_analyst.rag.embed_texts", lambda texts: [[1.0] for _ in texts])
    with TestClient(app) as client:
        response = client.post("/research/financial-review", json={"question": "ASELSAN 2026/09"})
    assert response.status_code == 200, response.text
    result = response.json()
    assert [item["metric"] for item in result["indicators"]] == ["operating_profit", "operating_cash_flow"]
    assert {item["metric"] for item in result["unavailable"]} == {
        "revenue", "gross_margin", "operating_margin", "net_margin",
    }
    assert {item["metric"] for item in result["assessment"]["findings"]} == {
        "operating_profit", "operating_cash_flow",
    }


@pytest.mark.parametrize(("difference", "effect", "direction"), [
    (15, "watch", "increase"),
    (-5, "supportive", "decrease"),
])
def test_debt_growth_is_a_watch_item(difference, effect, direction):
    debt = DebtReview(
        base_date=date(2025, 12, 31), current_date=date(2026, 9, 30),
        currency="TRY", scale="thousand", price_basis_date=date(2026, 9, 30),
        indicators=[DebtIndicator(
            metric="net_financial_debt", base_value=20, current_value=20 + difference, difference=difference,
        )],
        sources=[],
    )
    result = _assess_financials([], debt)
    assert result.model_dump() == {
        "outlook": effect, "findings": [{"metric": "net_financial_debt", "direction": direction, "effect": effect}],
    }
