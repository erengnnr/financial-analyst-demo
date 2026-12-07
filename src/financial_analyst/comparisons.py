"""Extract supported two-year financial tables and compare their exact cells."""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP, localcontext
import re
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, model_validator

from financial_analyst.documents import Report, reconstruct_report_pages
from financial_analyst.metrics import calculate_period_change

Metric = Literal["revenue", "operating_profit", "operating_cash_flow"]
MarginMetric = Literal["gross_margin", "operating_margin", "net_margin"]
ProfitMetric = Literal["gross_profit", "operating_profit", "group_profit"]
TableMetric = Literal[Metric, "gross_profit", "group_profit", "parent_profit", "total_assets", "operating_cash_flow"]
NumberFormat = Literal["tr", "en"]
Scale = Literal["ones", "thousand", "million", "billion"]
PriceBasisStatus = Literal["common_basis_explicit", "comparative_note", "note_provided", "unspecified"]
SCALE_FACTORS = {"ones": 1, "thousand": 1000, "million": 1000000, "billion": 1000000000}
SCALE_NAMES = {"ones": "", "thousand": "bin", "million": "milyon", "billion": "milyar"}
METRIC_NAMES = {
    "revenue": "konsolide gelir",
    "operating_profit": "konsolide esas faaliyet kârı",
    "gross_profit": "konsolide brüt kâr/zarar",
    "group_profit": "konsolide dönem kârı/zararı",
    "parent_profit": "dönem kârı/zararından ana ortaklık payı",
    "total_assets": "konsolide toplam varlıklar",
    "operating_cash_flow": "işletme faaliyetlerinden nakit akışları",
}
MARGIN_NUMERATORS: dict[MarginMetric, ProfitMetric] = {
    "gross_margin": "gross_profit",
    "operating_margin": "operating_profit",
    "net_margin": "group_profit",
}
MARGIN_NAMES = {
    "gross_margin": "Brüt kâr marjı",
    "operating_margin": "Esas faaliyet kâr marjı",
    "net_margin": "Net kâr marjı",
}
TURKISH_LABELS = {
    "revenue": {"gelirler", "hasılat", "toplam hasılat", "net satışlar", "satış gelirleri"},
    "operating_profit": {"esas faaliyet karı", "esas faaliyet karı (zararı)", "esas faaliyet karı/(zararı)", "faaliyet karı"},
    "gross_profit": {
        "brüt kar", "brüt kar (zarar)", "brüt kar (zararı)", "brüt kar/zarar",
        "brüt kar/(zarar)", "brüt kar veya zarar", "brüt zarar",
    },
    "group_profit": {
        "dönem karı", "dönem karı/zararı", "dönem karı/(zararı)",
        "dönem karı (zararı)", "dönem karı veya zararı", "net dönem karı",
        "net dönem karı (zararı)", "net dönem karı veya (zararı)",
    },
    "parent_profit": {
        "dönem karı/zararı - ana ortaklık payları",
        "dönem karı/(zararı) - ana ortaklık payları",
        "ana ortaklığa ait dönem karı", "ana ortaklığa ait net dönem karı",
    },
    "total_assets": {"toplam varlıklar", "varlıklar toplamı"},
    "operating_cash_flow": {
        "işletme faaliyetlerinden nakit akışları",
        "işletme faaliyetlerinden kaynaklanan nakit akışları",
        "işletme faaliyetlerinden kaynaklanan net nakit akışları",
    },
}
ENGLISH_LABELS = {
    "revenue": {"revenue", "revenues", "total revenue", "net sales"},
    "operating_profit": {"operating profit", "operating income"},
}
UNIT_RE = re.compile(
    r"\b(?:(bin|milyon|milyar|thousands?|millions?|billions?)\s+)?"
    r"(Türk\s+Lirası|TL|TRY|USD|EUR|GBP)\b", re.IGNORECASE,
)
YEAR_TOKEN = r"((?:19|20|21)\d{2})(\d{1,2}|[¹²³⁴⁵⁶⁷⁸⁹])?"
_INCOME_STATEMENT_TITLES = {
    "konsolide gelir tablosu",
    "konsolide kar veya zarar tablolari",
    "konsolide kar veya zarar tablosu",
    "konsolide kar veya zarar ve diğer kapsamli gelir tablosu",
}
_METRIC_STATEMENT_TITLES = {
    "gross_profit": _INCOME_STATEMENT_TITLES,
    "group_profit": _INCOME_STATEMENT_TITLES,
    "parent_profit": _INCOME_STATEMENT_TITLES,
    "total_assets": {
        "konsolide bilanço", "konsolide finansal durum tablosu",
        "konsolide finansal durum tablolari",
    },
    "operating_cash_flow": {
        "konsolide nakit akiş tablosu", "konsolide nakit akiş tablolari",
        "konsolide nakit akişlari tablosu",
    },
}
_YEAR_END_COLUMNS = re.compile(
    r"(?:varliklar )?(?:notlar )?31 aralik ((?:19|20|21)\d{2}) 31 aralik ((?:19|20|21)\d{2})"
)
_YEAR_START_COLUMNS = re.compile(r"1 ocak\s*[-–—]\s*1 ocak\s*[-–—]")
_BASIS_PRIORITIES = {"common_basis_explicit": 0, "comparative_note": 1, "note_provided": 2, "unspecified": 3}
_PROFIT_DISTRIBUTION = {
    "dönem karinin dağilimi",
    "dönem karinin/(zararinin) dağilimi",
    "dönem karinin (zararinin) dağilimi",
    "dönem karinin veya zararinin dağilimi",
}
_CONTINUING_OPERATIONS_RESULTS = {
    "sürdürülen faaliyetler dönem kari",
    "sürdürülen faaliyetler dönem kari (zarari)",
}
_PROFIT_SHARE_LABELS = {"ana ortaklik paylari", "kontrol gücü olmayan paylar"}


