import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from financial_analyst.api import app
from financial_analyst.documents import Report, ReportChunk, ReportStore
from financial_analyst.search_ranking import rank_anchors
from financial_analyst.verified_answers import answer_from_table


KOC_QUESTION = (
    "Koç Holding’in 2024 yılı konsolide geliri nedir? "
    "İstenen tutarı tek bir değer olarak milyon TL cinsinden yaz."
)
KOC_TABLE = "Konsolide Gelir Tablosu\n(milyon TL) 2025 2024\nGelirler 2.757.295 3.033.955"
KOC_PROFIT_TABLE = (
    "Konsolide Gelir Tablosu\n(milyon TL) 2024 2025\n"
    "Gelirler 3.033.955 2.757.295\n"
    "Ticari faaliyetlerden brüt kâr 294.516 299.396\n"
    "Finans sektörü faaliyetlerinden brüt kâr 134.594 169.958\n"
    "Brüt kâr 429.110 469.354\n"
    "Esas faaliyet kârı 114.356 117.608\n"
    "Dönem kârı/zararı (6.922) 34.628\n"
    "Dönem kârı/zararı - Ana ortaklık payları 1.709 22.001"
)
REFERENCE_SET = Path(__file__).resolve().parents[1] / "evals/financial_qa.json"
REFERENCE_CASES = {
    case["id"]: case["question"] for case in json.loads(REFERENCE_SET.read_text(encoding="utf-8"))["cases"]
}
TUPRAS_COVER = "TÜRKİYE PETROL RAFİNERİLERİ A.Ş."
TUPRAS_INCOME_STATEMENT = (
    "KONSOLİDE KAR VEYA ZARAR TABLOLARI\n"
    "Tutarlar aksi belirtilmedikçe bin Türk Lirası\n"
    "1 Ocak –\n31 Aralık 2025\n1 Ocak –\n31 Aralık 2024\n"
    "Hasılat 830.356.131 1.060.729.904\n"
    "Esas faaliyet karı (zararı) 41.646.897 46.741.489\n"
    "Sürdürülen faaliyetler dönem karı (zararı) 29.872.672 24.913.512\n"
)
TUPRAS_PROFIT_DISTRIBUTION = (
    "Dönem karının (zararının) dağılımı:\n"
    "Kontrol gücü olmayan paylar 349.489 940.437\n"
    "Ana ortaklık payları 29.523.183 23.973.075"
)
TUPRAS_BALANCE_SHEET = (
    "KONSOLİDE FİNANSAL DURUM TABLOLARI\n"
    "Tutarlar aksi belirtilmedikçe bin Türk Lirası\n"
    "Varlıklar Notlar 31 Aralık 2025 31 Aralık 2024\n"
    "Toplam dönen varlıklar 259.476.846 240.560.646\n"
    "Toplam varlıklar 591.973.843 594.416.601"
)
TUPRAS_CASH_FLOW = (
    "KONSOLİDE NAKİT AKIŞ TABLOLARI\n"
    "Tutarlar aksi belirtilmedikçe bin Türk Lirası\n"
    "1 Ocak - 1 Ocak -\nNotlar 31 Aralık 2025 31 Aralık 2024\n"
    "İşletme faaliyetlerinden nakit akışları 49.464.734 46.166.957\n"
    "Faaliyetlerden elde edilen nakit akışları 52.895.151 52.645.031\n"
    "Yatırım faaliyetlerinden kaynaklanan nakit akışları (19.416.379) (15.563.652)"
)


def make_report(*texts: str) -> Report:
    chunks = [ReportChunk(index, text, []) for index, text in enumerate(texts, 1)]
    return Report("verified-test", "report.pdf", len(texts), "embeddinggemma", chunks)


def test_hybrid_search_finds_relevant_financial_term_and_year_beyond_vector_cutoff():
    texts = [
        "Yönetim kurulu üye bilgileri",
        "Şirket stratejisi ve iş modeli",
        "2025 yılı faaliyet alanları",
        "Kurumsal yönetim ve sürdürülebilirlik",
        "2024 Hasılat 3.033.955 milyon TL",
        "2025 Hasılat 2.757.295 milyon TL",
    ]
    report = make_report(*texts)
    similarity = [1.0, 0.9, 0.8, 0.7, 0.1, 0.1]
    rank = rank_anchors(report.chunks, "2025 yılı konsolide geliri ne kadar?", similarity)
    assert rank[0] == 5
    assert 0 in rank  # Preserve a candidate for semantic matches outside literal terms.
    assert len(rank) == 4
    assert rank_anchors(report.chunks, "İklim riski?", similarity) == [0, 1, 2, 3]


