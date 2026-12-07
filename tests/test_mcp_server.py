import asyncio
from datetime import timedelta
import sys

from fastapi.testclient import TestClient
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from financial_analyst.api import app
from financial_analyst.documents import Report, ReportChunk, ReportStore


def test_stdio_tools_match_api_results_and_validate_inputs(monkeypatch, tmp_path):
    monkeypatch.setenv("FINANCIAL_ANALYST_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("financial_analyst.rag.embed_texts", lambda texts, **kwargs: [[1.0] for _ in texts])
    chunks = [
        ReportChunk(1, "KOÇ HOLDİNG A.Ş. 2025 FAALİYET RAPORU", [1.0]),
        ReportChunk(25, """KOÇ HOLDİNG A.Ş.
Konsolide Gelir Tablosu
(milyon TL) 2024 2025
Gelirler 3.033.955 2.757.295
Brüt kâr 429.110 469.354
Tutarlar 31 Aralık 2025 satın alma gücü cinsinden milyon TL olarak ifade edilmiştir.""", [1.0]),
        ReportChunk(71, "Raporun kurumsal yönetim ve risk yönetimi bölümü.", [1.0]),
    ]
    ReportStore().save(Report("koc", "kocholding-fr25tr.pdf", 71, "embeddinggemma", chunks))
    question = {"document_id": "koc", "question": "Koç Holding’in 2025 yılı konsolide gelirleri ne kadardır?"}
    request = {"document_id": "koc", "base_year": 2024, "current_year": 2025, "metric": "revenue", "currency": "TRY"}
    margin_request = {**request, "metric": "gross_margin"}

    with TestClient(app) as client:
        expected_search = client.post("/search", json=question).json()
        expected_answer = client.post("/questions", json=question).json()
        expected_comparison = client.post("/comparisons", json=request).json()
        expected_margin = client.post("/comparisons", json=margin_request).json()
    assert "2.757.295" in expected_answer["answer"]
    assert expected_comparison["percentage_change"] == "-9.12"
    assert "percentage_point_change" in expected_margin

    async def verify():
        bootstrap = (
            "from financial_analyst import rag; "
            "rag.embed_texts = lambda texts, **kwargs: [[1.0] for _ in texts]; "
            "from financial_analyst.mcp_server import main; main()"
        )
        params = StdioServerParameters(
            command=sys.executable, args=["-c", bootstrap],
            env={"FINANCIAL_ANALYST_DATA_DIR": str(tmp_path)},
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=15)) as session:
                await session.initialize()
                tools = (await session.list_tools()).tools
                assert {item.name for item in tools} == {"list_reports", "search_report", "ask_report", "compare_periods"}
                assert all(item.outputSchema and item.annotations.readOnlyHint for item in tools)
                listing = await session.call_tool("list_reports")
                assert listing.structuredContent == {"reports": [{
                    "document_id": "koc", "filename": "kocholding-fr25tr.pdf",
                    "page_count": 71, "chunk_count": 3, "official_source": None,
                }]}
                for tool, args, expected in [
                    ("search_report", question, {"document_id": "koc", "sources": expected_search}),
                    ("ask_report", question, expected_answer),
                    ("compare_periods", {"request": request}, {"result": expected_comparison}),
                    ("compare_periods", {"request": margin_request}, {"result": expected_margin}),
                ]:
                    result = await session.call_tool(tool, args)
                    assert not result.isError, result.content
                    assert result.structuredContent == expected
                missing = await session.call_tool("ask_report", {**question, "document_id": "missing"})
                assert missing.isError and "Rapor bulunamadı" in missing.content[0].text
                invalid = await session.call_tool("compare_periods", {"request": {**request, "base_year": 2025}})
                assert invalid.isError and "base_year" in invalid.content[0].text

    asyncio.run(verify())