class ComparisonRequest(BaseModel):
    document_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    metric: Metric | MarginMetric = "revenue"
    base_year: int = Field(ge=1900, le=2100)
    current_year: int = Field(ge=1900, le=2100)
    period_end_month: Literal[3, 6, 9, 12] | None = None
    number_format: NumberFormat = "tr"
    currency: Literal["TRY", "USD", "EUR", "GBP"] | None = None

    @model_validator(mode="after")
    def chronological_years(self):
        if self.base_year >= self.current_year:
            raise ValueError("base_year, current_year değerinden küçük olmalı.")
        return self


class PeriodValue(BaseModel):
    year: int
    reported_value: Decimal
    normalized_value: Decimal


class ComparisonSource(BaseModel):
    source_id: str
    filename: str
    page_number: int
    header_quote: str
    row_quote: str
    metric_quote: str
    unit_quote: str
    basis_quote: str | None


@dataclass(frozen=True)
class VerifiedProfitMargin:
    percentage: Decimal
    profit: str
    revenue: str
    sources: tuple[ComparisonSource, ComparisonSource]


class ComparisonResponse(BaseModel):
    document_id: str
    metric: Metric
    period_end_month: int = 12
    currency: str
    scale: Scale
    scale_multiplier: int
    base_period: PeriodValue
    current_period: PeriodValue
    reported_difference: Decimal
    normalized_difference: Decimal
    percentage_change: Decimal | None
    percentage_unavailable_reason: str | None
    comparison_basis: Literal["as_presented_same_table"] = "as_presented_same_table"
    price_basis_note: str | None
    price_basis_date: date | None
    price_basis_status: PriceBasisStatus
    explanation: str
    sources: list[ComparisonSource]


class MarginPeriod(BaseModel):
    year: int
    margin_percent: Decimal


class MarginComparisonResponse(BaseModel):
    document_id: str
    metric: MarginMetric
    period_end_month: int = 12
    base_period: MarginPeriod
    current_period: MarginPeriod
    percentage_point_change: Decimal
    comparison_basis: Literal["as_presented_same_table"] = "as_presented_same_table"
    price_basis_note: str | None
    price_basis_date: date | None
    price_basis_status: PriceBasisStatus
    explanation: str
    sources: list[ComparisonSource]


class NoComparableTable(ValueError):
    pass


class ConflictingTables(ValueError):
    pass


@dataclass(frozen=True)
class _Table:
    page: int
    years: tuple[int, int]
    values: tuple[Decimal, Decimal]
    raw_values: tuple[str, str]
    currency: str
    scale: str
    header: str
    row: str
    unit: str
    basis_note: str | None
    basis_date: date | None
    basis_status: str
    metric_quote: str


def _normal(text: str) -> str:
    text = text.casefold().replace("ı", "i").replace("\u0307", "").replace("â", "a")
    return " ".join(text.split())


_GROUP_RESULT_LABELS = {_normal(label) for label in TURKISH_LABELS["group_profit"]} | _CONTINUING_OPERATIONS_RESULTS


def parse_report_number(raw: str, number_format: NumberFormat) -> Decimal:
    text = raw.strip().replace("−", "-")
    negative = text.startswith("(") and text.endswith(")")
    if negative:
        text = text[1:-1]
    grouping, decimal = (".", ",") if number_format == "tr" else (",", ".")
    pattern = rf"-?(?:\d{{1,3}}(?:{re.escape(grouping)}\d{{3}})+|\d+)(?:{re.escape(decimal)}\d+)?"
    if not re.fullmatch(pattern, text) or (negative and text.startswith("-")):
        raise ValueError("Sayı biçimi ayrıştırılamadı.")
    if sum(character.isdigit() for character in text) > 30:
        raise ValueError("Desteklenen sayı hassasiyeti aşıldı.")
    value = Decimal(text.replace(grouping, "").replace(decimal, "."))
    return -value if negative else value


