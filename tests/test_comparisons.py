from datetime import date
from decimal import Decimal

from fastapi.testclient import TestClient
import httpx
import pytest

from financial_analyst.api import app
from financial_analyst.comparisons import (
    ComparisonRequest, ConflictingTables, NoComparableTable,
    compare_report_periods, parse_report_number,
)
from financial_analyst.documents import Report, ReportChunk, ReportStore
from financial_analyst.metrics import calculate_period_change


SUMMARY = """Örnek Holding
Konsolide Gelir Tablosu
(milyon TL) 20241 2025
Gelirler 3.033.955 2.757.295
Esas faaliyet kârı 114.356 117.608
(1) 2024 için verilen tutarlar 31.12.2025 satın alma gücü cinsindendir."""
NOTES = """NOT 4 - BÖLÜMLERE GÖRE RAPORLAMA
 a) Gelirler 2025 2024
Enerji 1.419.042 1.691.087
Konsolide 2.757.295 3.033.955
b) Esas faaliyet kârı
Enerji 49.495 50.560
Konsolide 117.608 114.356
c) Amortisman ve itfa payları
Konsolide 74.392 76.268
(Tutarlar aksi belirtilmedikçe tablolarda Türk Lirası’nın 31 Aralık 2025 tarihindeki satın alma gücü cinsinden milyon Türk Lirası (TL) olarak ifade edilmiştir.)"""
MARGIN_TABLE = """Konsolide Gelir Tablosu
(milyon TL) 2025 2024
Gelirler 2.757.295 3.033.955
Brüt kâr 469.354 429.110
Esas faaliyet kârı 117.608 114.356
Dönem kârı/zararı 34.628 (6.922)
Dönem kârı/zararı - Ana ortaklık payları 22.001 1.709"""


def make_report(*pages):
    return Report("test", "report.pdf", len(pages), "embeddinggemma", [
        ReportChunk(index, text, []) for index, text in enumerate(pages, 1)
    ])


def request(**kwargs):
    return ComparisonRequest(document_id="test", base_year=2024, current_year=2025, **kwargs)


def test_interim_income_uses_cumulative_lira_columns_in_dual_currency_statement():
    page = """1 OCAK – 30 EYLÜL 2026 DÖNEMİNE AİT ARA DÖNEM
ÖZET KONSOLİDE KAR VEYA ZARAR VE DİĞER KAPSAMLI GELİR TABLOSU
(Tutarlar aksi belirtilmedikçe Bin Türk Lirası (“TL”) ve Bin Avro olarak belirtilmiştir.)
Geçmiş) Geçmiş) Geçmemiş) Geçmemiş) Avro Avro Avro Avro
Dipnot 1 Ocak- 1 Ocak- 1 Temmuz- 1 Temmuz- 1 Ocak- 1 Ocak- 1 Temmuz- 1 Temmuz-
Kar veya zarar kısmı Referansları 30 Eylül 2026 30 Eylül 2025 30 Eylül 2026 30 Eylül 2025 30 Eylül 2026 30 Eylül 2025 30 Eylül 2026 30 Eylül 2025
Hasılat 15 150 114 72 52 28 26 13 11
Esas faaliyet karı / (zararı) 9 10 15 12 2 3 4 5"""
    query = ComparisonRequest(document_id="test", metric="revenue", base_year=2025, current_year=2026)
    result = compare_report_periods(make_report(page), query, period_end_month=9)
    assert (result.currency, result.scale) == ("TRY", "thousand")
    assert (result.base_period.reported_value, result.current_period.reported_value) == (114, 150)
    assert "Avro Avro Avro Avro" in result.sources[0].header_quote
    with pytest.raises(NoComparableTable):
        compare_report_periods(make_report(page.replace("Avro Avro Avro Avro", "")), query, period_end_month=9)


@pytest.mark.parametrize("metric,base,current,difference,percent", [
    ("revenue", "3033955", "2757295", "-276660", "-9.12"),
    ("operating_profit", "114356", "117608", "3252", "2.84"),
])
def test_same_values_from_opposite_column_orders(metric, base, current, difference, percent):
    result = compare_report_periods(make_report(SUMMARY, NOTES), request(metric=metric))
    assert result.base_period.reported_value == Decimal(base)
    assert result.current_period.reported_value == Decimal(current)
    assert result.reported_difference == Decimal(difference)
    assert result.normalized_difference == Decimal(difference) * 1000000
    assert result.percentage_change == Decimal(percent)
    assert result.price_basis_date == date(2025, 12, 31)
    assert result.price_basis_status == "common_basis_explicit"
    assert result.sources[0].page_number == 2
    assert result.sources[0].row_quote in NOTES
    assert result.sources[0].metric_quote in NOTES
    assert "Amortisman" not in result.sources[0].metric_quote


