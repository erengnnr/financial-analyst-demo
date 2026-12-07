"""Answer narrowly defined questions from explicit evidence in a report."""

import re

from financial_analyst.comparisons import (
    METRIC_NAMES, ComparisonSource, TableMetric, verified_profit_margin, verified_report_value,
)
from financial_analyst.documents import Report, reconstruct_report_pages
from financial_analyst.search_ranking import normalize_text


_METRIC_PATTERNS: dict[TableMetric, str] = {
    "revenue": r"konsolide (?:gelir(?:i|leri)?|hasilat(?:i)?)",
    "operating_profit": r"konsolide esas faaliyet kari",
    "gross_profit": (
        r"(?:konsolide )?brut (?:kari?(?: veya zarari?|/(?:zarari?|\(zarari?\)))?|zarari?)"
    ),
    "group_profit": (
        r"konsolide donem (?:kari(?: veya zarari|/(?:zarari|\(zarari\)))?|zarari)"
        r"(?:,? ana ortaklik ve kontrol gucu olmayan paylarin toplami olarak,?)?"
    ),
    "parent_profit": (
        r"(?:konsolide )?(?:donem karindan ana ortaklik payina dusen tutar"
        r"|(?:donem )?karinin ana ortaklik payi"
        r"|donem kari(?:/zarari)?(?: -)? ana ortaklik payi)"
    ),
    "total_assets": r"(?:konsolide )?toplam varlik(?:lari)?",
    "operating_cash_flow": (
        r"(?:nakit akis tablosundaki )?(?:konsolide )?"
        r"isletme faaliyetlerinden (?:kaynaklanan )?(?:net )?nakit akis(?:i|lari)"
    ),
}
_MARGIN_METRICS = {
    "brut kar marji": ("gross_profit", "brüt kâr marjı", "brüt kâr"),
    "esas faaliyet kar marji": ("operating_profit", "esas faaliyet kâr marjı", "esas faaliyet kârı"),
    "faaliyet kar marji": ("operating_profit", "esas faaliyet kâr marjı", "esas faaliyet kârı"),
    "net kar marji": ("group_profit", "net kâr marjı", "dönem kârı/zararı"),
}
_METRICS = "|".join(f"(?P<{name}>{pattern})" for name, pattern in _METRIC_PATTERNS.items())
_METRICS += rf"|(?:konsolide )?(?P<margin>{'|'.join(_MARGIN_METRICS)})"
_QUESTION = re.compile(
    r"(?:(?P<company>koc holding|tupras)(?:'in|in)?\s+)?"
    rf"(?P<as_of>31 aralik\s+)?(?P<year>(?:19|20|21)\d{{2}})\s+"
    rf"(?(as_of)tarihli|yili(?:ndaki|nda)?)\s+(?:{_METRICS})\s+"
    r"(?:ne kadardir|ne kadar|nedir|"
    r"(?(margin)(?:yuzde )?kac(?:tir)?|kac (?P<inline_scale>bin|milyon|milyar) (?:tl|try)))"
    r"\s*\??"
    r"(?:\s+istenen tutari tek bir deger olarak (?P<requested_scale>bin|milyon|milyar) "
    r"(?:tl|try) cinsinden yaz\.?)?"
    r"(?:\s+zarar varsa tutari negatif isaretle yaz\.?)?"
)
_SCALES = {"bin": "thousand", "milyon": "million", "milyar": "billion"}
_COVER_PREFIXES = {
    "koc holding": ("koc holding",),
    "tupras": ("turkiye petrol rafinerileri", "tupras turkiye petrol rafinerileri"),
}
_ACCOUNTING_BASIS_QUESTION = re.compile(
    r"(?:konsolide )?finansal tablolar(?:i)? hangi "
    r"(?:muhasebe ve finansal raporlama|muhasebe|finansal raporlama) standartlari "
    r"(?:esas alinarak|uyarinca|kapsaminda|temelinde) hazirlanmistir\s*\??"
)
_TMS_TFRS_BASIS = re.compile(
    r"Türkiye Muhasebe Standartları\s*/\s*Türkiye Finansal Raporlama Standartları"
    r"\s*\([“\"”]?TMS\s*/\s*TFRS[“\"”]?\)"
    r"(?:\s+ile\s+bunlara\s+ilişkin\s+ek\s+ve\s+yorumları"
    r"(?:\s*\([“\"”]?TMS\s*/\s*TFRS[“\"”]?\))?)?"
    r"\s+esas\s+alınmıştır\.",
    re.IGNORECASE,
)