def test_verified_value_uses_requested_year_and_streams_the_source_without_model_calls(tmp_path, monkeypatch):
    monkeypatch.setenv("FINANCIAL_ANALYST_DATA_DIR", str(tmp_path))
    report = make_report("Koç Holding 2025 Faaliyet Raporu", KOC_TABLE)
    ReportStore().save(report)

    def unexpected_model(*args, **kwargs):
        pytest.fail("A verified table answer should not call Ollama.")

    monkeypatch.setattr("financial_analyst.rag.embed_texts", unexpected_model)
    monkeypatch.setattr("financial_analyst.rag.select_report_sources", unexpected_model)
    monkeypatch.setattr("financial_analyst.rag.answer_report_question", unexpected_model)
    payload = {"document_id": report.document_id, "question": KOC_QUESTION}
    with TestClient(app) as client:
        response = client.post("/questions", json=payload)
        assert response.status_code == 200
        assert "3.033.955 milyon TL [S1]" in response.json()["answer"]
        source, = response.json()["sources"]
        assert source["page_number"] == 2
        assert "(milyon TL) 2025 2024" in source["excerpt"]
        assert "Gelirler 2.757.295 3.033.955" in source["excerpt"]
        stream = client.post("/questions/stream", json=payload)
        events = [json.loads(line) for line in stream.iter_lines()]
        assert events[-1]["response"] == response.json()
        assert events[-1]["trace"]["model_call_count"] == 0
        assert [event["node"] for event in events if event["type"] == "step_started"] == [
            "verified_table_answer",
        ]


def test_ambiguous_or_out_of_scope_questions_keep_the_existing_rag_path():
    report = make_report("Koç Holding 2025 Faaliyet Raporu", KOC_TABLE)
    assert answer_from_table(report, KOC_QUESTION.replace("Koç Holding’in", "Tüpraş’ın")) is None
    assert answer_from_table(report, KOC_QUESTION.replace("2024", "1901")) is None
    assert answer_from_table(report, KOC_QUESTION.replace("milyon TL", "bin TL")) is None
    assert answer_from_table(report, "Koç Holding’in 2024 ve 2025 gelirini karşılaştır.") is None
    conflict = make_report(
        "Koç Holding 2025 Faaliyet Raporu", KOC_TABLE, KOC_TABLE.replace("3.033.955", "3.000.000"),
    )
    assert answer_from_table(conflict, KOC_QUESTION) is None
    english = make_report("Consolidated Income Statement\n(million USD) 2024 2025\nRevenue 1,250 1,880")
    assert answer_from_table(english, "2024 yılı konsolide geliri nedir?") is None


def test_stream_falls_back_to_rag_when_the_year_has_no_verified_table(tmp_path, monkeypatch):
    monkeypatch.setenv("FINANCIAL_ANALYST_DATA_DIR", str(tmp_path))
    report = make_report("Koç Holding 2025 Faaliyet Raporu", KOC_TABLE)
    ReportStore().save(report)
    monkeypatch.setattr(
        "financial_analyst.rag.retrieve_chunks", lambda report, question: report.chunks[-1:],
    )
    monkeypatch.setattr("financial_analyst.rag.select_report_sources", lambda *args: '{"source_id":"S1"}')
    monkeypatch.setattr(
        "financial_analyst.rag.answer_report_question",
        lambda *args, **kwargs: '{"a_evidence":[],"b_answer":"Bulunamadı","c_answerable":false}',
    )
    with TestClient(app) as client:
        response = client.post("/questions/stream", json={
            "document_id": report.document_id, "question": KOC_QUESTION.replace("2024", "1901"),
        })
    events = [json.loads(line) for line in response.iter_lines()]
    assert events[-1]["trace"]["outcome"] == "insufficient_information"
    assert events[-1]["response"]["sources"] == []
    assert [event["node"] for event in events if event["type"] == "step_started"] == [
        "verified_table_answer", "retrieve_sources", "select_source", "generate_answer", "validate_answer",
    ]


def test_split_annual_header_and_operating_profit_use_turkish_units():
    report = make_report(
        "TÜRKİYE PETROL RAFİNERİLERİ A.Ş.",
        "KONSOLİDE KAR VEYA ZARAR TABLOLARI\n"
        "Tutarlar aksi belirtilmedikçe bin Türk Lirası\n"
        "1 Ocak –\n31 Aralık 2025\n1 Ocak –\n31 Aralık 2024\n"
        "Esas faaliyet karı (zararı) 41.646.897 46.741.489\n"
        "Net parasal pozisyon kazançları 25 (3.476.147) (19.087.666)",
    )
    answer, sources = answer_from_table(report, "Tüpraş’ın 2025 yılı konsolide esas faaliyet kârı kaç bin TL?")
    assert "41.646.897 bin TL" in answer
    assert "31 Aralık 2025\n1 Ocak –\n31 Aralık 2024" in sources[0]["excerpt"]