def test_comparative_note_does_not_become_explicit_common_basis():
    result = compare_report_periods(make_report(SUMMARY), request())
    assert result.price_basis_status == "comparative_note"
    assert result.price_basis_date == date(2025, 12, 31)
    assert result.comparison_basis == "as_presented_same_table"
    assert "reel" not in result.explanation


@pytest.mark.parametrize("base,current,percentage,reason", [
    ("100", "125", "25.00", None),
    ("100", "100", "0.00", None),
    ("100", "0", "-100.00", None),
    ("0", "100", None, "zero_base"),
    ("-100", "100", None, "negative_base"),
    ("-100", "-50", None, "negative_base"),
    ("0.1", "0.3", "200.00", None),
])
def test_exact_change_and_non_positive_bases(base, current, percentage, reason):
    result = calculate_period_change(Decimal(base), Decimal(current))
    assert result.difference == Decimal(current) - Decimal(base)
    assert result.percentage == (Decimal(percentage) if percentage is not None else None)
    assert result.percentage_unavailable_reason == reason


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "-Infinity"])
def test_non_finite_amount_is_rejected(bad):
    with pytest.raises(ValueError):
        calculate_period_change(Decimal(bad), Decimal("10"))


@pytest.mark.parametrize("raw,format,expected", [
    ("1.234.567,89", "tr", "1234567.89"),
    ("(1.234,50)", "tr", "-1234.50"),
    ("-10,25", "tr", "-10.25"),
    ("1,234,567.89", "en", "1234567.89"),
    ("(20.50)", "en", "-20.50"),
])
def test_locale_aware_amounts(raw, format, expected):
    assert parse_report_number(raw, format) == Decimal(expected)


@pytest.mark.parametrize("raw", ["1.23.456", "1,234.50", "NaN", "(-20)", "1e6"])
def test_bad_turkish_numbers_are_not_guessed(raw):
    with pytest.raises(ValueError):
        parse_report_number(raw, "tr")


def test_english_table_scale_is_normalized():
    report = make_report("Consolidated Income Statement\n(thousand USD) 2025 2024\nRevenue 1,250.50 1,000.00")
    result = compare_report_periods(report, request(number_format="en", currency="USD"))
    assert result.current_period.normalized_value == Decimal("1250500")
    assert result.percentage_change == Decimal("25.05")
    assert result.price_basis_status == "unspecified"
    assert result.price_basis_date is None


@pytest.mark.parametrize("text", [
    SUMMARY.replace("20241 2025", "20241 2023"),
    SUMMARY.replace("(1) 2024 için", "(2) 2024 için"),
    SUMMARY.replace("Gelirler 3.033.955 2.757.295", "Gelirler 12 13 14 15"),
    SUMMARY.replace("(milyon TL)", "(milyon TL ve USD)"),
    "Vergi Usul Kanunu\nKonsolide Gelir Tablosu\n(TL) 2024 2025\nGelirler 100 200",
    "NOT 37 - NET PARASAL POZİSYON\nKonsolide Gelir Tablosu\n(TL) 2024 2025\nHasılat (100) (200)",
])
def test_missing_years_ambiguous_columns_and_unrelated_tables(text):
    with pytest.raises(NoComparableTable):
        compare_report_periods(make_report(text), request())


def test_conflicting_amounts_are_not_silently_selected():
    with pytest.raises(ConflictingTables):
        compare_report_periods(make_report(SUMMARY, SUMMARY.replace("2.757.295", "2.800.000")), request())


def test_different_price_basis_dates_are_rejected():
    with pytest.raises(ConflictingTables):
        compare_report_periods(make_report(SUMMARY, NOTES.replace("31 Aralık 2025", "31 Aralık 2024")), request())


def test_different_currency_is_rejected_or_explicitly_filtered():
    other = SUMMARY.replace("TL", "USD")
    with pytest.raises(ConflictingTables):
        compare_report_periods(make_report(SUMMARY, other), request())
    assert compare_report_periods(make_report(SUMMARY, other), request(currency="TRY")).currency == "TRY"


def test_equivalent_scales_are_compared_after_normalization():
    simple = "Konsolide Gelir Tablosu\n(milyon TL) 2024 2025\nGelirler 1000 1200"
    billion = "Konsolide Gelir Tablosu\n(milyar TL) 2024 2025\nGelirler 1 1,2"
    result = compare_report_periods(make_report(simple, billion), request())
    assert result.percentage_change == Decimal("20.00")