def _header_years(line: str, page_text: str) -> tuple[int, int] | None:
    # A bare year header, an optional unit, or a section heading such as a) Gelirler.
    text = re.sub(r"\([^)]*\)", "", line).strip()
    text = re.sub(r"^[a-zçğıöşü]\)\s*[^\d]+", "", text, flags=re.IGNORECASE)
    match = re.fullmatch(rf"{YEAR_TOKEN}\s+{YEAR_TOKEN}", text)
    if not match:
        return None
    first, marker1, second, marker2 = match.groups()
    for year, marker in [(first, marker1), (second, marker2)]:
        if marker and marker.isascii() and not re.search(rf"\({re.escape(marker)}\)[^\n]*\b{year}\b", page_text):
            return None
    years = int(first), int(second)
    return years if years[0] != years[1] else None


def _unit(line: str) -> tuple[str, str] | None:
    matches = list(UNIT_RE.finditer(line))
    if not matches:
        return None
    currencies = {"TRY" if _normal(m[2]) in {"tl", "try", "türk lirasi"} else m[2].upper() for m in matches}
    if len(currencies) != 1:
        return None
    scaled = [m for m in matches if m[1]]
    scales = set()
    for match in scaled:
        word = _normal(match[1])
        scales.add("billion" if word in {"milyar", "billion", "billions"} else "million" if word in {"milyon", "million", "millions"} else "thousand")
    if len(scales) > 1:
        return None
    return next(iter(currencies)), next(iter(scales)) if scales else "ones"


def _basis(lines: list[str]) -> tuple[str | None, date | None, str]:
    notes = [
        line for line in lines if re.search(r"\b(?:satin alma gücü|alim gücü|purchasing power)", _normal(line))
    ]
    if not notes:
        return None, None, "unspecified"
    note = "\n".join(notes)
    dates = set()
    for day, month, year in re.findall(r"\b(\d{1,2})[./](\d{1,2})[./](\d{4})\b", note):
        try:
            dates.add(date(int(year), int(month), int(day)))
        except ValueError:
            pass
    months = {"ocak": 1, "şubat": 2, "mart": 3, "nisan": 4, "mayıs": 5, "haziran": 6, "temmuz": 7, "ağustos": 8, "eylül": 9, "ekim": 10, "kasım": 11, "aralık": 12}
    for day, month, year in re.findall(r"\b(\d{1,2})\s+([a-zçğıöşü]+)\s+(\d{4})\b", _normal(note)):
        months = {_normal(name): value for name, value in months.items()}
        if month in months:
            try:
                dates.add(date(int(year), months[month], int(day)))
            except ValueError:
                pass
    if len(dates) > 1:
        raise ConflictingTables("Satın alma gücü notunda birden fazla tarih var; otomatik karşılaştırma durduruldu.")
    status = "common_basis_explicit" if re.search(r"\btutarlar,? aksi", _normal(note)) else "comparative_note" if re.search(r"\b\d{4}\s+için", _normal(note)) else "note_provided"
    return note, next(iter(dates), None), status


def _annual_header(lines: list[str], index: int) -> tuple[int, int] | None:
    """Read adjacent Jan–Dec column headings split over four PDF lines."""
    if index < 3:
        return None
    first_start, first_end, second_start, second_end = map(_normal, lines[index - 3:index + 1])
    if any(not re.fullmatch(r"1 ocak\s*[-–—]", start) for start in (first_start, second_start)):
        return None
    first = re.fullmatch(r"31 aralik ((?:19|20|21)\d{2})", first_end)
    second = re.fullmatch(r"31 aralik ((?:19|20|21)\d{2})", second_end)
    if first and second and first[1] != second[1]:
        return int(first[1]), int(second[1])
    return None


def _dated_statement_header(
    lines: list[str], index: int, *, full_year: bool,
) -> tuple[tuple[int, int], str] | None:
    """Verify point-in-time columns for balance sheets and full years for cash flows."""
    if full_year and (years := _annual_header(lines, index)) is not None:
        return years, "\n".join(lines[index - 3:index + 1])
    match = _YEAR_END_COLUMNS.fullmatch(_normal(lines[index]))
    if match is None or match[1] == match[2]:
        return None
    years = int(match[1]), int(match[2])
    if not full_year:
        return years, lines[index]
    if index > 0 and _YEAR_START_COLUMNS.fullmatch(_normal(lines[index - 1])):
        return years, "\n".join(lines[index - 1:index + 1])
    return None


def _row_label(text: str) -> str:
    label = _normal(re.sub(r"\s*\(\*\)|\s+\d+$", "", text))
    return re.sub(r"\s*/\s*", "/", label)


def _parent_profit_heading(lines: list[str], row: int, header: int) -> str | None:
    previous = row - 1
    preceding_cells = lines[previous].rsplit(maxsplit=2)
    if len(preceding_cells) == 3 and _row_label(preceding_cells[0]) == "kontrol gücü olmayan paylar":
        previous -= 1
    if previous > header and _normal(lines[previous]).rstrip(":") in _PROFIT_DISTRIBUTION:
        return lines[previous]
    return None


