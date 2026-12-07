from collections.abc import Iterator
from hashlib import sha256
import json
import logging
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query, UploadFile
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StringConstraints
import httpx

from financial_analyst.assistant_replies import ShortReply, is_financial, outside_reply, short_reply
from financial_analyst.documents import OfficialReportSource, Report, ReportStore
from financial_analyst.comparisons import (
    ComparisonRequest, ComparisonResponse, ConflictingTables,
    MarginComparisonResponse, NoComparableTable, compare_report_periods,
)
from financial_analyst.kap_discovery import UnknownIssuer, issuer_by_code, list_issuers, refresh_issuer_reports
from financial_analyst.llm import explain_financials
from financial_analyst.market_price import MarketPriceRequest, MarketPriceResult, lookup_market_price
from financial_analyst.metrics import calculate_net_profit_margin
from financial_analyst.models import FinancialStatement
from financial_analyst.official_reports import (
    OfficialImportRequest, OfficialReportNotFound, OfficialReportQuery,
    OfficialSourceUnavailable, REPORT_END_MONTH, catalog_official_reports, download_official_pdf,
    find_official_reports, import_official_report, official_revision_order,
)
from financial_analyst.question_trace import QuestionTrace, RunOutcome, get_question_trace
from financial_analyst.rag import ask_report, index_report, stream_report_question
from financial_analyst.report_queries import (
    QuestionRequest, QuestionResponse, SourceResponse, search_report_sources,
)
from financial_analyst.research import (
    FinancialReview, ResearchRequest, ResearchSources,
    CompanyAnswer, answer_company_question, review_company_financials, select_research_sources,
)
from financial_analyst.valuation import ValuationComparisonResult, ValuationRequest, calculate_market_valuation


logger = logging.getLogger(__name__)


app = FastAPI(
    title="Financial Analyst API",
    version="0.2.0",
)
WEB_DIRECTORY = Path(__file__).with_name("web")
app.mount("/assets", StaticFiles(directory=WEB_DIRECTORY / "assets"), name="assets")


class AnalysisRequest(BaseModel):
    ticker: str = Field(min_length=1)
    period: str = Field(min_length=1)
    currency: str = Field(min_length=1)
    revenue: float = Field(gt=0)
    net_income: float


class AnalysisResponse(BaseModel):
    ticker: str
    period: str
    currency: str
    net_profit_margin_percent: float
    explanation: str


class DocumentResponse(BaseModel):
    document_id: str
    filename: str
    page_count: int
    chunk_count: int
    official_source: OfficialReportSource | None = None


class OfficialImportResponse(DocumentResponse):
    reused: bool


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/", include_in_schema=False)
def web_interface() -> HTMLResponse:
    html = (WEB_DIRECTORY / "index.html").read_text(encoding="utf-8")
    for name in ("analyst.css", "analyst.js"):
        asset = f"assets/{name}"
        version = sha256((WEB_DIRECTORY / asset).read_bytes()).hexdigest()[:16]
        html = html.replace(f'"{asset}"', f'"{asset}?v={version}"')
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


@app.get("/health/ollama")
def ollama_health():
    try:
        with httpx.Client(timeout=3, trust_env=False) as client:
            client.get("http://localhost:11434/api/tags").raise_for_status()
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="Ollama’ya ulaşılamadı.") from exc
    return {"status": "ok"}


@app.get("/documents", response_model=list[DocumentResponse], response_model_exclude_none=True)
def list_documents():
    return ReportStore().list_summaries()


@app.delete("/documents/{document_id}", status_code=204)
def delete_document(document_id: str):
    ReportStore().delete(document_id)
    return Response(status_code=204)


@app.get("/official-reports", response_model=list[OfficialReportSource])
def search_official_reports(query: Annotated[OfficialReportQuery, Query()]):
    store = ReportStore()
    try:
        candidates = find_official_reports(query, store)
        if candidates or not query.discover:
            return candidates
        issuer = issuer_by_code(query.company.strip().upper())
        month = REPORT_END_MONTH[query.report_type]
        kind = "Finansal Rapor" if query.report_type.endswith("_financial") else "Faaliyet Raporu (Konsolide)"
        refresh_issuer_reports(issuer, store, year=query.year, month=month, report_kind=kind)
        return find_official_reports(query, store)
    except UnknownIssuer as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OfficialSourceUnavailable as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/official-companies")
def official_companies():
    try:
        return [{"code": issuer.code, "title": issuer.title} for issuer in list_issuers()]
    except OfficialSourceUnavailable as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/research/sources", response_model=ResearchSources)
def research_sources(request: ResearchRequest):
    try:
        selection, _, _ = select_research_sources(request, ReportStore())
        return selection
    except OfficialReportNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OfficialSourceUnavailable as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


class DiscoveryResponse(ResearchSources):
    added: int
    skipped: int