@pytest.mark.parametrize(
    "case_id,value,source_row",
    [
        ("koc_gross_profit_2025", "469.354", "Brüt kâr 429.110 469.354"),
        ("koc_group_profit_2025", "34.628", "Dönem kârı/zararı (6.922) 34.628"),
        ("koc_group_loss_2024", "-6.922", "Dönem kârı/zararı (6.922) 34.628"),
        ("koc_parent_profit_2025", "22.001", "Dönem kârı/zararı - Ana ortaklık payları 1.709 22.001"),
    ],
)
def test_koc_profit_reference_questions_use_the_correct_row_without_ollama(
    case_id, value, source_row, tmp_path, monkeypatch,
):
    monkeypatch.setenv("FINANCIAL_ANALYST_DATA_DIR", str(tmp_path))
    report = make_report("Koç Holding 2025 Faaliyet Raporu", KOC_PROFIT_TABLE)
    ReportStore().save(report)
    question = REFERENCE_CASES[case_id]
    with TestClient(app) as client:
        response = client.post("/questions", json={"document_id": report.document_id, "question": question})
        assert response.status_code == 200
        body = response.json()
        trace = client.get(f"/question-runs/{response.headers['X-Run-ID']}").json()
    assert f"{value} milyon TL [S1]" in body["answer"]
    assert [step["node"] for step in trace["steps"]] == ["verified_table_answer"]
    assert trace["model_call_count"] == 0
    source, = body["sources"]
    assert source["page_number"] == 2
    assert source["excerpt"].splitlines() == ["(milyon TL) 2024 2025", source_row]


def test_short_parent_profit_label_requires_distribution_context():
    question = REFERENCE_CASES["tupras_parent_profit_2025"]
    report = make_report(TUPRAS_COVER, TUPRAS_INCOME_STATEMENT + TUPRAS_PROFIT_DISTRIBUTION)
    answer, sources = answer_from_table(report, question)
    assert "29.523.183 bin TL [S1]" in answer
    assert "Dönem karının (zararının) dağılımı:" in sources[0]["excerpt"]
    unverified = make_report(TUPRAS_COVER, TUPRAS_INCOME_STATEMENT + TUPRAS_PROFIT_DISTRIBUTION.splitlines()[-1])
    assert answer_from_table(unverified, question) is None


@pytest.mark.parametrize("question,expected,numerator", [
    ("2025 yılı esas faaliyet kâr marjı yüzde kaç?", "%4,27", "117.608 milyon TL"),
    ("2025 yılı net kâr marjı yüzde kaç?", "%1,26", "34.628 milyon TL"),
    ("2024 yılı net kâr marjı yüzde kaç?", "%-0,23", "-6.922 milyon TL"),
])
def test_koc_margins_choose_the_correct_numerator(question, expected, numerator):
    report = make_report("Koç Holding", KOC_PROFIT_TABLE)
    answer, sources = answer_from_table(report, question)
    assert expected in answer and numerator in answer
    assert [source["source_id"] for source in sources] == ["S1", "S2"]


def test_tupras_net_margin_cites_the_reconciled_group_profit(tmp_path, monkeypatch):
    monkeypatch.setenv("FINANCIAL_ANALYST_DATA_DIR", str(tmp_path))
    report = make_report(TUPRAS_COVER, TUPRAS_INCOME_STATEMENT + TUPRAS_PROFIT_DISTRIBUTION)
    ReportStore().save(report)
    with TestClient(app) as client:
        response = client.post("/questions", json={
            "document_id": report.document_id,
            "question": "Tüpraş’ın 2025 yılı net kâr marjı yüzde kaç?",
        })
        assert response.status_code == 200
        trace = client.get(f"/question-runs/{response.headers['X-Run-ID']}").json()
    result = response.json()
    assert "%3,60" in result["answer"]
    assert "29.872.672 bin TL dönem kârı/zararı [S1]" in result["answer"]
    assert "830.356.131 bin TL gelir [S2]" in result["answer"]
    assert "Ana ortaklık payları 29.523.183 23.973.075" in result["sources"][0]["excerpt"]
    assert "Kontrol gücü olmayan paylar 349.489 940.437" in result["sources"][0]["excerpt"]
    assert trace["model_call_count"] == 0
    assert [step["node"] for step in trace["steps"]] == ["verified_table_answer"]