def _matching_profit_distribution(
    lines: list[str], row: int, result: tuple[Decimal, ...], number_format: NumberFormat,
) -> str | None:
    """Verify that the continuing-operations result equals the full allocation."""
    distribution = lines[row + 1:row + 4]
    if len(distribution) != 3:
        return None
    shares = {}
    try:
        if _normal(distribution[0]).rstrip(":") not in _PROFIT_DISTRIBUTION:
            label, *cells = distribution[0].rsplit(maxsplit=len(result))
            if _normal(label).rstrip(":") not in _PROFIT_DISTRIBUTION:
                return None
            if tuple(parse_report_number(cell, number_format) for cell in cells) != result:
                return None
        for line in distribution[1:]:
            label, *cells = line.rsplit(maxsplit=len(result))
            if len(cells) != len(result):
                return None
            shares[_row_label(label)] = tuple(parse_report_number(cell, number_format) for cell in cells)
    except ValueError:
        return None
    if shares.keys() != _PROFIT_SHARE_LABELS:
        return None
    with localcontext() as context:
        context.prec = 64
        total = tuple(sum(column) for column in zip(*shares.values(), strict=True))
    return "\n".join(distribution) if total == result else None


def _tables(
    page: int, text: str, metric: TableMetric, required_years: set[int],
    number_format: NumberFormat, currency_filter: str | None,
    *, turkish_only: bool = False, income_statement_only: bool = False,
) -> list[_Table]:
    normal = _normal(text)
    statement_titles = _INCOME_STATEMENT_TITLES if income_statement_only else _METRIC_STATEMENT_TITLES.get(metric)
    scopes = ("konsolide gelir tablosu", "bölümlere göre raporlama", "konsolide kar veya zarar")
    labels = TURKISH_LABELS[metric]
    if not turkish_only:
        scopes += ("consolidated income statement", "consolidated statement of profit")
        labels = labels | ENGLISH_LABELS.get(metric, set())
    if "vergi usul" in normal or (statement_titles is None and not any(_normal(scope) in normal for scope in scopes)):
        return []
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    statement = next(
        (index for index, line in enumerate(lines) if _normal(line) in (statement_titles or _INCOME_STATEMENT_TITLES)),
        -1,
    )
    if statement_titles is not None and statement == -1:
        return []
    dated_columns = metric in ("total_assets", "operating_cash_flow")
    split_headers = {}
    if not dated_columns and (statement != -1 or any(
        _normal(line).startswith(("konsolide kar veya zarar tablolari", "konsolide gelir tablosu"))
        for line in lines
    )):
        split_headers = {
            index: years for index in range(len(lines))
            if (years := _annual_header(lines, index)) is not None
        }
    if not dated_columns and "net parasal pozisyon" in normal and (
        not split_headers
        or any(re.match(r"(?:not|dipnot)\s+\d+\b.*net parasal pozisyon", _normal(line)) for line in lines)
    ):
        return []
    header = None
    section = ""
    section_line = ""
    found = []
    metric_labels = {_normal(label) for label in labels}
    for index, line in enumerate(lines):
        if statement_titles is not None:
            if index <= statement:
                continue
            normalized_line = _normal(line)
            if normalized_line.startswith("konsolide "):
                break
            if metric == "group_profit" and normalized_line.rstrip(":") in _PROFIT_DISTRIBUTION:
                break
        if re.match(r"^[a-zçğıöşü]\)", line, flags=re.IGNORECASE):
            section_line = line
            section = _normal(re.sub(r"^[a-zçğıöşü]\)\s*", "", line, flags=re.IGNORECASE))
            section = re.sub(r"\s+(?:19|20|21)\d{2}.*$", "", section)
        if dated_columns:
            dated_header = _dated_statement_header(lines, index, full_year=metric == "operating_cash_flow")
            years, header_quote = dated_header if dated_header is not None else (None, line)
        else:
            years = _header_years(line, text)
            header_quote = line
            if years is None and index in split_headers:
                years = split_headers[index]
                header_quote = "\n".join(lines[index - 3:index + 1])
        if years is not None:
            if statement_titles is not None and header is not None:
                break
            if dated_columns:
                header_quote = f"{lines[statement]}\n{header_quote}"
            header = (index, header_quote, years)
            continue
        if header is None or not required_years.issubset(header[2]):
            continue
        cells = line.rsplit(maxsplit=2)
        if len(cells) != 3:
            continue
        label = _row_label(cells[0])
        continuing_result = metric == "group_profit" and label in _CONTINUING_OPERATIONS_RESULTS
        if label in metric_labels or continuing_result:
            metric_quote = line
        elif not (dated_columns or income_statement_only) and label == "konsolide" and section in metric_labels:
            metric_quote = section_line
        elif metric == "parent_profit" and label == "ana ortaklik paylari":
            metric_quote = _parent_profit_heading(lines, index, header[0])
            if metric_quote is None:
                continue
        else:
            continue
        try:
            values = tuple(parse_report_number(cell, number_format) for cell in cells[1:])
        except ValueError:
            continue
        if continuing_result:
            metric_quote = _matching_profit_distribution(lines, index, values, number_format)
            if metric_quote is None:
                continue
        unit_candidates = [(header[1], _unit(header[1]))]
        unit_lines = lines[statement + 1:header[0]] if dated_columns or income_statement_only else lines
        unit_candidates += [
            (candidate, _unit(candidate)) for candidate in unit_lines
            if "tutarlar aksi" in _normal(candidate) or "amounts" in _normal(candidate)
        ]
        if (dated_columns or income_statement_only) and len({unit for _, unit in unit_candidates if unit is not None}) > 1:
            continue
        unit_info = next(((quote, unit) for quote, unit in unit_candidates if unit is not None), None)
        if unit_info is None:
            continue
        quote, (currency, scale) = unit_info
        if currency_filter is not None and currency_filter != currency:
            continue
        note, basis_date, status = _basis(lines)
        found.append(_Table(
            page, header[2], values, tuple(cells[1:]), currency, scale, header[1],
            line, quote, note, basis_date, status, metric_quote,
        ))
    return found


