"""Local MCP tools over the same report store and analysis functions as FastAPI."""

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel

from financial_analyst.comparisons import (
    ComparisonRequest, ComparisonResponse, ConflictingTables, MarginComparisonResponse,
    NoComparableTable, compare_report_periods,
)
from financial_analyst.documents import Report, ReportStore, ReportSummary
from financial_analyst.official_reports import REPORT_END_MONTH
from financial_analyst.rag import ask_report as answer_with_graph
from financial_analyst.report_queries import NonEmptyText, QuestionResponse, SourceResponse, search_report_sources


server = FastMCP(
    "Financial Analyst",
    log_level="WARNING",
    instructions=(
        "Call list_reports to find an already indexed document_id. "
        "Use search_report or ask_report for questions about that report. "
        "Use compare_periods for verified financial values and margins. "
        "Cite the filename and PDF page numbers returned by the tools."
    ),
)
READ_ONLY = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False,
)


class ReportList(BaseModel):
    reports: list[ReportSummary]


class SearchResult(BaseModel):
    document_id: str
    sources: list[SourceResponse]


def _require_report(document_id: str) -> Report:
    report = ReportStore().get(document_id)
    if report is None:
        raise ToolError("Rapor bulunamadı. list_reports aracından bir belge kimliği seç.")
    return report


@server.tool(annotations=READ_ONLY)
def list_reports() -> ReportList:
    """List indexed reports with document IDs and official source metadata when available."""
    return ReportList(reports=ReportStore().list_summaries())


@server.tool(annotations=READ_ONLY)
def search_report(document_id: NonEmptyText, question: NonEmptyText) -> SearchResult:
    """Find passages about a question in one report, with PDF page numbers and excerpts."""
    report = _require_report(document_id)
    try:
        sources = search_report_sources(report, question)
    except httpx.HTTPError as exc:
        raise ToolError("Raporda arama yapılamadı. Ollama ve raporun embedding modelini kontrol et.") from exc
    return SearchResult(document_id=report.document_id, sources=sources)


@server.tool(annotations=READ_ONLY)
def ask_report(document_id: NonEmptyText, question: NonEmptyText) -> QuestionResponse:
    """Answer from one report using the LangGraph workflow and return the supporting PDF excerpts."""
    report = _require_report(document_id)
    try:
        answer, sources = answer_with_graph(report, question)
    except httpx.HTTPError as exc:
        raise ToolError("Yanıt üretilemedi. Ollama ve yerel modelleri kontrol et.") from exc
    return QuestionResponse(document_id=report.document_id, answer=answer, sources=sources)


@server.tool(annotations=READ_ONLY)
def compare_periods(request: ComparisonRequest) -> ComparisonResponse | MarginComparisonResponse:
    """Compare matching periods for a metric in one report, with units and source rows."""
    report = _require_report(request.document_id)
    try:
        source = ReportStore().official_source_for_report(report.document_id)
        return compare_report_periods(report, request, period_end_month=REPORT_END_MONTH[source.report_type] if source else None)
    except (NoComparableTable, ConflictingTables) as exc:
        raise ToolError(str(exc)) from exc


def main() -> None:
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
