from datetime import date
from decimal import Decimal

import pytest

from financial_analyst.balance_sheet import review_balance_sheet
from financial_analyst.comparisons import ConflictingTables, NoComparableTable
from financial_analyst.documents import Report, ReportChunk


TITLE = "30 Eylül 2026 Tarihi İtibarıyla Konsolide Finansal Durum Tablosu"
UNIT = "Tutarlar aksi belirtilmedikçe bin TL, 30 Eylül 2026 satın alma gücüyle ifade edilmiştir."
HEADER = f"""{TITLE}
{UNIT}
Dipnot
Referansları
30 Eylül
2026
31 Aralık
2025"""
ASSETS = f"""{HEADER}
Varlıklar
Nakit ve nakit benzerleri 3 25 65"""
LIABILITIES = f"""{HEADER}
Kaynaklar
Kısa vadeli borçlanmalar 4 30 10
Uzun vadeli borçlanmaların kısa vadeli kısımları 4 12 7
Ticari borçlar 20 245 140
Uzun vadeli borçlanmalar 4 22 13"""


def report(*pages):
    return Report("debt-test", "Bilanço.pdf", len(pages), "test", [
        ReportChunk(page, text, []) for page, text in enumerate(pages, start=1)
    ])


def test_debt_uses_two_balance_dates_and_keeps_negative_net_debt():
    # The asset page uses the opposite column order from the liability page.
    assets = ASSETS.replace("30 Eylül\n2026\n31 Aralık\n2025", "31 Aralık\n2025\n30 Eylül\n2026")
    assets = assets.replace("25 65", "65 25")
    result = review_balance_sheet(report(assets, LIABILITIES), 2026, 9)
    assert result.base_date == date(2025, 12, 31)
    assert result.current_date == date(2026, 9, 30)
    assert result.price_basis_date == result.current_date
    assert (result.currency, result.scale) == ("TRY", "thousand")
    values = [(row.metric, row.base_value, row.current_value, row.difference) for row in result.indicators]
    assert values == [
        ("cash_and_equivalents", Decimal(65), Decimal(25), Decimal(-40)),
        ("gross_financial_debt", Decimal(30), Decimal(64), Decimal(34)),
        ("net_financial_debt", Decimal(-35), Decimal(39), Decimal(74)),
    ]
    assert [item.page_number for item in result.sources] == [1, 2, 2, 2]


@pytest.mark.parametrize("broken", [
    LIABILITIES.replace("31 Aralık\n2025", "30 Eylül\n2025"),
    LIABILITIES.replace("gücüyle", "gücü", 1).replace("30 Eylül 2026 satın alma", "31 Aralık 2025 satın alma"),
    LIABILITIES.replace("Uzun vadeli borçlanmaların kısa vadeli kısımları 4 12 7", ""),
])
def test_debt_requires_a_common_price_basis_expected_dates_and_all_rows(broken):
    with pytest.raises(NoComparableTable):
        review_balance_sheet(report(ASSETS, broken), 2026, 9)


def test_debt_rejects_conflicts_and_mixed_scale():
    with pytest.raises(ConflictingTables):
        review_balance_sheet(report(ASSETS, LIABILITIES, LIABILITIES.replace("30 10", "40 10")), 2026, 9)
    with pytest.raises(ConflictingTables):
        review_balance_sheet(report(ASSETS, LIABILITIES.replace("bin TL", "milyon TL")), 2026, 9)