def _period_column_header(
    lines: list[str], start: int, end_date: str, standalone_quarter_start: str | None,
    *, euro_columns: int = 0, paired_dates_only: bool = False,
) -> tuple[int, tuple[int, ...], tuple[int, int]] | None:
    """Verify cumulative column positions, including tables with quarterly columns."""
    january = r"1 ocak\s*[-–—]"
    closing = rf"{end_date}\s+((?:19|20|21)\d{{2}})"
    patterns = [
        (rf"{january}\s+{january}\s+{closing}\s+{closing}", (0, 1)),
        (rf"{january}\s+{closing}\s+{january}\s+{closing}", (0, 1)),
        (rf"{january}\s+{january}\s+{end_date}\s+{end_date}\s+((?:19|20|21)\d{{2}})\s+((?:19|20|21)\d{{2}})", (0, 1)),
    ]
    if standalone_quarter_start:
        quarter = rf"1 {standalone_quarter_start}\s*[-–—]"
        patterns.append((
            rf"{january}\s+{quarter}\s+{january}\s+{quarter}\s+{closing}\s+{closing}\s+{closing}\s+{closing}",
            (0, 2),
        ))
    if euro_columns == 2:
        patterns.append((rf"(?:{january}\s+){{4}}" + r"\s+".join([closing] * 4), (0, 1)))
    if euro_columns == 4 and standalone_quarter_start:
        period_columns = rf"(?:{january}\s+){{2}}(?:{quarter}\s+){{2}}"
        patterns.append((rf"(?:{period_columns}){{2}}" + r"\s+".join([closing] * 8), (0, 1)))
    if paired_dates_only:
        patterns.append((rf"{closing}\s+{closing}", (0, 1)))
    for end in range(start + 1, min(start + 13, len(lines)) + 1):
        header = _normal(" ".join(lines[start:end]))
        header = re.sub(r"\b(?:dipnot|referanslari|notlar|kar veya zarar kismi)\s+", "", header)
        starts = re.findall(r"\b1 [a-zçğıöşü]+ ((?:19|20|21)\d{2})\s*[-–—]", header)
        header = re.sub(r"(\b1 [a-zçğıöşü]+) (?:19|20|21)\d{2}(\s*[-–—])", r"\1\2", header)
        for pattern, columns in patterns:
            if match := re.fullmatch(pattern, header):
                years = tuple(map(int, match.groups()))
                if starts and tuple(map(int, starts)) != years:
                    return None
                if euro_columns:
                    domestic = years[:euro_columns]
                    if len(years) != 2 * euro_columns or domestic != years[euro_columns:]:
                        continue
                    if euro_columns == 4 and domestic[:2] != domestic[2:]:
                        return None
                elif len(years) == 4 and (years[0] != years[1] or years[2] != years[3]):
                    return None
                return end, years, columns
    return None


