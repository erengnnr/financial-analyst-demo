from hashlib import sha256
from io import BytesIO
import json
import sqlite3

from fastapi.testclient import TestClient
import httpx
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
import pytest

from financial_analyst.api import app
from financial_analyst import official_reports
from financial_analyst.documents import Report, ReportChunk, ReportStore, extract_pdf_chunks
from financial_analyst.llm import _request_chat
from financial_analyst.rag import INSUFFICIENT_INFORMATION, retrieve_chunks, _select_answer_sources, GroundedAnswer


def make_pdf(pages: list[str], text_matrix: str = "1 0 0 1 72 720") -> bytes:
    writer = PdfWriter()
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    for text in pages:
        page = writer.add_blank_page(width=612, height=792)
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})
        })
        stream = DecodedStreamObject()
        stream.set_data(
            f"BT /F1 12 Tf {text_matrix} Tm ({text}) Tj ET".encode("ascii")
        )
        page[NameObject("/Contents")] = writer._add_object(stream)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("FINANCIAL_ANALYST_DATA_DIR", str(tmp_path))
    # Answer-validation tests supply all candidates; selection has dedicated tests below.
    monkeypatch.setattr(
        "financial_analyst.rag._select_answer_sources",
        lambda question, sources: sources,
    )
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def ollama_mock(monkeypatch):
    client_class = httpx.Client

    def install(handler):
        def factory(*args, **kwargs):
            return client_class(
                *args, transport=httpx.MockTransport(handler), **kwargs
            )
        monkeypatch.setattr(httpx, "Client", factory)
    return install


def embedding_response(request):
    inputs = json.loads(request.content)["input"]
    vectors = [[0.0, 1.0] if "risk" in text.lower() else [1.0, 0.0] for text in inputs]
    return httpx.Response(200, json={"embeddings": vectors})


def test_web_can_list_existing_reports_without_loading_vectors(client):
    assert client.get("/documents").json() == []
    store = ReportStore()
    store.save(Report("first", "first.pdf", 5, "embeddinggemma", [ReportChunk(3, "Revenue", [1.0])]))
    store.save(Report("second", "second.pdf", 4, "embeddinggemma", [ReportChunk(2, "Costs", [1.0])]))

    response = client.get("/documents")

    assert response.status_code == 200
    assert response.json() == [
        {"document_id": "second", "filename": "second.pdf", "page_count": 4, "chunk_count": 1},
        {"document_id": "first", "filename": "first.pdf", "page_count": 5, "chunk_count": 1},
    ]
    page = client.get("/")
    assert "Finansal rapor analizi" in page.text
    assert page.headers["Cache-Control"] == "no-store"
    for asset in ("analyst.css", "analyst.js"):
        response = client.get(f"/assets/{asset}")
        assert response.status_code == 200
        version = sha256(response.content).hexdigest()[:16]
        assert f'"assets/{asset}?v={version}"' in page.text
        assert client.get(f"/assets/{asset}?v={version}").content == response.content


def test_delete_report_removes_only_selected_copy_and_keeps_catalog(client, monkeypatch):
    store = ReportStore()
    filename = "annual.pdf"
    store.save(Report("old-copy", filename, 1, "embeddinggemma", [ReportChunk(1, "Old data", [1.0])]))
    store.save(Report("new-copy", filename, 1, "embeddinggemma", [ReportChunk(1, "Revenue", [1.0])]))
    source = official_reports._kap_source(
        "PGSUS", 2025, "annual_financial", "Pegasus 2025", "2026-03-03", 1567000, "a" * 32,
    )
    store.save_discovered_sources([source])
    assert store.record_official(source, "new-copy", None) is not None

    assert client.delete("/documents/new-copy").status_code == 204
    assert client.delete("/documents/new-copy").status_code == 204
    assert [report["document_id"] for report in client.get("/documents").json()] == ["old-copy"]
    assert store.get("new-copy") is None
    assert store.get_official(source.candidate_id) is None
    assert store.record_official(source, "new-copy", None) is None
    assert store.list_discovered_sources("PGSUS") == [source]
    assert client.get(f"/official-reports/{source.candidate_id}/pdf").status_code == 404
    assert client.post("/questions", json={"document_id": "new-copy", "question": "Hasılat?"}).status_code == 404

    monkeypatch.setattr(official_reports, "download_official_pdf", lambda report: make_pdf(["Revenue"]))
    monkeypatch.setattr("financial_analyst.rag.embed_texts", lambda texts: [[1.0] for _ in texts])
    imported = client.post("/official-reports/import", json={
        "candidate_id": source.candidate_id, "company": source.company,
        "year": source.year, "report_type": source.report_type,
    })
    assert imported.status_code == 200
    assert imported.json()["document_id"] not in {"old-copy", "new-copy"}


