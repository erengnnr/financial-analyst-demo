"""Select official documents and compare the reported results for one company."""

import re
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

from financial_analyst.balance_sheet import DebtReview, review_balance_sheet
from financial_analyst.comparisons import (
    METRIC_NAMES, ComparisonRequest, ComparisonResponse, ConflictingTables,
    MarginComparisonResponse, MarginMetric, Metric, NoComparableTable, compare_report_periods,
)
from financial_analyst.documents import OfficialReportSource, ReportStore, ReportSummary
from financial_analyst.kap_discovery import KapIssuer, UnknownIssuer, issuer_by_code, match_issuer, refresh_issuer_reports
from financial_analyst.official_reports import (
    OfficialImportRequest, OfficialReportNotFound, REPORT_END_MONTH,
    catalog_official_reports, import_official_report, official_revision_order,
)
from financial_analyst.rag import ask_report
from financial_analyst.report_queries import SourceResponse
from financial_analyst.search_ranking import normalize_text
from financial_analyst.verified_answers import answer_accounting_basis, answer_from_table, table_question


_YEAR = re.compile(r"(?<![\w.,])(?:19|20|21)\d{2}(?!\w|[.,]\d)")
_YEAR_MONTH = re.compile(r"\b(?:19|20|21)\d{2}/(0?[1-9]|1[0-2])(?![\w/])")
_PERIOD_MENTIONS = {
    3: r"\b(?:ilk\s+3\s+ay|3\s+aylik|uc\s+aylik|q1|(?:1\.?|birinci)\s+ceyrek)\b",
    6: r"\b(?:ilk\s+6\s+ay|6\s+aylik|alti\s+aylik|q2|(?:2\.?|ikinci)\s+ceyrek)\b",
    9: r"\b(?:ilk\s+9\s+ay|9\s+aylik|dokuz\s+aylik|q3|(?:3\.?|ucuncu)\s+ceyrek)\b",
    12: r"\b(?:12\s+aylik|on\s+iki\s+aylik|yillik|yil\s+sonu)\b",
}
_REVIEW_METRICS: tuple[Metric | MarginMetric, ...] = (
    "revenue", "operating_profit", "operating_cash_flow",
    "gross_margin", "operating_margin", "net_margin",
)


class ResearchQuestionError(ValueError):
    pass