def _explicit_period_tables(
    page: int, text: str, metric: TableMetric, required_years: set[int],
    number_format: NumberFormat, currency_filter: str | None, period_end_month: int,
) -> list[_Table]:
    """Read explicitly dated Turkish statements with wrapped headings and columns."""
    end_date = {3: "31 mart", 6: "30 haziran", 9: "30 eylül", 12: "31 aralik"}.get(period_end_month)
    if end_date is None or "vergi usul" in _normal(text):
        return []
    current, previous = max(required_years), min(required_years)
    title_prefix = (
        rf"{end_date}\s*{current} tarihinde sona eren (?:döneme|yila) ait"
        rf"|1 ocak\s*[-–—]\s*{end_date}\s+{current}(?: ve {previous} hesap dönemlerine| dönemine) ait"
    )
    months = {3: "üç", 6: "alti", 9: "dokuz", 12: "on iki"}
    paired_period_title = (
        rf"{end_date} {current} ve {previous} tarihlerinde sona eren {months[period_end_month]} aylik ara dönemlere ait"
    )
    cash_flow = metric == "operating_cash_flow"
    titles = _METRIC_STATEMENT_TITLES[metric] if cash_flow else _INCOME_STATEMENT_TITLES
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    heading = re.compile(rf"(?P<period>{title_prefix}|{paired_period_title}) (?:ara dönem )?(?:özet )?(?P<title>.+)")
    for index in range(min(12, len(lines))):
        for statement_end in range(index + 1, min(index + 5, len(lines) + 1)):
            match = heading.fullmatch(_normal(" ".join(lines[index:statement_end])))
            if match and match["title"] in titles:
                break
        else:
            continue
        paired_dates_only = cash_flow and re.fullmatch(paired_period_title, match["period"]) is not None
        break
    else:
        return []

    for start in range(statement_end, min(statement_end + 30, len(lines))):
        line = re.sub(r"^(?:dipnot|referanslari|notlar)\s+", "", _normal(lines[start]))
        if not line.startswith("1 ocak") and not (paired_dates_only and line.startswith(end_date)):
            continue
        quarter_start = None if cash_flow else {6: "nisan", 9: "temmuz"}.get(period_end_month)
        euro_columns = 0
        if euro_labels := re.search(r"\b((?:avro\s+){1,3}avro)$", _normal(" ".join(lines[max(start - 2, statement_end):start]))):
            euro_columns = euro_labels[1].count("avro")
        header = _period_column_header(
            lines, start, end_date, quarter_start, euro_columns=euro_columns, paired_dates_only=paired_dates_only,
        )
        if header is not None:
            break
    else:
        return []
    stop, all_years, columns = header
    years = (all_years[columns[0]], all_years[columns[1]])
    if set(years) != required_years:
        return []
    metadata = lines[statement_end:start]
    unit_lines = [(line, _unit(line)) for line in metadata if re.search(r"\btutarlar,? aksi", _normal(line))]
    units = {unit for _, unit in unit_lines if unit is not None}
    if len(units) != 1:
        return []
    currency, scale = units.pop()
    if euro_columns and currency != "TRY":
        return []
    if currency_filter is not None and currency_filter != currency:
        return []
    unit_quote = next(line for line, unit in unit_lines if unit == (currency, scale))
    note, basis_date, status = _basis(metadata)
    allowed_labels = {_normal(label) for label in TURKISH_LABELS[metric]}
    quote = "\n".join(lines[index:statement_end] + lines[max(statement_end, start - 2) if euro_columns else start:stop])
    found = []
    for index in range(stop, len(lines)):
        line = lines[index]
        normalized = _normal(line)
        if normalized.startswith("konsolide ") or normalized == "diğer kapsamli gelir kismi":
            break
        label, *cells = line.rsplit(maxsplit=len(all_years))
        if cash_flow:
            label = re.sub(r"^[A-Z]\.\s+", "", label)
        label = _row_label(label)
        continuing = metric == "group_profit" and label in _CONTINUING_OPERATIONS_RESULTS
        parent_share = metric == "parent_profit" and label == "ana ortaklik paylari" and index >= stop + 3
        if len(cells) != len(all_years) or not (label in allowed_labels or continuing or parent_share):
            continue
        try:
            amounts = tuple(parse_report_number(cell, number_format) for cell in cells)
            metric_quote = line
            if continuing:
                metric_quote = _matching_profit_distribution(lines, index, amounts, number_format)
            elif parent_share:
                group_label, *group_cells = lines[index - 3].rsplit(maxsplit=len(all_years))
                if _row_label(group_label) not in _GROUP_RESULT_LABELS:
                    continue
                group_totals = tuple(parse_report_number(cell, number_format) for cell in group_cells)
                if len(group_totals) != len(all_years):
                    continue
                metric_quote = _matching_profit_distribution(lines, index - 3, group_totals, number_format)
        except ValueError:
            continue
        if metric_quote is not None:
            found.append(_Table(
                page, years, tuple(amounts[column] for column in columns),
                tuple(cells[column] for column in columns), currency, scale, quote,
                line, unit_quote, note, basis_date, status, metric_quote,
            ))
    return found


def _comparison_tables(
    page: int, text: str, metric: TableMetric, years: set[int],
    number_format: NumberFormat, currency_filter: str | None, period_end_month: int,
    *, income_statement_only: bool = False,
) -> list[_Table]:
    explicit = _explicit_period_tables(page, text, metric, years, number_format, currency_filter, period_end_month)
    if period_end_month != 12:
        return explicit
    return explicit + _tables(
        page, text, metric, years, number_format, currency_filter,
        turkish_only=income_statement_only, income_statement_only=income_statement_only,
    )


def verified_report_value(
    report: Report, metric: TableMetric, year: int, *, scale: str | None = None,
    currency: str | None = None,
    period_end_month: int | None = None,
) -> tuple[str, ComparisonSource] | None:
    """Find one value only if every supported table agrees on amount and basis."""
    try:
        candidates = []
        for page, text in reconstruct_report_pages(report).items():
            if period_end_month is None:
                candidates.extend(_tables(page, text, metric, {year}, "tr", currency, turkish_only=True))
            elif metric != "total_assets":
                candidates.extend(_comparison_tables(
                    page, text, metric, {year - 1, year}, "tr", currency, period_end_month,
                ))
    except ConflictingTables:
        return None
    if not candidates:
        return None
    with localcontext() as context:
        context.prec = 50
        amounts = {
            (table.currency, table.values[table.years.index(year)] * SCALE_FACTORS[table.scale])
            for table in candidates
        }
    dates = {table.basis_date for table in candidates if table.basis_date is not None}
    if len(amounts) != 1 or len(dates) > 1:
        return None
    exact_scale = [table for table in candidates if scale is None or table.scale == scale]
    if not exact_scale:
        return None
    selected = min(exact_scale, key=lambda table: _BASIS_PRIORITIES[table.basis_status])
    return _display_table_value(selected, year), _comparison_source(report, selected)


