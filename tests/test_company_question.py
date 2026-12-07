import json

from fastapi.testclient import TestClient

from financial_analyst import kap_discovery, official_reports, rag
from financial_analyst.api import app
from financial_analyst.documents import ReportChunk


CODE = "PETKM"
MEMBER = "a" * 32
NOTICE = 1234567
ATTACHMENT = "b" * 32


def _page(payload):
    return f"<script>self.__next_f.push({json.dumps([1, json.dumps(payload)])})</script>".encode()


def test_company_question_discovers_issuer_imports_pdf_and_answers_same_request(monkeypatch, tmp_path):
    monkeypatch.setenv("FINANCIAL_ANALYST_DATA_DIR", str(tmp_path))
    kap_discovery._issuer_directory.cache_clear()
    row = {
        "disclosureIndex": NOTICE, "stockCode": CODE, "disclosureClass": "FR", "title": "Finansal Rapor",
        "year": 2025, "period": 4, "donem": "Yıllık", "attachmentCount": 1, "publishDate": "10.02.2026 18:30:00",
    }
    fetched = []
    downloads = []

    def fetch(url, purpose):
        fetched.append(purpose)
        if purpose == "kap_directory":
            return _page({"content": [{
                "mkkMemberOid": MEMBER, "kapMemberTitle": "PETKİM PETROKİMYA HOLDİNG A.Ş.",
                "stockCode": CODE, "kapMemberType": "IGS",
            }]})
        if purpose == "kap_history":
            assert url.endswith(f"member={MEMBER}")
            return _page({"data": [{"disclosureBasic": row}]})
        assert purpose == "kap_notice" and url.endswith(f"/{NOTICE}")
        return _page({"disclosure": {
            "disclosureBasic": {
                **row, "mkkMemberOid": MEMBER, "donem": 4, "isBlocked": False,
                "publishDate": "2026.02.10 18:30:00",
            },
            "disclosureDetail": {"ftNiteligi": "CS"},
            "attachments": [{"objId": ATTACHMENT, "fileName": "PETKIM 2025 Konsolide.pdf"}],
        }})

    monkeypatch.setattr(kap_discovery, "_fetch_content", fetch)
    def download(source):
        downloads.append(source.candidate_id)
        return b"%PDF-legacy-test"

    monkeypatch.setattr(official_reports, "download_official_pdf", download)
    monkeypatch.setattr(official_reports, "extract_pdf_chunks", lambda content: (5, [ReportChunk(5, """PETKİM PETROKİMYA HOLDİNG A.Ş.
1 OCAK-31 ARALIK 2025 VE 2024 HESAP DÖNEMLERİNE AİT
KONSOLİDE KAR VEYA ZARAR TABLOLARI
Tutarlar aksi belirtilmedikçe 31 Aralık 2025 satın alma gücü esasına göre bin TL olarak sunulmuştur.
1 Ocak- 1 Ocak-
Dipnot 31 Aralık 31 Aralık
Referansları 2025 2024
Hasılat 29 123.456 120.000""", [])]))
    monkeypatch.setattr(rag, "embed_texts", lambda texts: [[1.0] for _ in texts])

    try:
        with TestClient(app) as client:
            listed = client.get("/official-companies")
            assert listed.json() == [{"code": CODE, "title": "PETKİM PETROKİMYA HOLDİNG A.Ş."}]
            response = client.post("/research/answer", json={"question": "Petkim’in 2025 hasılatı ne kadar?"})
            assert response.status_code == 200, response.text
            result = response.json()
            assert result["company"] == CODE
            assert result["year"] == 2025 and result["period_end_month"] == 12
            assert "123.456 bin TL" in result["answer"]
            assert result["sources"][0]["page_number"] == 5
            assert result["document"]["official_source"]["source_url"].endswith(f"/{NOTICE}")
            assert fetched == ["kap_directory", "kap_history", "kap_notice"]
            official = result["document"]["official_source"]
            same_report = {"question": "Petkim’in 2025 hasılatı ne kadar?", "candidate_id": official["candidate_id"]}
            sources = client.post("/research/sources", json=same_report)
            assert sources.status_code == 200, sources.text
            assert sources.json()["reports"][0] == official
            review = client.post("/research/financial-review", json=same_report)
            assert review.status_code == 200, review.text
            assert review.json()["document"]["document_id"] == result["document"]["document_id"]
            assert review.json()["reused"] is True
            assert downloads == [official["candidate_id"]]
            assert fetched == ["kap_directory", "kap_history", "kap_notice"]

            def graph_answer(report, question):
                assert report.document_id == result["document"]["document_id"]
                assert "Rapor dönemi: 2025 yıllık" in question
                assert "Risk yönetimi nasıl anlatılıyor?" in question
                return "Örnek kaynaklı yanıt", result["sources"]

            monkeypatch.setattr("financial_analyst.research.ask_report", graph_answer)
            general = client.post("/research/answer", json={"question": "Petkim 2025 Risk yönetimi nasıl anlatılıyor?"})
            assert general.status_code == 200
            assert general.json()["answer"] == "Örnek kaynaklı yanıt"
            assert general.json()["reused"] is True
            repeated = client.post("/research/answer", json={"question": "Petkim’in 2025 hasılatı ne kadar?"})
            assert repeated.status_code == 200
            assert repeated.json()["document"]["document_id"] == result["document"]["document_id"]
            for route in ("sources", "financial-review"):
                response = client.post(f"/research/{route}", json={"question": "Petkim 2025"})
                assert response.status_code == 200, response.text
            assert fetched == ["kap_directory", "kap_history", "kap_notice"]
            assert downloads == [official["candidate_id"]]
            missing = client.post("/research/answer", json={"question": "Petkim 2023 yılı hasılatı ne kadar?"})
            assert missing.status_code == 404
            assert fetched[-1] == "kap_history"
            assert len(client.get("/documents").json()) == 1
    finally:
        kap_discovery._issuer_directory.cache_clear()
