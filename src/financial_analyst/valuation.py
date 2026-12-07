"""Indicative market cap and a price multiple based on reported annual earnings."""

from datetime import date
from decimal import Decimal, ROUND_HALF_UP, localcontext
import re
from typing import Callable

from pydantic import BaseModel, model_validator

from financial_analyst.comparisons import SCALE_FACTORS, _comparison_tables, parse_report_number
from financial_analyst.documents import OfficialReportSource, Report, ReportStore, extract_pdf_chunks, reconstruct_report_pages
from financial_analyst.market_price import ManualPrice, MarketPriceRequest, MarketPriceResult, lookup_market_price
from financial_analyst.official_reports import catalog_official_reports, download_official_pdf, official_revision_order
from financial_analyst.search_ranking import normalize_text


class ValuationInputSource(BaseModel):
    publication_url: str
    page_number: int
    excerpt: str


class MarketCapitalization(BaseModel):
    issued_shares: int
    share_count_date: date
    value_try: Decimal
    source: ValuationInputSource


class AnnualPriceEarnings(BaseModel):
    earnings_year: int
    parent_profit_try: Decimal
    multiple: Decimal
    source: ValuationInputSource


class ValuationResult(MarketPriceResult):
    market_cap: MarketCapitalization | None = None
    annual_pe: AnnualPriceEarnings | None = None
    market_cap_unavailable_reason: str | None = None
    annual_pe_unavailable_reason: str | None = None


class ValuationRequest(MarketPriceRequest):
    reference_date: date | None = None
    reference_price: ManualPrice | None = None

    @model_validator(mode="after")
    def reference_matches_date(self):
        if self.reference_price and self.reference_date != self.reference_price.price_date:
            raise ValueError("Elle girilen geçmiş fiyat, seçilen kıyas tarihine ait olmalı.")
        return self


class ValuationComparisonResult(ValuationResult):
    historical: ValuationResult | None = None
    historical_unavailable_reason: str | None = None
    annual_pe_change: Decimal | None = None


_REPORT_ENDS = {
    "annual_financial": (12, 31), "q1_financial": (3, 31),
    "q2_financial": (6, 30), "q3_financial": (9, 30),
}
_REPORT_MONTH_NAMES = {3: "mart", 6: "haziran", 9: "eylul", 12: "aralik"}
_CAPITAL_NOTE = re.compile(r"^\d+\. sermaye, yedekler ve diger ozkaynak kalemleri\s*$", re.MULTILINE)
_NOTE_HEADING = re.compile(r"^\d+\. [a-z]", re.MULTILINE)
_SHARES = re.compile(
    r"her biri 1 tl (?:itibari|nominal) degerde ([0-9][0-9.]*) adet paya bolunmustur"
)


def _report_pages(source: OfficialReportSource, store: ReportStore) -> Report:
    cached = store.get_official(source.candidate_id)
    if cached and (report := store.get(cached.document_id)):
        return report
    pages, chunks = extract_pdf_chunks(download_official_pdf(source))
    return Report(source.candidate_id, f"{source.title}.pdf", pages, "", chunks)


def _read_shares(report: Report, source: OfficialReportSource) -> tuple[int, ValuationInputSource]:
    month, day = _REPORT_ENDS[source.report_type]
    period_heading = f"{day} {_REPORT_MONTH_NAMES[month]} {source.year} tarihinde sona eren"
    candidates = {}
    for page, text in reconstruct_report_pages(report).items():
        lines = [" ".join(line.split()) for line in normalize_text(text).splitlines()]
        normalized = "\n".join(lines)
        if period_heading not in "\n".join(lines[:6]) or (note := _CAPITAL_NOTE.search(normalized)) is None:
            continue
        end = _NOTE_HEADING.search(normalized, note.end())
        block = normalized[note.end():end.start() if end else None]
        for match in _SHARES.finditer(" ".join(block.split())):
            value = parse_report_number(match[1], "tr")
            if value > 0 and value == value.to_integral_value():
                count = int(value)
                original = " ".join(text.split())
                sentence = re.search(
                    rf"her biri 1 TL (?:itibari|nominal) değerde {re.escape(match[1])} adet paya bölünmüştür",
                    original, re.IGNORECASE,
                )
                if sentence:
                    candidates.setdefault(count, (page, sentence[0]))
    if len(candidates) != 1:
        raise ValueError("Sermaye dipnotunda tek bir nominal pay adedi doğrulanamadı.")
    (count, (page, quote)), = candidates.items()
    return count, ValuationInputSource(publication_url=source.source_url, page_number=page, excerpt=quote)