def test_web_uses_a_new_script_url_when_script_content_changes(client, tmp_path, monkeypatch):
    monkeypatch.setattr("financial_analyst.api.WEB_DIRECTORY", tmp_path)
    (tmp_path / "index.html").write_text(
        '<link href="assets/analyst.css"><script src="assets/analyst.js"></script>',
        encoding="utf-8",
    )
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "analyst.css").write_text("body {}", encoding="utf-8")
    script = assets / "analyst.js"
    script.write_bytes(b"// old script")
    before = client.get("/").text
    script.write_bytes(b"// new script")
    after = client.get("/").text

    old_version = sha256(b"// old script").hexdigest()[:16]
    new_version = sha256(b"// new script").hexdigest()[:16]
    assert f'"assets/analyst.js?v={old_version}"' in before
    assert f'"assets/analyst.js?v={new_version}"' in after


@pytest.mark.parametrize("already_uploaded", [False, True])
def test_official_import_is_discoverable_and_idempotent(client, monkeypatch, already_uploaded):
    company_pdf = "https://cdn.koc.com.tr/cmscontainer/kocholding/media/koc/annual25.pdf"
    entries = [
        {"Title": "2025 Yıllık Faaliyet Raporu", "Date": "2026-02-25T08:14:40", "ViewLink": company_pdf},
        {"Title": "2025 3. Çeyrek Ara Dönem Faaliyet Raporu", "ViewLink": company_pdf.replace("annual", "q3")},
    ]
    source_data = {
        "props": {"pageProps": {"initialReduxState": {"investorDetail": {
            "Sections": [{"Tabs": [{
                "Title": "Faaliyet Raporları",
                "FolderItems": [{"Year": 2025, "Folders": entries}],
            }]}],
        }}}},
    }
    archive = f'<script type="application/json" id="__NEXT_DATA__">{json.dumps(source_data)}</script>'.encode()
    pdf = make_pdf(["Revenue 1000 TRY."])
    fetches = []
    index_calls = []

    def fetch(url, purpose):
        fetches.append((url, purpose))
        return archive if purpose == "archive" else pdf

    def embed(texts):
        index_calls.append(texts)
        return [[1.0] for text in texts]

    monkeypatch.setattr(official_reports, "_fetch_content", fetch)
    monkeypatch.setattr("financial_analyst.rag.embed_texts", embed)
    original_id = None
    if already_uploaded:
        page_count, chunks = extract_pdf_chunks(pdf)
        for chunk in chunks:
            chunk.embedding = [1.0]
        original_id = "uploaded"
        ReportStore().save(Report(original_id, "old.pdf", page_count, "embeddinggemma", chunks))

    query = {"company": "Koç Holding", "year": 2025, "report_type": "annual_activity"}
    result = client.get("/official-reports", params=query)
    assert result.status_code == 200
    company_source, kap_source = result.json()
    assert company_source["pdf_url"] == company_pdf
    assert company_source["publication_date"] == "2026-02-25"
    assert kap_source["provider"] == "KAP"
    fetched = client.get("/official-reports", params={**query, "report_type": "q3_activity"})
    assert [item["pdf_url"] for item in fetched.json()] == [company_pdf.replace("annual", "q3")]

    request = {**query, "candidate_id": company_source["candidate_id"]}
    imported = client.post("/official-reports/import", json=request)
    assert imported.status_code == 200
    first = imported.json()
    assert first["reused"] is already_uploaded
    if already_uploaded:
        assert first["document_id"] == original_id
    assert len(index_calls) == (0 if already_uploaded else 1)
    assert first["official_source"] == company_source

    fetches.clear()
    repeated = client.post("/official-reports/import", json=request).json()
    assert repeated["reused"] is True
    assert repeated["document_id"] == first["document_id"]
    assert fetches == []
    assert client.post("/official-reports/import", json={**request, "year": 2024}).status_code == 404
    assert [row["document_id"] for row in client.get("/documents").json()] == [first["document_id"]]


def test_official_download_rejects_redirect_outside_official_hosts(monkeypatch):
    client_class = httpx.Client
    visited = []

    def redirect(request):
        visited.append(request.url.host)
        return httpx.Response(302, headers={"Location": "http://127.0.0.1:8000/private"})

    monkeypatch.setattr(
        httpx, "Client", lambda **kwargs: client_class(transport=httpx.MockTransport(redirect), **kwargs),
    )
    with pytest.raises(official_reports.OfficialSourceUnavailable, match="doğrulanamadı"):
        official_reports._fetch_content(official_reports.KOC_ARCHIVE, "archive")
    assert visited == ["www.koc.com.tr"]


def test_kap_import_reads_a_wrapped_pdf(client, monkeypatch):
    query = {"company": "KCHOL", "year": 2025, "report_type": "annual_financial"}
    source = client.get("/official-reports", params=query).json()[0]
    pdf = make_pdf(["Revenue 1000 TRY."])
    header = bytes.fromhex("aced0005757200025b42acf317f8060854e00200007870")
    body = header + len(pdf).to_bytes(4, "big") + pdf
    monkeypatch.setattr(official_reports, "_fetch_content", lambda url, purpose: body[:-1])
    monkeypatch.setattr("financial_analyst.rag.embed_texts", lambda texts: [[1.0] for _ in texts])
    request = {**query, "candidate_id": source["candidate_id"]}
    invalid = client.post("/official-reports/import", json=request)
    assert invalid.status_code == 502
    assert client.get("/documents").json() == []

    monkeypatch.setattr(official_reports, "_fetch_content", lambda url, purpose: body)
    valid = client.post("/official-reports/import", json=request)
    assert valid.status_code == 200
    assert valid.json()["page_count"] == 1
    assert valid.json()["official_source"]["provider"] == "KAP"
    viewed = client.get(f"/official-reports/{source['candidate_id']}/pdf")
    assert viewed.headers["content-type"] == "application/pdf"
    assert viewed.content == pdf