@app.post("/research/discover", response_model=DiscoveryResponse)
def discover_research_sources(request: ResearchRequest):
    try:
        selection, added, skipped = select_research_sources(request, ReportStore(), refresh=True)
        return DiscoveryResponse(**selection.model_dump(), added=added, skipped=skipped)
    except OfficialReportNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OfficialSourceUnavailable as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/research/financial-review", response_model=FinancialReview)
def research_financial_review(request: ResearchRequest):
    try:
        return review_company_financials(request, ReportStore())
    except OfficialReportNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OfficialSourceUnavailable as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        logger.warning("Financial research embedding failed: %s", exc)
        raise HTTPException(
            status_code=503,
            detail="PDF alındı, fakat indeksleme başarısız. Ollama ve embeddinggemma modelini kontrol et.",
        ) from exc


@app.post("/research/answer", response_model=CompanyAnswer | ShortReply)
def research_answer(request: ResearchRequest):
    if reply := short_reply(request.question):
        return reply
    try:
        return answer_company_question(request.question, ReportStore())
    except UnknownIssuer as exc:
        if is_financial(request.question):
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return outside_reply()
    except OfficialReportNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OfficialSourceUnavailable as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        logger.warning("Company question failed (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=503, detail="KAP raporu bulundu. Yanıt için Ollama ve yerel modelleri kontrol et.",
        ) from exc


@app.post("/research/market-price", response_model=MarketPriceResult)
def research_market_price(request: MarketPriceRequest):
    try:
        return lookup_market_price(request)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/research/valuation", response_model=ValuationComparisonResult)
def research_valuation(request: ValuationRequest):
    try:
        return calculate_market_valuation(request, ReportStore)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/official-reports/import", response_model=OfficialImportResponse)
def import_official_document(request: OfficialImportRequest):
    try:
        summary, reused = import_official_report(request, ReportStore())
    except OfficialReportNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OfficialSourceUnavailable as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        logger.warning("Official report embedding failed: %s", exc)
        raise HTTPException(
            status_code=503,
            detail="PDF indirildi, fakat indeksleme başarısız. Ollama ve embeddinggemma modelini kontrol et.",
        ) from exc
    return OfficialImportResponse(
        document_id=summary.document_id, filename=summary.filename,
        page_count=summary.page_count, chunk_count=summary.chunk_count,
        official_source=summary.official_source, reused=reused,
    )


@app.get("/official-reports/{candidate_id}/pdf", include_in_schema=False)
def view_official_pdf(candidate_id: str):
    report = ReportStore().get_official(candidate_id)
    if report is None or report.official_source is None:
        raise HTTPException(status_code=404, detail="Kayıtlı resmî rapor bulunamadı.")
    try:
        pdf = download_official_pdf(report.official_source)
    except OfficialSourceUnavailable as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return Response(
        pdf, media_type="application/pdf",
        headers={"Content-Disposition": 'inline; filename="rapor.pdf"', "X-Content-Type-Options": "nosniff"},
    )


@app.post("/analyses", response_model=AnalysisResponse)
def analyze_financials(request: AnalysisRequest):
    statement = FinancialStatement(
        ticker=request.ticker,
        period=request.period,
        currency=request.currency,
        revenue=request.revenue,
        net_income=request.net_income,
    )

    margin = calculate_net_profit_margin(
        revenue=statement.revenue,
        net_income=statement.net_income,
    )

    try:
        explanation = explain_financials(statement, margin)
    except httpx.HTTPError as exc:
        logger.warning("Financial analysis failed: %s", exc)
        raise HTTPException(
            status_code=503,
            detail="Local LLM request failed. Check Ollama and try again.",
        ) from exc

    return AnalysisResponse(
        ticker=statement.ticker,
        period=statement.period,
        currency=statement.currency,
        net_profit_margin_percent=margin,
        explanation=explanation,
    )


@app.post("/documents", response_model=DocumentResponse, response_model_exclude_none=True, status_code=201)
def upload_document(file: UploadFile):
    filename = (file.filename or "report.pdf").replace("\\", "/").rsplit("/", 1)[-1]
    if not filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=422, detail="Bir PDF dosyası yükleyin.")
    try:
        report = index_report(file.file.read(), filename)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        logger.warning("Report embedding failed: %s", exc)
        raise HTTPException(
            status_code=503,
            detail="Embedding işlemi başarısız. Ollama ve embeddinggemma modelini kontrol edin.",
        ) from exc

    ReportStore().save(report)
    return DocumentResponse(
        document_id=report.document_id,
        filename=report.filename,
        page_count=report.page_count,
        chunk_count=len(report.chunks),
    )


@app.post("/questions", response_model=QuestionResponse)
def question_document(request: QuestionRequest, response: Response):
    report = _require_report(request.document_id)
    trace = QuestionTrace()
    outcome: RunOutcome = "error"
    try:
        answer, sources = ask_report(report, request.question, trace)
        outcome = "answered" if sources else "insufficient_information"
    except httpx.HTTPError as exc:
        logger.warning("Report question run %s failed (%s)", trace.run_id, type(exc).__name__)
        raise HTTPException(
            status_code=503,
            detail=f"{type(exc).__name__}: {exc}",
            headers={"X-Run-ID": trace.run_id},
        ) from exc
    finally:
        trace.finish(outcome)
    response.headers["X-Run-ID"] = trace.run_id
    return QuestionResponse(
        document_id=report.document_id,
        answer=answer,
        sources=sources,
    )