def _select_margin_rows(
    report: Report,
    years: set[int],
    profit_metric: ProfitMetric,
    number_format: NumberFormat = "tr",
    currency: str | None = None,
    *,
    period_end_month: int | None = None,
) -> tuple[_Table, _Table]:
    """Find matching profit and revenue rows that cover every requested year."""
    pairs: list[tuple[_Table, _Table]] = []
    for page, text in reconstruct_report_pages(report).items():
        if any(_normal(line).startswith("finans sektörü faaliyetleri hasilati ") for line in text.splitlines()):
            # A separate financial-sector revenue row may belong in the
            # denominator. Do not divide consolidated profit by sales alone.
            continue

        def rows(metric: TableMetric) -> list[_Table]:
            if period_end_month is not None:
                return _comparison_tables(
                    page, text, metric, years, number_format, currency, period_end_month,
                    income_statement_only=True,
                )
            return _tables(
                page, text, metric, years, number_format, currency, turkish_only=True, income_statement_only=True,
            )

        profits = rows(profit_metric)
        if not profits:
            continue
        revenues = rows("revenue")
        pairs.extend(
            (profit, revenue)
            for profit in profits for revenue in revenues
            if (profit.header, profit.years, profit.currency, profit.scale)
            == (revenue.header, revenue.years, revenue.currency, revenue.scale)
        )
    if not pairs:
        raise NoComparableTable("İstenen dönemin kârı ve geliri aynı konsolide gelir tablosunda doğrulanamadı.")

    ordered_years = sorted(years)
    with localcontext() as context:
        context.prec = 50
        signatures = {
            (
                revenue.currency,
                tuple(profit.values[profit.years.index(year)] * SCALE_FACTORS[profit.scale] for year in ordered_years),
                tuple(revenue.values[revenue.years.index(year)] * SCALE_FACTORS[revenue.scale] for year in ordered_years),
            )
            for profit, revenue in pairs
        }
    dates = {table.basis_date for pair in pairs for table in pair if table.basis_date is not None}
    if len(signatures) != 1 or len(dates) > 1:
        raise ConflictingTables("Kaynak tablolardaki kâr, gelir, para birimi veya satın alma gücü tarihi uyuşmuyor.")
    _, _, revenues = next(iter(signatures))
    if any(value <= 0 for value in revenues):
        raise NoComparableTable("Marj hesaplamak için istenen her dönemin geliri sıfırdan büyük olmalı.")
    return min(pairs, key=lambda pair: _BASIS_PRIORITIES[pair[0].basis_status])


def _margin_percent(profit: _Table, revenue: _Table, year: int) -> Decimal:
    index = profit.years.index(year)
    return profit.values[index] / revenue.values[index] * 100


def _round_percentage(value: Decimal) -> Decimal:
    rounded = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return rounded if rounded else rounded.copy_abs()


def verified_profit_margin(report: Report, year: int, profit_metric: ProfitMetric) -> VerifiedProfitMargin | None:
    """Calculate the margin only from two rows of the same income statement."""
    try:
        profit, revenue = _select_margin_rows(report, {year}, profit_metric)
    except (NoComparableTable, ConflictingTables):
        return None
    with localcontext() as context:
        context.prec = 128
        percentage = _round_percentage(_margin_percent(profit, revenue, year))
    return VerifiedProfitMargin(
        percentage=percentage,
        profit=_display_table_value(profit, year),
        revenue=_display_table_value(revenue, year),
        sources=(_comparison_source(report, profit), _comparison_source(report, revenue, source_id="S2")),
    )


def _display_table_value(table: _Table, year: int) -> str:
    value = table.raw_values[table.years.index(year)]
    if value.startswith("("):
        value = f"-{value[1:-1]}"
    display_currency = "TL" if table.currency == "TRY" else table.currency
    unit = f"{SCALE_NAMES[table.scale]} {display_currency}".strip()
    return f"{value} {unit}"


def _comparison_source(report: Report, table: _Table, *, source_id: str = "S1") -> ComparisonSource:
    return ComparisonSource(
        source_id=source_id, filename=report.filename, page_number=table.page,
        header_quote=table.header, row_quote=table.row, metric_quote=table.metric_quote,
        unit_quote=table.unit, basis_quote=table.basis_note,
    )