def test_aselsan_catalog_distinguishes_company_period_and_report_type(client, monkeypatch):
    def unexpected_fetch(url, purpose):
        pytest.fail("KAP katalog araması PDF indirmeden adayları döndürmeli.")

    monkeypatch.setattr(official_reports, "_fetch_content", unexpected_fetch)
    query = {"company": "ASELSAN", "year": 2025, "report_type": "annual_financial"}
    records = [
        (2024, "annual_financial", 1395801, "2025-02-25"),
        (2025, "annual_financial", 1561039, "2026-02-24"),
        (2025, "annual_activity", 1561038, "2026-02-24"),
        (2026, "q3_financial", 1688432, "2026-10-27"),
        (2026, "q3_activity", 1688437, "2026-10-27"),
    ]
    for year, report_type, notice, published in records:
        result = client.get("/official-reports", params={**query, "year": year, "report_type": report_type})
        assert result.status_code == 200
        source, = result.json()
        assert (source["company"], source["year"], source["report_type"], source["provider"]) == (
            "ASELS", year, report_type, "KAP",
        )
        assert source["publication_date"] == published
        assert source["source_url"] == f"https://www.kap.org.tr/tr/Bildirim/{notice}"
        assert official_reports._allowed_url(source["pdf_url"], "pdf")
        by_ticker = client.get("/official-reports", params={
            "company": "ASELS", "year": year, "report_type": report_type,
        })
        assert by_ticker.json() == [source]

    for changes in ({"company": "Acıselsan"}, {"year": 2026}, {"report_type": "q3_financial"}):
        assert client.get("/official-reports", params={**query, **changes}).json() == []


def test_aselsan_import_reuses_its_source_and_rejects_other_company(client, monkeypatch):
    query = {"company": "ASELS", "year": 2025, "report_type": "annual_financial"}
    source, = client.get("/official-reports", params=query).json()
    pdf = make_pdf(["Report for ASELSAN."])
    downloads = []

    def fetch(url, purpose):
        downloads.append((url, purpose))
        return pdf

    monkeypatch.setattr(official_reports, "_fetch_content", fetch)
    monkeypatch.setattr("financial_analyst.rag.embed_texts", lambda texts: [[1.0] for _ in texts])
    payload = {**query, "candidate_id": source["candidate_id"]}
    assert client.post("/official-reports/import", json={**payload, "company": "KCHOL"}).status_code == 404
    imported = client.post("/official-reports/import", json=payload)
    assert imported.status_code == 200
    assert imported.json()["official_source"] == source
    assert imported.json()["reused"] is False
    repeated = client.post("/official-reports/import", json={
        **payload, "company": "Aselsan Elektronik Sanayi ve Ticaret A.Ş.",
    })
    assert repeated.status_code == 200
    assert repeated.json()["reused"] is True
    assert repeated.json()["document_id"] == imported.json()["document_id"]
    for changes in ({"company": "Koç Holding"}, {"year": 2024}, {"report_type": "annual_activity"}):
        assert client.post("/official-reports/import", json={**payload, **changes}).status_code == 404
    assert downloads == [(source["pdf_url"], "pdf")]


def test_chunks_preserve_physical_pages_and_overlap():
    text = "financial report " * 180
    count, chunks = extract_pdf_chunks(make_pdf(["Revenue 1000 TRY", "", text]))
    assert count == 3
    assert {chunk.page_number for chunk in chunks} == {1, 3}
    page_three = [chunk for chunk in chunks if chunk.page_number == 3]
    assert len(page_three) >= 2
    assert page_three[0].text[-180:] in page_three[1].text
    assert all(len(chunk.text) <= 1200 for chunk in chunks)


def test_answer_generation_order_survives_schema_key_sorting():
    # Reproduce Ollama's schema decode/re-encode without depending on insertion order.
    schema = json.loads(json.dumps(GroundedAnswer.model_json_schema(), sort_keys=True))
    assert list(schema["properties"]) == ["a_evidence", "b_answer", "c_answerable"]
    response = json.dumps({
        "a_evidence": [{"source_id": "S3", "quote": "Gelirler 120 100"}],
        "b_answer": "Gelir 100 milyon TL [S3].",
        "c_answerable": True,
    }, sort_keys=True)
    parsed = GroundedAnswer.model_validate_json(response)
    assert parsed.evidence[0].source_id == "S3"
    assert parsed.answer == "Gelir 100 milyon TL [S3]."
    assert parsed.answerable is True