@pytest.mark.parametrize("distribution", [
    "",
    TUPRAS_PROFIT_DISTRIBUTION.replace("Kontrol gücü olmayan paylar 349.489 940.437\n", ""),
    TUPRAS_PROFIT_DISTRIBUTION.replace("940.437", "940.438"),
    "Durdurulan faaliyetler dönem kârı 100 100\n" + TUPRAS_PROFIT_DISTRIBUTION,
])
def test_continuing_operations_need_complete_matching_distribution(distribution):
    report = make_report(TUPRAS_COVER, TUPRAS_INCOME_STATEMENT + distribution)
    assert answer_from_table(report, "2025 yılı net kâr marjı yüzde kaç?") is None


def test_profit_verification_rejects_other_statements_and_conflicting_income_rows():
    cover = "Koç Holding 2025 Faaliyet Raporu"
    group_question = REFERENCE_CASES["koc_group_profit_2025"]
    parent_question = REFERENCE_CASES["koc_parent_profit_2025"]
    gross_question = REFERENCE_CASES["koc_gross_profit_2025"]
    for question in (gross_question, group_question, parent_question):
        balance_sheet = KOC_PROFIT_TABLE.replace("Konsolide Gelir Tablosu", "Konsolide Bilanço")
        assert answer_from_table(make_report(cover, balance_sheet), question) is None
        assert answer_from_table(make_report(cover, KOC_PROFIT_TABLE), question.replace("milyon", "bin")) is None
    assert answer_from_table(make_report(cover, KOC_PROFIT_TABLE.rsplit("\n", 1)[0]), parent_question) is None
    assert answer_from_table(
        make_report(cover, KOC_PROFIT_TABLE, KOC_PROFIT_TABLE.replace("34.628", "34.629")),
        group_question,
    ) is None


def test_gross_profit_does_not_use_segment_rows_or_conflicting_totals():
    cover = "Koç Holding 2025 Faaliyet Raporu"
    question = REFERENCE_CASES["koc_gross_profit_2025"]
    sector_rows = KOC_PROFIT_TABLE.replace("Brüt kâr 429.110 469.354\n", "")

    assert answer_from_table(make_report(cover, sector_rows), question) is None
    assert answer_from_table(make_report(
        cover, KOC_PROFIT_TABLE, KOC_PROFIT_TABLE.replace("469.354", "470.354"),
    ), question) is None


def test_gross_margin_answers_with_both_sources_and_no_model_calls(tmp_path, monkeypatch):
    monkeypatch.setenv("FINANCIAL_ANALYST_DATA_DIR", str(tmp_path))
    report = make_report("Koç Holding 2025 Faaliyet Raporu", KOC_PROFIT_TABLE)
    ReportStore().save(report)
    payload = {
        "document_id": report.document_id,
        "question": "Koç Holding’in 2025 yılı konsolide brüt kâr marjı yüzde kaç?",
    }
    with TestClient(app) as client:
        response = client.post("/questions", json=payload)
        assert response.status_code == 200
        trace = client.get(f"/question-runs/{response.headers['X-Run-ID']}").json()
        stream = client.post("/questions/stream", json=payload)
    result = response.json()
    assert "%17,02" in result["answer"]
    assert "469.354 milyon TL brüt kâr [S1]" in result["answer"]
    assert "2.757.295 milyon TL gelir [S2]" in result["answer"]
    assert [(source["source_id"], source["page_number"]) for source in result["sources"]] == [
        ("S1", 2), ("S2", 2),
    ]
    assert "Brüt kâr 429.110 469.354" in result["sources"][0]["excerpt"]
    assert "Gelirler 3.033.955 2.757.295" in result["sources"][1]["excerpt"]
    assert trace["model_call_count"] == 0
    assert [step["node"] for step in trace["steps"]] == ["verified_table_answer"]
    completed = json.loads(stream.text.splitlines()[-1])
    assert completed["response"] == result
    assert completed["trace"]["model_call_count"] == 0


@pytest.mark.parametrize("gross_cell,expected", [("(25)", "%-12,50"), ("2,01", "%1,01"), ("0", "%0,00")])
def test_gross_margin_preserves_sign_and_rounds_percentage(gross_cell, expected):
    report = make_report(
        "Rapor",
        f"Konsolide Gelir Tablosu\n(bin TL) 2025 2024\nHasılat 200 180\nBrüt kâr {gross_cell} 20,5",
    )
    answer, _ = answer_from_table(report, "2025 yılı brüt kâr marjı nedir?")
    assert expected in answer