def _compare_margin_periods(
    report: Report, request: ComparisonRequest, metric: MarginMetric, period_end_month: int,
) -> MarginComparisonResponse:
    profit, revenue = _select_margin_rows(
        report, {request.base_year, request.current_year}, MARGIN_NUMERATORS[metric],
        request.number_format, request.currency, period_end_month=period_end_month,
    )
    with localcontext() as context:
        context.prec = 128
        base = _margin_percent(profit, revenue, request.base_year)
        current = _margin_percent(profit, revenue, request.current_year)
        base_percent = _round_percentage(base)
        current_percent = _round_percentage(current)
        point_change = _round_percentage(current - base)

    return MarginComparisonResponse(
        document_id=report.document_id, metric=metric,
        period_end_month=period_end_month,
        base_period=MarginPeriod(year=request.base_year, margin_percent=base_percent),
        current_period=MarginPeriod(year=request.current_year, margin_percent=current_percent),
        percentage_point_change=point_change,
        price_basis_note=profit.basis_note, price_basis_date=profit.basis_date, price_basis_status=profit.basis_status,
        explanation=f"{MARGIN_NAMES[metric]} her yıl için kaynaklardaki ilgili kârın gelire bölünüp 100 ile çarpılmasıyla hesaplandı. Fark, yuvarlama öncesindeki oranlardan alındı.",
        sources=[_comparison_source(report, profit), _comparison_source(report, revenue, source_id="S2")],
    )


def compare_report_periods(
    report: Report, request: ComparisonRequest, *, period_end_month: int | None = None,
) -> ComparisonResponse | MarginComparisonResponse:
    if period_end_month is not None and request.period_end_month not in (None, period_end_month):
        raise NoComparableTable("İstenen karşılaştırma dönemi resmî raporun dönemiyle eşleşmiyor.")
    period_end_month = period_end_month or request.period_end_month or 12
    if request.metric in MARGIN_NUMERATORS:
        return _compare_margin_periods(report, request, request.metric, period_end_month)
    candidates = []
    for page, text in reconstruct_report_pages(report).items():
        candidates.extend(_comparison_tables(
            page, text, request.metric, {request.base_year, request.current_year},
            request.number_format, request.currency, period_end_month,
        ))
    if not candidates:
        raise NoComparableTable("İstenen yıllar ve kalem, desteklenen iki sütunlu konsolide tabloda birlikte bulunamadı. Yılları, sayı biçimini ve para birimini kontrol edin.")
    signatures = set()
    with localcontext() as context:
        context.prec = 50
        for candidate in candidates:
            amounts = {year: value * SCALE_FACTORS[candidate.scale] for year, value in zip(candidate.years, candidate.values, strict=True)}
            signatures.add((candidate.currency, amounts[request.base_year], amounts[request.current_year]))
    if len(signatures) != 1:
        raise ConflictingTables("Kaynak tablolarda farklı tutar veya para birimleri bulundu; otomatik karşılaştırma durduruldu.")
    dates = {candidate.basis_date for candidate in candidates if candidate.basis_date is not None}
    if len(dates) > 1:
        raise ConflictingTables("Kaynak tablolarda farklı satın alma gücü tarihleri bulundu.")
    selected = min(candidates, key=lambda item: _BASIS_PRIORITIES[item.basis_status])
    factor = SCALE_FACTORS[selected.scale]
    values = dict(zip(selected.years, selected.values, strict=True))
    raw_values = dict(zip(selected.years, selected.raw_values, strict=True))
    reported = calculate_period_change(values[request.base_year], values[request.current_year])
    with localcontext() as context:
        context.prec = 50
        base = PeriodValue(year=request.base_year, reported_value=values[request.base_year], normalized_value=values[request.base_year] * factor)
        current = PeriodValue(year=request.current_year, reported_value=values[request.current_year], normalized_value=values[request.current_year] * factor)
        difference = current.normalized_value - base.normalized_value
    unit = f"{SCALE_NAMES[selected.scale]} {selected.currency}".strip()
    period = "yılında" if period_end_month == 12 else f"yılının ilk {period_end_month} ayında"
    explanation = f"Raporda sunulan {METRIC_NAMES[request.metric]}, {request.base_year} {period} {raw_values[request.base_year]} {unit}, {request.current_year} {period} {raw_values[request.current_year]} {unit} olarak verilmiştir."
    if reported.percentage is not None:
        direction = "artmıştır" if reported.difference > 0 else "azalmıştır" if reported.difference < 0 else "değişmemiştir"
        percent = str(abs(reported.percentage)).replace(".", ",")
        explanation += (" Tutar değişmemiştir." if reported.difference == 0 else f" Bu değerler üzerinden tutar yaklaşık %{percent} {direction}.")
    else:
        reason = "sıfır" if base.reported_value == 0 else "negatif"
        explanation += f" Başlangıç değeri {reason} olduğu için yüzde değişim hesaplanmamıştır."
    return ComparisonResponse(
        document_id=report.document_id, metric=request.metric, currency=selected.currency,
        period_end_month=period_end_month,
        scale=selected.scale, scale_multiplier=factor, base_period=base, current_period=current,
        reported_difference=reported.difference, normalized_difference=difference,
        percentage_change=reported.percentage, percentage_unavailable_reason=reported.percentage_unavailable_reason,
        price_basis_note=selected.basis_note, price_basis_date=selected.basis_date, price_basis_status=selected.basis_status,
        explanation=explanation,
        sources=[_comparison_source(report, selected)],
    )