@pytest.mark.parametrize("matrix", [
    "1 0 0 1 200 200",
    "0 1 -1 0 200 200",
    "-1 0 0 -1 200 200",
    "0 -1 1 0 200 200",
])
def test_text_in_all_four_orientations_is_retained(matrix):
    content = make_pdf(["Revenue 1000 TRY."], text_matrix=matrix)
    page_count, chunks = extract_pdf_chunks(content)
    assert page_count == 1
    assert chunks[0].page_number == 1
    assert "Revenue 1000 TRY." in chunks[0].text


def test_upload_persistence_retrieval_and_source_link(client, ollama_mock):
    chat_requests = []

    def handler(request):
        if request.url.path == "/api/embed":
            return embedding_response(request)
        payload = json.loads(request.content)
        chat_requests.append(payload)
        assert payload["think"] is False
        assert payload["model"] == "qwen3:4b-instruct-2507-q4_K_M"
        assert list(payload["format"]["properties"]) == ["a_evidence", "b_answer", "c_answerable"]
        assert payload["format"]["$defs"]["Evidence"]["properties"]["source_id"]["enum"] == ["S1", "S2"]
        return httpx.Response(200, json={
            "done_reason": "stop",
            "message": {
                "thinking": "Internal trace",
                "content": json.dumps({
                    "answer": "Raporda döviz kuru riski belirtilmiştir.",
                    "answerable": True,
                    "evidence": [{"source_id": "S1", "quote": "Risk: foreign exchange movements."}],
                }),
            },
        })

    ollama_mock(handler)
    response = client.post("/documents", files={
        "file": ("report.pdf", make_pdf([
            "Revenue 1000 TRY. Net income 200 TRY.",
            "Risk: foreign exchange movements.",
        ]), "application/pdf")
    })
    assert response.status_code == 201
    document_id = response.json()["document_id"]
    assert response.json()["page_count"] == 2
    assert ReportStore().get(document_id).filename == "report.pdf"

    # Uploading another report must not mix its evidence into this question.
    client.post("/documents", files={
        "file": ("other.pdf", make_pdf(["Risk: unrelated company secret."]), "application/pdf")
    })
    response = client.post("/questions", json={
        "document_id": document_id, "question": "What risk is described?"
    })
    assert response.status_code == 200
    assert response.json()["sources"][0]["page_number"] == 2
    assert response.json()["sources"][0]["filename"] == "report.pdf"
    assert "foreign exchange" in response.json()["sources"][0]["excerpt"]
    assert "Internal trace" not in response.text
    assert "unrelated company secret" not in json.dumps(chat_requests)


@pytest.mark.parametrize("content", [b"", b"invalid PDF", make_pdf([""])])
def test_unreadable_pdf_is_rejected(client, content):
    response = client.post("/documents", files={"file": ("test.pdf", content)})
    assert response.status_code == 422


def test_unknown_document_and_blank_question(client):
    assert client.post("/questions", json={
        "document_id": "missing", "question": "Revenue?"
    }).status_code == 404
    assert client.post("/questions", json={
        "document_id": "missing", "question": "   "
    }).status_code == 422


def test_search_exposes_retrieved_sources_without_chat(client, ollama_mock):
    calls = []

    def handler(request):
        calls.append(request.url.path)
        assert request.url.path == "/api/embed"
        return embedding_response(request)

    ollama_mock(handler)
    document_id = client.post("/documents", files={
        "file": ("report.pdf", make_pdf([
            "Revenue 1000 TRY.", "Risk: foreign exchange movements."
        ]))
    }).json()["document_id"]
    response = client.post("/search", json={
        "document_id": document_id, "question": "What risk is described?"
    })
    assert response.status_code == 200
    assert response.json()[0]["source_id"] == "S1"
    assert response.json()[0]["page_number"] == 2
    assert response.json()[0]["filename"] == "report.pdf"
    assert "foreign exchange" in response.json()[0]["excerpt"]
    assert calls == ["/api/embed", "/api/embed"]


def test_search_unknown_document_does_not_call_ollama(client, ollama_mock):
    def handler(request):
        pytest.fail("Search for an unknown document must return before HTTP calls.")

    ollama_mock(handler)
    response = client.post("/search", json={
        "document_id": "missing", "question": "Revenue?"
    })
    assert response.status_code == 404


def test_retrieval_keeps_table_rows_and_units_together(monkeypatch):
    # A footer scores above the data row, as in the reported failure.
    chunks = [
        ReportChunk(1, "Other page", [0.0, 1.0]),
        ReportChunk(2, "Revenue 2024 2025\nConsolidated 980 1240", [0.0, 1.0]),
        ReportChunk(2, "Amounts in millions of TRY.", [1.0, 0.0]),
        ReportChunk(3, "Another page", [0.0, 1.0]),
        ReportChunk(4, "Unrelated notes", [0.0, 1.0]),
    ]
    report = Report("test", "report.pdf", 4, "embeddinggemma", chunks)
    monkeypatch.setattr("financial_analyst.rag.embed_texts", lambda *a, **k: [[1, 0]])
    passages = retrieve_chunks(report, "Revenue and currency?")
    assert passages[0].page_number == 2
    assert "Consolidated 980 1240" in passages[0].text
    assert "millions of TRY" in passages[0].text
    assert "Other page" not in passages[0].text
    assert "Another page" not in passages[0].text
    assert sum(passage.page_number == 2 for passage in passages) == 1
    assert chunks[2].text == "Amounts in millions of TRY."
    assert chunks[2].embedding == [1.0, 0.0]