def accounting_basis_question(question: str) -> bool:
    return _ACCOUNTING_BASIS_QUESTION.fullmatch(" ".join(normalize_text(question).split())) is not None


def answer_accounting_basis(report: Report, question: str) -> tuple[str, list[dict]] | None:
    if not accounting_basis_question(question):
        return None
    for page, text in reconstruct_report_pages(report).items():
        if match := _TMS_TFRS_BASIS.search(text):
            return (
                "Finansal tablolar hazırlanırken Türkiye Muhasebe Standartları ve "
                "Türkiye Finansal Raporlama Standartları (TMS/TFRS) esas alınmıştır [S1].",
                [{
                    "source_id": "S1",
                    "filename": report.filename,
                    "page_number": page,
                    "excerpt": match.group(),
                }],
            )
    return None


def table_question(question: str) -> re.Match[str] | None:
    normalized = normalize_text(question).replace("’", "'")
    match = _QUESTION.fullmatch(" ".join(normalized.split()))
    if match and match["as_of"] and not match["total_assets"]:
        return None
    return match


def answer_from_table(
    report: Report, question: str, *, period_end_month: int | None = None,
) -> tuple[str, list[dict]] | None:
    matched = table_question(question)
    if matched is None:
        return None
    company = matched["company"]
    if company is not None:
        cover = " ".join(
            normalize_text(chunk.text) for chunk in report.chunks if chunk.page_number == 1
        ).strip()
        if not cover.startswith(_COVER_PREFIXES[company]):
            return None
    inline_scale, requested_scale = matched["inline_scale"], matched["requested_scale"]
    if inline_scale and requested_scale and inline_scale != requested_scale:
        return None
    year = int(matched["year"])
    if matched["margin"]:
        if requested_scale or period_end_month is not None:
            return None
        profit_metric, label, numerator = _MARGIN_METRICS[matched["margin"]]
        margin = verified_profit_margin(report, year, profit_metric)
        if margin is None:
            return None
        percentage = format(margin.percentage, ".2f").replace(".", ",")
        answer = (
            f"{year} yılı konsolide {label} %{percentage}. "
            f"{margin.profit} {numerator} [S1] ÷ {margin.revenue} gelir [S2] × 100."
        )
        return answer, [_source_payload(source) for source in margin.sources]
    scale = _SCALES.get(inline_scale or requested_scale)
    metric = next(metric for metric in _METRIC_PATTERNS if matched[metric] is not None)
    result = verified_report_value(
        report, metric, year, scale=scale, currency="TRY" if scale else None, period_end_month=period_end_month,
    )
    if result is None:
        return None
    value, source = result
    period = f"{year} yılının ilk {period_end_month} ayı" if period_end_month in (3, 6, 9) else f"{year} yılı"
    answer = f"{period} {METRIC_NAMES[metric]}: {value} [{source.source_id}]."
    return answer, [_source_payload(source)]


def _source_payload(source: ComparisonSource) -> dict:
    excerpts = (source.header_quote, source.metric_quote, source.row_quote, source.unit_quote, source.basis_quote)
    excerpt = "\n".join(dict.fromkeys(quote for quote in excerpts if quote))
    return {
        "source_id": source.source_id,
        "filename": source.filename,
        "page_number": source.page_number,
        "excerpt": excerpt,
    }