def test_gross_margin_requires_positive_revenue_and_compatible_rows():
    question = "2025 yılı konsolide brüt kâr marjı nedir?"
    for invalid_table in (
        KOC_PROFIT_TABLE.replace("2.757.295", "0"),
        KOC_PROFIT_TABLE.replace("2.757.295", "(2.757.295)"),
        KOC_PROFIT_TABLE.replace("Gelirler", "Gelirler (bin TL)"),
        KOC_PROFIT_TABLE.replace("2024 2025", "2023 2024"),
    ):
        assert answer_from_table(make_report("Rapor", invalid_table), question) is None
    gross_only = KOC_PROFIT_TABLE.replace("Gelirler 3.033.955 2.757.295\n", "")
    revenue_only = KOC_PROFIT_TABLE.replace("Brüt kâr 429.110 469.354\n", "")
    assert answer_from_table(make_report("Rapor", gross_only, revenue_only), question) is None
    conflict = KOC_PROFIT_TABLE.replace("469.354", "480.000")
    assert answer_from_table(make_report("Rapor", KOC_PROFIT_TABLE, conflict), question) is None


def test_gross_loss_uses_year_column_and_preserves_reported_sign_and_scale():
    report = make_report(
        "Rapor",
        "KONSOLİDE KAR VEYA ZARAR TABLOLARI\n"
        "Tutarlar aksi belirtilmedikçe bin Türk Lirası\n"
        "1 Ocak –\n31 Aralık 2025\n1 Ocak –\n31 Aralık 2024\n"
        "Brüt kar (zarar) (1.234) 2.345",
    )
    answer, sources = answer_from_table(report, "2025 yılı brüt zararı kaç bin TL?")
    assert "-1.234 bin TL [S1]" in answer
    assert "Brüt kar (zarar) (1.234) 2.345" in sources[0]["excerpt"]


@pytest.mark.parametrize(
    "case_id,page,amount,row",
    [
        ("tupras_total_assets_2025", 2, "591.973.843", "Toplam varlıklar 591.973.843 594.416.601"),
        ("tupras_cash_flow_2025", 3, "49.464.734", "İşletme faaliyetlerinden nakit akışları 49.464.734 46.166.957"),
    ],
)
def test_tupras_balance_sheet_and_cash_flow_answer_the_reference_questions(
    case_id, page, amount, row, tmp_path, monkeypatch,
):
    monkeypatch.setenv("FINANCIAL_ANALYST_DATA_DIR", str(tmp_path))
    report = make_report(TUPRAS_COVER, TUPRAS_BALANCE_SHEET, TUPRAS_CASH_FLOW)
    ReportStore().save(report)
    with TestClient(app) as client:
        result = client.post("/questions", json={
            "document_id": report.document_id, "question": REFERENCE_CASES[case_id],
        })
        assert result.status_code == 200
        trace = client.get(f"/question-runs/{result.headers['X-Run-ID']}").json()
    answer = result.json()
    assert f"{amount} bin TL [S1]" in answer["answer"]
    source, = answer["sources"]
    assert source["page_number"] == page
    assert row in source["excerpt"]
    assert "31 Aralık 2025 31 Aralık 2024" in source["excerpt"]
    assert [step["node"] for step in trace["steps"]] == ["verified_table_answer"]
    assert trace["model_call_count"] == 0


@pytest.mark.parametrize(
    "case_id,table,original,replacement",
    [
        ("tupras_total_assets_2025", TUPRAS_BALANCE_SHEET, "31 Aralık", "30 Eylül"),
        ("tupras_total_assets_2025", TUPRAS_BALANCE_SHEET, "KONSOLİDE FİNANSAL DURUM TABLOLARI", "Bölümlere göre raporlama"),
        ("tupras_total_assets_2025", TUPRAS_BALANCE_SHEET, "bin Türk Lirası", "milyon Türk Lirası"),
        ("tupras_total_assets_2025", TUPRAS_BALANCE_SHEET, "Toplam varlıklar", "Toplam"),
        ("tupras_cash_flow_2025", TUPRAS_CASH_FLOW, "1 Ocak - 1 Ocak -", "1 Nisan - 1 Ocak -"),
        ("tupras_cash_flow_2025", TUPRAS_CASH_FLOW, "İşletme faaliyetlerinden nakit akışları", "Nakit ve nakit benzerleri"),
    ],
)
def test_dated_statement_checks_reject_unsupported_rows_headers_and_units(case_id, table, original, replacement):
    report = make_report(TUPRAS_COVER, table.replace(original, replacement))
    assert answer_from_table(report, REFERENCE_CASES[case_id]) is None