def test_neighbor_windows_merge_without_repeating_overlap(monkeypatch):
    # Build actual overlapping chunks using the same PDF extraction path.
    original = "Heading and financial table. " * 150
    count, chunks = extract_pdf_chunks(make_pdf([original]))
    assert len(chunks) > 3
    for chunk in chunks:
        chunk.embedding = [1.0, 0.0]
    report = Report("test", "report.pdf", count, "embeddinggemma", chunks)
    monkeypatch.setattr("financial_analyst.rag.embed_texts", lambda *a, **k: [[1, 0]])
    passages = retrieve_chunks(report, "Financial table?")
    assert len(passages) == 1
    assert passages[0].text == original.strip()


def test_question_failure_reports_exception_type(client, ollama_mock):
    ollama_mock(embedding_response)
    document_id = client.post("/documents", files={
        "file": ("report.pdf", make_pdf(["Revenue 1000 TRY."]))
    }).json()["document_id"]

    def handler(request):
        raise httpx.ReadTimeout("", request=request)

    ollama_mock(handler)
    response = client.post("/questions", json={
        "document_id": document_id, "question": "Revenue?"
    })
    assert response.status_code == 503
    assert response.json()["detail"].startswith("ReadTimeout:")


@pytest.mark.parametrize("vectors", [[], [[0, 0]], [[float("inf"), 1]]])
def test_invalid_embeddings_are_rejected_without_saving(client, ollama_mock, vectors):
    def handler(request):
        # Raw JSON allows the malformed non-finite number to reach validation.
        return httpx.Response(200, content=json.dumps({"embeddings": vectors}))
    ollama_mock(handler)
    response = client.post("/documents", files={
        "file": ("report.pdf", make_pdf(["Revenue 1000 TRY."]))
    })
    assert response.status_code == 503
    with sqlite3.connect(ReportStore().path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM reports").fetchone()[0] == 0


def test_partial_embedding_failure_does_not_save_report(client, ollama_mock):
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 2:
            return httpx.Response(500, json={"error": "model failed"})
        return embedding_response(request)

    ollama_mock(handler)
    response = client.post("/documents", files={
        "file": ("long.pdf", make_pdf(["report " * 3000]))
    })
    assert len(calls) == 2
    assert response.status_code == 503
    with sqlite3.connect(ReportStore().path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM reports").fetchone()[0] == 0


@pytest.mark.parametrize("source_ids,expected", [(["S99"], 503), ([], 200)])
def test_unknown_sources_and_missing_evidence(client, ollama_mock, source_ids, expected):
    def handler(request):
        if request.url.path == "/api/embed":
            return embedding_response(request)
        return httpx.Response(200, json={
            "done_reason": "stop",
            "message": {"content": json.dumps({
                "answerable": True,
                "evidence": [
                    {"source_id": source_id, "quote": "Revenue 1000 TRY."}
                    for source_id in source_ids
                ],
                "answer": "Unsupported statement",
            })},
        })
    ollama_mock(handler)
    document_id = client.post("/documents", files={
        "file": ("report.pdf", make_pdf(["Revenue 1000 TRY."]))
    }).json()["document_id"]
    response = client.post("/questions", json={
        "document_id": document_id, "question": "What was 2020 revenue?"
    })
    assert response.status_code == expected
    if not source_ids:
        assert response.json()["answer"] == INSUFFICIENT_INFORMATION
        assert response.json()["sources"] == []


def test_sources_are_derived_from_verified_evidence(client, ollama_mock):
    def handler(request):
        if request.url.path == "/api/embed":
            return embedding_response(request)
        prompt = json.loads(request.content)["messages"][-1]["content"]
        sources = json.loads(prompt.split("\n", 1)[1].split("\n\nSoru:", 1)[0])
        revenue_source = next(source["source_id"] for source in sources if "12 billion" in source["excerpt"])
        return httpx.Response(200, json={
            "done_reason": "stop",
            "message": {"content": json.dumps({
                "answerable": True,
                "evidence": [
                    {"source_id": source["source_id"], "quote": source["excerpt"]}
                    for source in reversed(sources)
                ],
                "answer": f"Gelir 12 milyar TRY [{revenue_source}].",
            })},
        })

    ollama_mock(handler)
    document_id = client.post("/documents", files={
        "file": ("report.pdf", make_pdf([
            "Amounts in TRY.", "Net consolidated revenue: 12 billion TRY.",
            "Amounts in millions of TRY.",
        ]))
    }).json()["document_id"]
    response = client.post("/questions", json={
        "document_id": document_id, "question": "Revenue?"
    })
    assert response.status_code == 200
    assert [source["source_id"] for source in response.json()["sources"]] == [
        "S1", "S2", "S3"
    ]
    assert any("12 billion" in source["excerpt"] for source in response.json()["sources"])


def test_unanswerable_decision_returns_standard_missing_information(client, ollama_mock):
    def handler(request):
        if request.url.path == "/api/embed":
            return embedding_response(request)
        return httpx.Response(200, json={
            "done_reason": "stop",
            "message": {"content": json.dumps({
                "answerable": False,
                "evidence": [{"source_id": "S1", "quote": "Revenue 1000 TRY."}],
                "answer": "The requested period is absent.",
            })},
        })

    ollama_mock(handler)
    document_id = client.post("/documents", files={
        "file": ("report.pdf", make_pdf(["Revenue 1000 TRY."]))
    }).json()["document_id"]
    response = client.post("/questions", json={
        "document_id": document_id, "question": "Revenue for an absent period?"
    })
    assert response.status_code == 200
    assert response.json()["answer"] == INSUFFICIENT_INFORMATION
    assert response.json()["sources"] == []


@pytest.mark.parametrize("selection", ['{"source_id":""}', '{"source_id":"S99"}', 'invalid'])
def test_invalid_source_selection_is_rejected(client, ollama_mock, monkeypatch, selection):
    ollama_mock(embedding_response)
    monkeypatch.setattr("financial_analyst.rag._select_answer_sources", _select_answer_sources)
    monkeypatch.setattr("financial_analyst.rag.select_report_sources", lambda *args: selection)
    document_id = client.post("/documents", files={
        "file": ("report.pdf", make_pdf(["Revenue 1000 TRY."]))
    }).json()["document_id"]
    response = client.post("/questions", json={
        "document_id": document_id, "question": "Revenue?"
    })
    assert response.status_code == 503


def test_answer_model_only_receives_selected_sources(client, ollama_mock, monkeypatch):
    monkeypatch.setattr("financial_analyst.rag._select_answer_sources", _select_answer_sources)
    monkeypatch.setattr(
        "financial_analyst.rag.select_report_sources",
        lambda *args: '{"source_id":"S2"}',
    )

    def handler(request):
        if request.url.path == "/api/embed":
            return embedding_response(request)
        payload = json.loads(request.content)
        assert "Statutory revenue" not in payload["messages"][-1]["content"]
        assert "Consolidated revenue" in payload["messages"][-1]["content"]
        assert payload["format"]["$defs"]["Evidence"]["properties"]["source_id"]["enum"] == ["S2"]
        return httpx.Response(200, json={
            "done_reason": "stop",
            "message": {"content": json.dumps({
                "answerable": True,
                "evidence": [{"source_id": "S2", "quote": "Consolidated revenue 900 TRY."}],
                "answer": "Consolidated revenue is 900 TRY [S2].",
            })},
        })

    ollama_mock(handler)
    document_id = client.post("/documents", files={
        "file": ("report.pdf", make_pdf([
            "Statutory revenue 100 TRY.", "Consolidated revenue 900 TRY."
        ]))
    }).json()["document_id"]
    response = client.post("/questions", json={
        "document_id": document_id, "question": "Revenue?"
    })
    assert response.status_code == 200
    assert [source["source_id"] for source in response.json()["sources"]] == ["S2"]


@pytest.mark.parametrize("mentioned_source", ["S99", "S2"])
def test_source_mentions_require_quoted_evidence(client, ollama_mock, mentioned_source):
    def handler(request):
        if request.url.path == "/api/embed":
            return embedding_response(request)
        return httpx.Response(200, json={
            "done_reason": "stop",
            "message": {"content": json.dumps({
                "answerable": True,
                "evidence": [{"source_id": "S1", "quote": "Revenue 1000 TRY."}],
                "answer": f"Gelir 12 milyar TL [{mentioned_source}].",
            })},
        })

    ollama_mock(handler)
    document_id = client.post("/documents", files={
        "file": ("report.pdf", make_pdf(["Revenue 1000 TRY.", "Another passage."]))
    }).json()["document_id"]
    response = client.post("/questions", json={
        "document_id": document_id, "question": "Revenue?"
    })
    assert response.status_code == 503
    assert "source without quoted evidence" in response.json()["detail"]


def test_quote_from_a_different_source_is_rejected(client, ollama_mock):
    def handler(request):
        if request.url.path == "/api/embed":
            return embedding_response(request)
        return httpx.Response(200, json={
            "done_reason": "stop",
            "message": {"content": json.dumps({
                "answerable": True,
                "evidence": [{"source_id": "S1", "quote": "Revenue 500 TRY."}],
                "answer": "Revenue 500 TRY [S1].",
            })},
        })

    ollama_mock(handler)
    document_id = client.post("/documents", files={
        "file": ("report.pdf", make_pdf(["Revenue 1000 TRY.", "Revenue 500 TRY."]))
    }).json()["document_id"]
    response = client.post("/questions", json={
        "document_id": document_id, "question": "Revenue?"
    })
    assert response.status_code == 503
    assert "quote that is absent" in response.json()["detail"]


@pytest.mark.parametrize("quote,expected", [
    ("Revenue 9999 TRY.", 503),
    ("Revenue 1000 TRY. Invented sentence.", 503),
    ("   ", 503),
    ("Revenue\n  1000   TRY.", 200),
])
def test_evidence_quote_must_occur_in_its_source(client, ollama_mock, quote, expected):
    def handler(request):
        if request.url.path == "/api/embed":
            return embedding_response(request)
        return httpx.Response(200, json={
            "done_reason": "stop",
            "message": {"content": json.dumps({
                "answerable": True,
                "evidence": [{"source_id": "S1", "quote": quote}],
                "answer": "Revenue is 1000 TRY [S1].",
            })},
        })

    ollama_mock(handler)
    document_id = client.post("/documents", files={
        "file": ("report.pdf", make_pdf(["Revenue 1000 TRY."]))
    }).json()["document_id"]
    response = client.post("/questions", json={
        "document_id": document_id, "question": "Revenue?"
    })
    assert response.status_code == expected
    if expected == 503:
        assert "quote that is absent" in response.json()["detail"]


@pytest.mark.parametrize("repair_succeeds", [True, False])
def test_invalid_quote_gets_one_validated_repair_attempt(client, ollama_mock, repair_succeeds):
    chat_calls = []

    def handler(request):
        if request.url.path == "/api/embed":
            return embedding_response(request)
        payload = json.loads(request.content)
        chat_calls.append(payload)
        if len(chat_calls) == 2:
            assert payload["messages"][-2]["role"] == "assistant"
            assert "failed validation" in payload["messages"][-1]["content"]
            assert "SHORT exact contiguous quotes" in payload["messages"][-1]["content"]
            assert payload["format"]["$defs"]["Evidence"]["properties"]["quote"]["enum"] == ["Revenue 1000 TRY."]
        quote = "Revenue 1000 TRY." if repair_succeeds and len(chat_calls) == 2 else "Revenue 9999 TRY."
        return httpx.Response(200, json={
            "done_reason": "stop",
            "message": {"content": json.dumps({
                "answerable": True,
                "evidence": [{"source_id": "S1", "quote": quote}],
                "answer": "Revenue is 1000 TRY [S1].",
            })},
        })

    ollama_mock(handler)
    document_id = client.post("/documents", files={
        "file": ("report.pdf", make_pdf(["Revenue 1000 TRY."]))
    }).json()["document_id"]
    response = client.post("/questions", json={
        "document_id": document_id, "question": "Revenue?"
    })
    assert response.status_code == (200 if repair_succeeds else 503)
    assert len(chat_calls) == 2
    trace = client.get(f"/question-runs/{response.headers['X-Run-ID']}").json()
    assert trace["repair_attempts"] == 1
    assert [step["status"] for step in trace["steps"] if step["node"] == "validate_answer"] == [
        "needs_repair", "ok" if repair_succeeds else "error",
    ]
    if not repair_succeeds:
        assert "quote that is absent" in response.json()["detail"]


@pytest.mark.parametrize("note,expected", [("NOT 4", 200), ("NOT 35", 503), ("Dipnot 36", 503)])
def test_note_references_must_be_present_in_cited_sources(client, ollama_mock, note, expected):
    def handler(request):
        if request.url.path == "/api/embed":
            return embedding_response(request)
        return httpx.Response(200, json={
            "done_reason": "stop",
            "message": {"content": json.dumps({
                "answerable": True,
                "evidence": [{"source_id": "S1", "quote": "Revenue 1000 TRY."}],
                "answer": f"Revenue 1000 TRY is confirmed in {note} [S1].",
            })},
        })

    ollama_mock(handler)
    document_id = client.post("/documents", files={
        "file": ("report.pdf", make_pdf(["NOT 4 - Segments. Revenue 1000 TRY."]))
    }).json()["document_id"]
    response = client.post("/questions", json={
        "document_id": document_id, "question": "Revenue?"
    })
    assert response.status_code == expected
    if expected == 503:
        assert "note absent" in response.json()["detail"]


def test_legacy_thinking_content_is_removed(ollama_mock):
    ollama_mock(lambda request: httpx.Response(200, json={
        "done_reason": "stop",
        "message": {"content": "Internal trace\n</think>\nNet kâr marjı %20."},
    }))
    assert _request_chat({}) == "Net kâr marjı %20."


def test_incomplete_thinking_is_rejected(ollama_mock):
    ollama_mock(lambda request: httpx.Response(200, json={
        "done_reason": "stop", "message": {"content": "<think>unfinished"},
    }))
    with pytest.raises(httpx.HTTPError, match="unfinished"):
        _request_chat({})


def test_question_stream_sends_progress_and_saves_only_diagnostics(client, ollama_mock, monkeypatch):
    monkeypatch.setattr("financial_analyst.rag._select_answer_sources", _select_answer_sources)
    question = "Private test question"
    quote = "Private report excerpt. Revenue 1000 TRY."
    answer = "Net gelir 1000 TRY [S1]."
    ReportStore().save(Report(
        "trace-test", "private.pdf", 2, "embeddinggemma", [ReportChunk(2, quote, [1.0, 0.0])],
    ))

    def handler(request):
        if request.url.path == "/api/embed":
            return httpx.Response(200, json={"embeddings": [[1.0, 0.0]], "prompt_eval_count": 5})
        payload = json.loads(request.content)
        if payload["format"]["title"] == "SourceSelection":
            content = '{"source_id":"S1"}'
        else:
            content = json.dumps({
                "a_evidence": [{"source_id": "S1", "quote": quote}],
                "b_answer": answer,
                "c_answerable": True,
            })
        return httpx.Response(200, json={
            "done_reason": "stop", "message": {"content": content},
            "prompt_eval_count": 17, "eval_count": 9,
        })

    ollama_mock(handler)
    response = client.post("/questions/stream", json={"document_id": "trace-test", "question": question})
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/x-ndjson"
    events = [json.loads(line) for line in response.iter_lines()]
    run_id = response.headers["X-Run-ID"]
    assert events[0] == {"type": "run_started", "run_id": run_id}
    expected_nodes = ["retrieve_sources", "select_source", "generate_answer", "validate_answer"]
    assert [event["node"] for event in events if event["type"] == "step_started"] == expected_nodes
    assert [event["step"]["node"] for event in events if event["type"] == "step_finished"] == expected_nodes
    assert events[-1]["type"] == "completed"
    assert events[-1]["response"]["answer"] == answer
    trace = client.get(f"/question-runs/{run_id}").json()
    assert trace == events[-1]["trace"]
    assert trace["outcome"] == "answered"
    assert trace["model_call_count"] == 3
    assert trace["repair_attempts"] == 0
    assert trace["steps"][0]["model_calls"][0]["input_tokens"] == 5
    assert trace["steps"][1]["source_pages"] == [2]
    assert trace["steps"][2]["model_calls"][0]["output_tokens"] == 9
    assert all(step["elapsed_ms"] >= 0 for step in trace["steps"])
    for private_value in (question, quote, answer, "private.pdf"):
        assert private_value not in json.dumps(trace)


def test_accounting_basis_question_cites_standards_instead_of_regulator(client, ollama_mock):
    quote = (
        "Türkiye Muhasebe Standartları / Türkiye Finansal Raporlama Standartları (“TMS/TFRS”) ile bunlara\n"
        "ilişkin ek ve yorumları (“TMS/TFRS”) esas alınmıştır."
    )
    ReportStore().save(Report("standards", "report.pdf", 20, "embeddinggemma", [
        ReportChunk(20, f"Finansal tablolar SPK tebliğine uygun olarak hazırlanmıştır.\n{quote}", [1.0])
    ]))
    ollama_mock(lambda request: pytest.fail("A verified accounting basis should not call Ollama."))
    response = client.post("/questions/stream", json={
        "document_id": "standards",
        "question": "Konsolide finansal tablolar hangi muhasebe ve finansal raporlama standartları esas alınarak hazırlanmıştır?",
    })
    assert response.status_code == 200
    event = json.loads(response.text.splitlines()[-1])
    assert event["type"] == "completed"
    assert "TMS/TFRS" in event["response"]["answer"]
    assert "SPK" not in event["response"]["answer"]
    assert event["response"]["sources"] == [{
        "source_id": "S1", "filename": "report.pdf", "page_number": 20, "excerpt": quote,
    }]
    assert event["trace"]["model_call_count"] == 0


def test_question_stream_and_json_record_failed_stage(client, ollama_mock):
    ReportStore().save(Report(
        "trace-test", "report.pdf", 1, "embeddinggemma", [ReportChunk(1, "Revenue", [1.0, 0.0])],
    ))

    def unavailable(request):
        raise httpx.ConnectError("Ollama is not reachable", request=request)

    ollama_mock(unavailable)
    payload = {"document_id": "trace-test", "question": "Gelir nedir?"}
    stream = client.post("/questions/stream", json=payload)
    event = json.loads(stream.text.splitlines()[-1])
    assert stream.status_code == 200
    assert event["type"] == "error"
    assert event["trace"]["steps"][0]["node"] == "retrieve_sources"
    assert event["trace"]["steps"][0]["status"] == "error"
    assert event["trace"]["model_call_count"] == 1
    assert event["trace"]["outcome"] == "error"
    plain = client.post("/questions", json=payload)
    assert plain.status_code == 503
    assert plain.headers["X-Run-ID"] != stream.headers["X-Run-ID"]
    saved = client.get(f"/question-runs/{plain.headers['X-Run-ID']}").json()
    assert saved["steps"][0]["error_type"] == "ConnectError"


def test_existing_analysis_route(client, ollama_mock):
    ollama_mock(lambda request: httpx.Response(200, json={
        "done_reason": "stop", "message": {"content": "Net kâr marjı %20."},
    }))
    response = client.post("/analyses", json={
        "ticker": "DEMO", "period": "2026-Q1", "currency": "TRY",
        "revenue": 1000, "net_income": 200,
    })
    assert response.status_code == 200
    assert response.json()["net_profit_margin_percent"] == 20
