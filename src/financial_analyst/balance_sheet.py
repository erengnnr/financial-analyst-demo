"""Read two-date balance sheets and derive source-backed financial debt."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext
import re
from typing import Literal

from pydantic import BaseModel

from financial_analyst.comparisons import (
    ComparisonSource, ConflictingTables, NoComparableTable,
    _basis, _normal, _row_label, _unit, parse_report_number,
)
from financial_analyst.documents import Report, reconstruct_report_pages


_TITLE = re.compile(r"(?:.+ tarihi itibariyla )?konsolide (?:finansal durum tablosu|finansal durum tablolari|bilanço)")
_COLUMN_DAYS = {"31 mart": (3, 31), "30 haziran": (6, 30), "30 eylül": (9, 30), "31 aralik": (12, 31)}
_COLUMNS = re.compile(rf"\b({'|'.join(_COLUMN_DAYS)})\s+((?:19|20|21)\d{{2}})\b")
_CASH = "nakit ve nakit benzerleri"
_DEBT_LABELS = (
    "kisa vadeli borçlanmalar",
    "uzun vadeli borçlanmalarin kisa vadeli kisimlari",
    "uzun vadeli borçlanmalar",
)


class DebtIndicator(BaseModel):
    metric: Literal["cash_and_equivalents", "gross_financial_debt", "net_financial_debt"]
    base_value: Decimal
    current_value: Decimal
    difference: Decimal


class DebtReview(BaseModel):
    base_date: date
    current_date: date
    currency: str
    scale: str
    price_basis_date: date
    indicators: list[DebtIndicator]
    sources: list[ComparisonSource]


@dataclass(frozen=True)
class _BalanceRow:
    values: tuple[Decimal, Decimal]
    unit: tuple[str, str]
    source: ComparisonSource


def _read_balance_rows(
    report: Report, page: int, text: str, base_date: date, current_date: date,
) -> list[tuple[str, _BalanceRow]]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    title = next((index for index, line in enumerate(lines[:12]) if _TITLE.fullmatch(_normal(line))), None)
    if title is None:
        return []
    heading = next((
        (index, match[1]) for index, line in enumerate(lines[title + 1:title + 40], title + 1)
        if (match := re.fullmatch(r"(varliklar|kaynaklar)(?: notlar .+)?", _normal(line)))
    ), None)
    if heading is None:
        return []
    heading_index, section = heading
    start = next((
        index for index, line in enumerate(lines[title + 1:heading_index], title + 1)
        if _normal(line) in {"dipnot", "dipnot referanslari", "notlar"}
    ), heading_index)
    header_lines = lines[start:heading_index + 1]
    headings = tuple(
        date(int(year), *_COLUMN_DAYS[month])
        for month, year in _COLUMNS.findall(_normal(" ".join(header_lines)))
    )
    if len(headings) != 2 or set(headings) != {base_date, current_date}:
        return []

    notes = lines[title + 1:start]
    unit_notes = [(line, _unit(line)) for line in notes if "tutarlar aksi" in _normal(line)]
    units = {unit for _, unit in unit_notes if unit is not None}
    basis_note, basis_date, basis_status = _basis(notes)
    if len(units) != 1 or basis_date != current_date or basis_status != "common_basis_explicit":
        return []
    unit = units.pop()
    unit_quote = next(line for line, detected in unit_notes if detected == unit)

    labels = {_CASH} if section == "varliklar" else set(_DEBT_LABELS)
    found = []
    for line in lines[heading_index + 1:]:
        cells = line.rsplit(maxsplit=2)
        if len(cells) != 3:
            continue
        label = _row_label(cells[0])
        if label not in labels:
            continue
        try:
            amounts = tuple(parse_report_number(cell, "tr") for cell in cells[1:])
        except ValueError:
            continue
        if any(amount < 0 for amount in amounts):
            continue
        source = ComparisonSource(
            source_id=f"S{(_CASH, *_DEBT_LABELS).index(label) + 1}", filename=report.filename, page_number=page,
            header_quote="\n".join([lines[title], *header_lines]), row_quote=line,
            metric_quote=line, unit_quote=unit_quote, basis_quote=basis_note,
        )
        found.append((label, _BalanceRow(
            (amounts[headings.index(base_date)], amounts[headings.index(current_date)]), unit, source,
        )))
    return found


def review_balance_sheet(report: Report, year: int, period_end_month: int) -> DebtReview:
    if period_end_month not in (3, 6, 9, 12):
        raise NoComparableTable("Bu dönem için iki tarihli bilanço karşılaştırması desteklenmiyor.")
    base_date = date(year - 1, 12, 31)
    current_date = date(year, period_end_month, 30 if period_end_month in (6, 9) else 31)
    rows: dict[str, _BalanceRow] = {}
    for page, text in reconstruct_report_pages(report).items():
        for label, row in _read_balance_rows(report, page, text, base_date, current_date):
            if label in rows and (rows[label].values, rows[label].unit) != (row.values, row.unit):
                raise ConflictingTables("Bilanço satırlarında tutar veya birim çelişkisi bulundu.")
            rows.setdefault(label, row)
    if rows.keys() != {_CASH, *_DEBT_LABELS}:
        raise NoComparableTable("İki bilanço tarihinde de nakit ve üç borçlanma satırı birlikte doğrulanamadı.")
    if len({row.unit for row in rows.values()}) != 1:
        raise ConflictingTables("Nakit ve borçlanma satırlarının para birimi veya ölçeği uyuşmuyor.")

    cash = rows[_CASH].values
    with localcontext() as context:
        context.prec = 40
        gross = tuple(sum(rows[label].values[index] for label in _DEBT_LABELS) for index in range(2))
        net = tuple(amount - reserve for amount, reserve in zip(gross, cash, strict=True))
        indicators = [
            DebtIndicator(metric=metric, base_value=values[0], current_value=values[1], difference=values[1] - values[0])
            for metric, values in (("cash_and_equivalents", cash), ("gross_financial_debt", gross), ("net_financial_debt", net))
        ]
    currency, scale = rows[_CASH].unit
    return DebtReview(
        base_date=base_date, current_date=current_date, currency=currency, scale=scale,
        price_basis_date=current_date, indicators=indicators,
        sources=[rows[label].source for label in (_CASH, *_DEBT_LABELS)],
    )