def _read_annual_profit(report: Report, source: OfficialReportSource) -> tuple[Decimal, ValuationInputSource]:
    years = {source.year - 1, source.year}
    candidates = {}
    with localcontext() as context:
        context.prec = 50
        for page, text in reconstruct_report_pages(report).items():
            for row in _comparison_tables(page, text, "parent_profit", years, "tr", "TRY", 12, income_statement_only=True):
                if row.basis_date != date(source.year, 12, 31) or row.basis_status != "common_basis_explicit":
                    continue
                amount = row.values[row.years.index(source.year)] * SCALE_FACTORS[row.scale]
                candidates.setdefault(amount, row)
    if len(candidates) != 1:
        raise ValueError("Yıllık ana ortaklık kârı, dönem ve tutar olarak doğrulanamadı.")
    (amount, row), = candidates.items()
    if amount <= 0:
        raise ValueError("F/K için yıllık ana ortaklık kârı sıfırdan büyük olmalı.")
    return amount, ValuationInputSource(
        publication_url=source.source_url, page_number=row.page,
        excerpt="\n".join(dict.fromkeys((row.header, row.row, row.unit))),
    )


def _valuation_for_quote(
    quote: MarketPriceResult, sources: list[OfficialReportSource], report_for: Callable[[OfficialReportSource], Report],
) -> ValuationResult:
    result = ValuationResult(price=quote.price, unavailable_reason=quote.unavailable_reason)
    if quote.price is None:
        return result

    price = quote.price
    available = [
        source for source in sources
        if source.report_type in _REPORT_ENDS and source.publication_date
        and date.fromisoformat(source.publication_date) < price.price_date
    ]
    if not available:
        result.market_cap_unavailable_reason = "Fiyat tarihinden önce yayımlanmış finansal rapor katalogda bulunamadı."
        return result

    share_report = max(available, key=lambda source: (
        source.year, *_REPORT_ENDS[source.report_type], official_revision_order(source),
    ))
    try:
        shares_document = report_for(share_report)
        shares, evidence = _read_shares(shares_document, share_report)
    except ValueError as exc:
        result.market_cap_unavailable_reason = str(exc)
        return result

    with localcontext() as context:
        context.prec = 50
        value = price.amount * shares
    result.market_cap = MarketCapitalization(
        issued_shares=shares, share_count_date=date(share_report.year, *_REPORT_ENDS[share_report.report_type]),
        value_try=value, source=evidence,
    )
    annual = max(
        (source for source in available if source.report_type == "annual_financial"),
        key=lambda source: (source.year, official_revision_order(source)), default=None,
    )
    if annual is None:
        result.annual_pe_unavailable_reason = "Fiyat tarihinden önce yayımlanmış yıllık finansal rapor katalogda bulunamadı."
        return result
    try:
        annual_document = report_for(annual)
        profit, evidence = _read_annual_profit(annual_document, annual)
    except ValueError as exc:
        result.annual_pe_unavailable_reason = str(exc)
        return result
    with localcontext() as context:
        context.prec = 50
        multiple = (value / profit).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    result.annual_pe = AnnualPriceEarnings(
        earnings_year=annual.year, parent_profit_try=profit, multiple=multiple, source=evidence,
    )
    return result


def calculate_market_valuation(request: ValuationRequest, store: Callable[[], ReportStore]) -> ValuationComparisonResult:
    quote = lookup_market_price(request)
    if quote.price is None:
        return ValuationComparisonResult(unavailable_reason=quote.unavailable_reason)
    if request.reference_date and request.reference_date >= quote.price.price_date:
        raise ValueError("Kıyas tarihi, ana fiyatın işlem tarihinden önce olmalı.")

    report_store = store()
    sources = catalog_official_reports(quote.price.company, report_store)
    cache: dict[str, Report] = {}

    def report_for(source: OfficialReportSource) -> Report:
        if source.candidate_id not in cache:
            cache[source.candidate_id] = _report_pages(source, report_store)
        return cache[source.candidate_id]

    primary = _valuation_for_quote(quote, sources, report_for)
    result = ValuationComparisonResult(**primary.model_dump())
    if request.reference_date is None:
        return result

    reference = lookup_market_price(
        MarketPriceRequest(company=request.company, manual_price=request.reference_price),
        on_or_before=request.reference_date,
    )
    result.historical = _valuation_for_quote(reference, sources, report_for)
    if result.historical.price is None:
        result.historical_unavailable_reason = result.historical.unavailable_reason
    elif result.historical.annual_pe is None:
        result.historical_unavailable_reason = (
            result.historical.annual_pe_unavailable_reason or result.historical.market_cap_unavailable_reason
        )
    elif result.annual_pe is None:
        result.historical_unavailable_reason = "Ana fiyat için F/K doğrulanamadığı için iki çarpan arasındaki fark hesaplanamadı."
    else:
        result.annual_pe_change = result.annual_pe.multiple - result.historical.annual_pe.multiple
    return result