class ResearchRequest(BaseModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    candidate_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")


class ResearchSources(BaseModel):
    company: str
    year: int
    period_end_month: int
    reports: list[OfficialReportSource]


class UnavailableIndicator(BaseModel):
    metric: Metric | MarginMetric
    reason: str


class ReviewFinding(BaseModel):
    metric: Metric | MarginMetric | Literal["net_financial_debt"]
    direction: Literal["increase", "decrease"]
    effect: Literal["supportive", "watch"]


class ReviewAssessment(BaseModel):
    outlook: Literal["mixed", "supportive", "watch", "unchanged", "insufficient"]
    findings: list[ReviewFinding]


class FinancialReview(ResearchSources):
    document: ReportSummary
    reused: bool
    summary: str
    indicators: list[ComparisonResponse | MarginComparisonResponse]
    unavailable: list[UnavailableIndicator]
    debt: DebtReview | None
    debt_unavailable_reason: str | None
    assessment: ReviewAssessment


class CompanyAnswer(BaseModel):
    company: str
    year: int
    period_end_month: int
    document: ReportSummary
    answer: str
    sources: list[SourceResponse]
    reused: bool = False
    review: FinancialReview | None = None


def _assess_financials(
    indicators: list[ComparisonResponse | MarginComparisonResponse], debt: DebtReview | None,
) -> ReviewAssessment:
    findings = []
    for item in indicators:
        change = item.reported_difference if isinstance(item, ComparisonResponse) else item.percentage_point_change
        if change != 0:
            findings.append(ReviewFinding(
                metric=item.metric, direction="increase" if change > 0 else "decrease",
                effect="supportive" if change > 0 else "watch",
            ))
    net_debt = next((row for row in debt.indicators if row.metric == "net_financial_debt"), None) if debt else None
    if net_debt and net_debt.difference != 0:
        rising = net_debt.difference > 0
        findings.append(ReviewFinding(
            metric="net_financial_debt", direction="increase" if rising else "decrease",
            effect="watch" if rising else "supportive",
        ))
    effects = {item.effect for item in findings}
    if len(effects) == 2:
        outlook = "mixed"
    elif effects:
        outlook, = effects
    else:
        outlook = "unchanged" if indicators or net_debt is not None else "insufficient"
    return ReviewAssessment(outlook=outlook, findings=findings)


def _requested_period(normalized: str) -> tuple[int | None, int | None]:
    years = {int(year) for year in _YEAR.findall(normalized)}
    months = {month for month, pattern in _PERIOD_MENTIONS.items() if re.search(pattern, normalized)}
    months.update(int(month) for month in _YEAR_MONTH.findall(normalized))
    if len(years) > 1 or len(months) > 1:
        raise ResearchQuestionError("Kaynak aramak için tek bir yıl ve rapor dönemi belirt.")
    return next(iter(years), None), next(iter(months), None)


def _research_sources(
    company: str, year: int | None, month: int | None, store: ReportStore | None,
    *, report_kind: str | None = None, preferred: OfficialReportSource | None = None,
) -> ResearchSources:
    catalog = catalog_official_reports(company, store)
    if preferred is not None and preferred not in catalog:
        catalog.append(preferred)
    candidates = [
        source for source in catalog
        if (year is None or source.year == year)
        and (month is None or REPORT_END_MONTH[source.report_type] == month)
    ]
    matching = [source for source in candidates if not report_kind or source.report_type.endswith(report_kind)]
    if not matching:
        raise OfficialReportNotFound("Bu şirket ve dönem için doğrulanmış katalogda rapor bulunamadı.")

    period = max((source.year, REPORT_END_MONTH[source.report_type]) for source in matching)
    reports = [
        source for source in candidates
        if (source.year, REPORT_END_MONTH[source.report_type]) == period
    ]
    reports.sort(key=official_revision_order, reverse=True)
    reports.sort(key=lambda source: source.report_type.endswith("_activity"))
    if preferred is not None and preferred in matching:
        reports.remove(preferred)
        reports.insert(0, preferred)
    return ResearchSources(company=company, year=period[0], period_end_month=period[1], reports=reports)


def _saved_research_selection(
    question: str, store: ReportStore, year: int | None, month: int | None, report_kind: str | None,
) -> tuple[KapIssuer, str, ResearchSources] | None:
    normalized = normalize_text(question)
    if re.search(r"\b(?:vs|hangisi|karsilastir\w*)\b", normalized):
        return None
    saved = store.list_imported_sources()
    if not saved:
        return None
    issuers = {
        KapIssuer(source.company, None, re.split(rf"\s+{source.year}\b", source.title, maxsplit=1)[0])
        for source in saved
    }
    try:
        issuer, mention = match_issuer(question, issuers=issuers)
    except UnknownIssuer:
        return None
    alias = r"[^\w]+".join(map(re.escape, mention.split()))
    # Resolve adjacent company names against the full directory.
    if re.search(
        rf"\b(?:ile|ve|veya)\s+{alias}\b|\b{alias}\b(?:['’]\w+)?(?:\s+\d{{4}})?\s+(?:ile|ve|veya)\b",
        normalized,
    ):
        return None
    matches = [
        source for source in saved
        if source.company == issuer.code
        and (year is None or source.year == year)
        and (month is None or REPORT_END_MONTH[source.report_type] == month)
        and (report_kind is None or source.report_type.endswith(report_kind))
    ]
    if not matches:
        return None
    preferred = max(matches, key=lambda source: (
        source.year, REPORT_END_MONTH[source.report_type], official_revision_order(source),
    ))
    selection = _research_sources(
        issuer.code, preferred.year, REPORT_END_MONTH[preferred.report_type], store,
        report_kind=report_kind, preferred=preferred,
    )
    return issuer, mention, selection


def select_research_sources(
    request: ResearchRequest, store: ReportStore, *, report_kind: str | None = None, refresh: bool = False,
) -> tuple[ResearchSources, int, int]:
    preferred = None
    if request.candidate_id and not refresh:
        report = store.get_official(request.candidate_id)
        if report is None or report.official_source is None:
            raise OfficialReportNotFound("Seçili resmî rapor bulunamadı.")
        preferred = report.official_source
        company, year, month = preferred.company, preferred.year, REPORT_END_MONTH[preferred.report_type]
    else:
        year, month = _requested_period(normalize_text(request.question))
        if not refresh:
            saved = _saved_research_selection(request.question, store, year, month, report_kind)
            if saved is not None:
                return saved[2], 0, 0
        try:
            issuer, _ = match_issuer(request.question)
        except UnknownIssuer as exc:
            raise ResearchQuestionError(str(exc)) from exc
        company = issuer.code

    if not refresh:
        try:
            return _research_sources(company, year, month, store, report_kind=report_kind, preferred=preferred), 0, 0
        except OfficialReportNotFound:
            if preferred is not None:
                issuer = issuer_by_code(company)

    added, skipped = refresh_issuer_reports(issuer, store, year=year, month=month)
    selection = _research_sources(company, year, month, store, report_kind=report_kind, preferred=preferred)
    return selection, added, skipped


def _import_source(source: OfficialReportSource, store: ReportStore) -> tuple[ReportSummary, bool]:
    return import_official_report(OfficialImportRequest(
        company=source.company, year=source.year, report_type=source.report_type, candidate_id=source.candidate_id,
    ), store)


def review_company_financials(request: ResearchRequest, store: ReportStore) -> FinancialReview:
    selection, _, _ = select_research_sources(request, store, report_kind="_financial")
    return _review_sources(selection, store)


def _review_sources(selection: ResearchSources, store: ReportStore) -> FinancialReview:
    source = next((item for item in selection.reports if item.report_type.endswith("_financial")), None)
    if source is None:
        raise OfficialReportNotFound("Seçilen dönemin konsolide finansal raporu katalogda bulunamadı.")
    document, reused = _import_source(source, store)
    report = store.get(document.document_id)
    if report is None:
        raise OfficialReportNotFound("İçeri aktarılan finansal rapor okunamadı.")

    indicators: list[ComparisonResponse | MarginComparisonResponse] = []
    unavailable = []
    observations = []
    for metric in _REVIEW_METRICS:
        comparison = ComparisonRequest(
            document_id=report.document_id, metric=metric,
            base_year=selection.year - 1, current_year=selection.year,
        )
        try:
            result = compare_report_periods(report, comparison, period_end_month=selection.period_end_month)
        except (NoComparableTable, ConflictingTables) as exc:
            unavailable.append(UnavailableIndicator(metric=metric, reason=str(exc)))
            continue
        indicators.append(result)
        if isinstance(result, ComparisonResponse):
            change = result.reported_difference
            direction = "arttı" if change > 0 else "azaldı" if change < 0 else "değişmedi"
            label = METRIC_NAMES[metric]
            initial = "İ" if label.startswith("i") else label[0].upper()
            observations.append(f"{initial}{label[1:]} {direction}.")
    debt = None
    debt_unavailable_reason = None
    try:
        debt = review_balance_sheet(report, selection.year, selection.period_end_month)
    except (NoComparableTable, ConflictingTables) as exc:
        debt_unavailable_reason = str(exc)
    return FinancialReview(
        company=selection.company, year=selection.year, period_end_month=selection.period_end_month,
        reports=selection.reports, document=document, reused=reused,
        summary=" ".join(observations), indicators=indicators, unavailable=unavailable,
        debt=debt, debt_unavailable_reason=debt_unavailable_reason,
        assessment=_assess_financials(indicators, debt),
    )


def _table_question(question: str, year: int, month: int) -> str | None:
    # Explicit quarter questions can refer to three standalone months.
    if month != 12 and re.search(r"\b(?:ceyrek|q[1-3])\b", question):
        return None
    cleaned = re.sub(_PERIOD_MENTIONS[month], "", question).strip()
    if re.match(rf"^{year}\b", cleaned):
        cleaned = re.sub(rf"^{year}\s+(?:yili\s+)?", f"{year} yili ", cleaned, count=1)
    else:
        cleaned = f"{year} yili {cleaned}"
    cleaned = re.sub(
        rf"^{year} yili (?=hasilat\w*\b|gelir\w*\b|esas faaliyet kari\b)",
        f"{year} yili konsolide ", cleaned,
    )
    cleaned = " ".join(cleaned.split())
    return cleaned if table_question(cleaned) else None


def answer_company_question(question: str, store: ReportStore) -> CompanyAnswer:
    normalized = normalize_text(question)
    year, month = _requested_period(normalized)
    overview = bool(re.search(
        r"\b(?:almak mantikli mi|alinir mi|almali miyim)\b|\bfinansal gorunum\w*(?:\s+nasil\b[^?]*)?\s*\??\s*$",
        normalized,
    ))
    activity = not overview and bool(re.search(r"\bfaaliyet rapor", normalized))
    kind = "_activity" if activity else "_financial"
    saved = _saved_research_selection(question, store, year, month, kind)
    if saved is not None:
        issuer, mention, selection = saved
    else:
        issuer, mention = match_issuer(question)
        refresh_issuer_reports(issuer, store, year=year, month=month)
        selection = _research_sources(issuer.code, year, month, store, report_kind=kind)
    period = selection.period_end_month
    if overview:
        review = _review_sources(selection, store)
        return CompanyAnswer(
            company=issuer.code, year=selection.year, period_end_month=period, document=review.document,
            answer=review.summary, sources=[], review=review, reused=review.reused,
        )

    source = next(item for item in selection.reports if item.report_type.endswith(kind))
    document, reused = _import_source(source, store)
    report = store.get(document.document_id)
    if report is None:
        raise OfficialReportNotFound("İçeri aktarılan KAP raporu okunamadı.")
    alias = r"[^\w]+".join(map(re.escape, mention.split()))
    report_question = re.sub(rf"\b{alias}\b(?:['’](?:nin|nun|in|un))?", "", normalized, count=1).strip()
    exact_question = None if activity else _table_question(report_question, selection.year, period)
    verified = answer_from_table(report, exact_question, period_end_month=period) if exact_question else None
    basis_question = re.sub(rf"^{selection.year}\s+(?:yili\s+)?", "", report_question, count=1)
    period_name = "yıllık" if period == 12 else f"ilk {period} ay"
    answer, sources = verified or answer_accounting_basis(report, basis_question) or ask_report(
        report, f"Şirket: {issuer.title}. Rapor dönemi: {selection.year} {period_name}.\nSoru: {question}",
    )
    return CompanyAnswer(
        company=issuer.code, year=selection.year, period_end_month=period, document=document,
        answer=answer, sources=sources, reused=reused,
    )