def test_table_split_across_stored_chunks_is_reconstructed():
    text = "".join(f"Intro line {i}.\n" for i in range(40)) + SUMMARY
    overlap = text[150:350]
    chunks = [ReportChunk(7, text[:350], []), ReportChunk(7, text[150:], [])]
    assert len(overlap) == 200
    report = Report("test", "report.pdf", 7, "embeddinggemma", chunks)
    result = compare_report_periods(report, request())
    assert result.percentage_change == Decimal("-9.12")
    assert result.sources[0].page_number == 7


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("FINANCIAL_ANALYST_DATA_DIR", str(tmp_path))
    ReportStore().save(make_report(SUMMARY, NOTES))
    with TestClient(app) as client:
        yield client


def test_comparison_api_returns_exact_decimal_strings_without_ollama(client, monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("A stored-report comparison must not make an Ollama request.")
    monkeypatch.setattr(httpx, "Client", blocked)
    response = client.post("/comparisons", json=request().model_dump())
    assert response.status_code == 200
    data = response.json()
    assert data["percentage_change"] == "-9.12"
    assert data["normalized_difference"] == "-276660000000"
    assert data["sources"][0]["metric_quote"].startswith("a) Gelirler")


@pytest.mark.parametrize("changes", [
    {"base_year": 2025}, {"base_year": 2026}, {"metric": "net_profit"},
    {"number_format": "guess"}, {"document_id": "   "},
])
def test_invalid_api_request(client, changes):
    payload = request().model_dump()
    payload.update(changes)
    assert client.post("/comparisons", json=payload).status_code == 422


def test_unknown_document_and_missing_table_api_errors(client):
    payload = request().model_dump()
    payload["document_id"] = "missing"
    assert client.post("/comparisons", json=payload).status_code == 404
    payload.update(document_id="test", current_year=2030)
    assert client.post("/comparisons", json=payload).status_code == 422


def test_conflicting_tables_api_error(client):
    report = make_report(SUMMARY.replace("2.757.295", "2.800.000"))
    report.document_id = "conflict"
    original = make_report(SUMMARY, report.chunks[0].text)
    original.document_id = "conflict"
    ReportStore().save(original)
    payload = request().model_dump()
    payload["document_id"] = "conflict"
    assert client.post("/comparisons", json=payload).status_code == 409


@pytest.mark.parametrize("metric,base,current,difference,profit_label", [
    ("gross_margin", "14.14", "17.02", "2.88", "Brüt kâr"),
    ("operating_margin", "3.77", "4.27", "0.50", "Esas faaliyet kârı"),
    ("net_margin", "-0.23", "1.26", "1.48", "Dönem kârı/zararı"),
])
def test_margin_comparison_api_keeps_source_rows_and_uses_percentage_points(
    client, monkeypatch, metric, base, current, difference, profit_label,
):
    def blocked(*args, **kwargs):
        pytest.fail("A margin comparison must not make an Ollama request.")

    monkeypatch.setattr(httpx, "Client", blocked)
    report = make_report(MARGIN_TABLE)
    report.document_id = "margin"
    ReportStore().save(report)
    payload = request(metric=metric).model_dump()
    payload["document_id"] = report.document_id
    response = client.post("/comparisons", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert data["base_period"] == {"year": 2024, "margin_percent": base}
    assert data["current_period"] == {"year": 2025, "margin_percent": current}
    assert data["percentage_point_change"] == difference
    assert "percentage_change" not in data
    assert [(source["source_id"], source["page_number"]) for source in data["sources"]] == [("S1", 1), ("S2", 1)]
    assert data["sources"][0]["row_quote"].startswith(profit_label + " ")
    assert data["sources"][1]["row_quote"] == "Gelirler 2.757.295 3.033.955"


def test_margin_comparison_requires_both_years_in_one_table():
    other_years = MARGIN_TABLE.replace("2025 2024", "2025 2023")
    with pytest.raises(NoComparableTable):
        compare_report_periods(make_report(MARGIN_TABLE, other_years), request(metric="gross_margin", currency="USD"))
    with pytest.raises(NoComparableTable):
        compare_report_periods(make_report(MARGIN_TABLE, other_years), ComparisonRequest(
            document_id="test", metric="gross_margin", base_year=2023, current_year=2024,
        ))
    zero_base_revenue = MARGIN_TABLE.replace("3.033.955", "0")
    with pytest.raises(NoComparableTable, match="geliri sıfırdan büyük"):
        compare_report_periods(make_report(zero_base_revenue), request(metric="gross_margin"))
    conflicting = MARGIN_TABLE.replace("429.110", "429.111")
    with pytest.raises(ConflictingTables):
        compare_report_periods(make_report(MARGIN_TABLE, conflicting), request(metric="gross_margin"))