def _require_report(document_id: str) -> Report:
    report = ReportStore().get(document_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Rapor bulunamadı.")
    return report


def _question_events(report: Report, question: str, trace: QuestionTrace) -> Iterator[str]:
    def line(event: dict) -> str:
        return json.dumps(event, ensure_ascii=False) + "\n"

    outcome: RunOutcome = "interrupted"
    result = None
    error = None
    try:
        yield line({"type": "run_started", "run_id": trace.run_id})
        for event in stream_report_question(report, question, trace):
            if event["type"] == "result":
                result = QuestionResponse(
                    document_id=report.document_id, answer=event["answer"], sources=event["sources"],
                )
                outcome = "answered" if result.sources else "insufficient_information"
            else:
                yield line(event)
    except httpx.HTTPError as exc:
        outcome, error = "error", f"{type(exc).__name__}: {exc}"
        logger.warning("Report question run %s failed (%s)", trace.run_id, type(exc).__name__)
    except Exception as exc:
        outcome, error = "error", "Soru yanıtlama akışında beklenmedik bir hata oluştu."
        logger.error("Report question run %s failed (%s)", trace.run_id, type(exc).__name__)
    finally:
        saved = trace.finish(outcome)

    if error is not None:
        yield line({"type": "error", "detail": error, "trace": saved})
    else:
        yield line({"type": "completed", "response": result.model_dump(), "trace": saved})


@app.post("/questions/stream", response_class=StreamingResponse)
def question_document_stream(request: QuestionRequest):
    report = _require_report(request.document_id)
    trace = QuestionTrace()
    return StreamingResponse(
        _question_events(report, request.question, trace),
        media_type="application/x-ndjson",
        headers={"X-Run-ID": trace.run_id, "Cache-Control": "no-store"},
    )


@app.get("/question-runs/{run_id}")
def question_run(run_id: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]):
    trace = get_question_trace(run_id)
    if trace is None:
        raise HTTPException(status_code=404, detail="İşlem kaydı bulunamadı.")
    return trace


@app.post("/search", response_model=list[SourceResponse])
def search_document(request: QuestionRequest):
    report = ReportStore().get(request.document_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Rapor bulunamadı.")

    try:
        return search_report_sources(report, request.question)
    except httpx.HTTPError as exc:
        logger.exception("Report search failed")
        raise HTTPException(
            status_code=503,
            detail=f"{type(exc).__name__}: {exc}",
        ) from exc


@app.get("/comparisons/report", response_model=OfficialReportSource)
def find_comparison_report(document_id: str, current_year: Annotated[int, Query(ge=1900, le=2100)]):
    store = ReportStore()
    source = store.official_source_for_report(document_id)
    if source is None:
        raise HTTPException(status_code=404, detail="Seçili PDF’nin şirketi resmî kayıttan doğrulanamadı.")
    company = source.company
    def eligible_year(candidate):
        return candidate.company == company and candidate.year == current_year and candidate.report_type.endswith("_financial")

    def sort_period(candidate):
        return REPORT_END_MONTH[candidate.report_type], official_revision_order(candidate)

    saved = [candidate for candidate in store.list_imported_sources() if eligible_year(candidate)]
    if saved:
        return max(saved, key=sort_period)

    def yearly_candidates():
        return [candidate for candidate in catalog_official_reports(company, store) if eligible_year(candidate)]

    candidates = yearly_candidates()
    if not any(candidate.report_type == "annual_financial" for candidate in candidates):
        try:
            refresh_issuer_reports(issuer_by_code(company), store, year=current_year, report_kind="Finansal Rapor")
        except (UnknownIssuer, OfficialSourceUnavailable) as exc:
            if not candidates:
                raise HTTPException(status_code=502, detail=str(exc)) from exc
        else:
            candidates = yearly_candidates()
    if not candidates:
        raise HTTPException(status_code=404, detail=f"{company} için {current_year} yılına ait doğrulanmış finansal rapor bulunamadı.")
    return max(candidates, key=sort_period)


@app.post("/comparisons", response_model=ComparisonResponse | MarginComparisonResponse)
def compare_document(request: ComparisonRequest):
    store = ReportStore()
    report = store.get(request.document_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Rapor bulunamadı.")
    try:
        source = store.official_source_for_report(report.document_id)
        if source and request.current_year > source.year:
            raise NoComparableTable(f"Seçili rapor {source.year} dönemine ait. Karşılaştırma için {request.current_year} yılına ait raporu seç.")
        return compare_report_periods(report, request, period_end_month=REPORT_END_MONTH[source.report_type] if source else None)
    except NoComparableTable as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ConflictingTables as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
