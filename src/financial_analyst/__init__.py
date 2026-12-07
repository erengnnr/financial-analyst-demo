from financial_analyst.metrics import calculate_net_profit_margin
from financial_analyst.models import FinancialStatement


def main() -> None:
    statement = FinancialStatement(
        ticker="DEMO",
        period="2026-Q1",
        currency="TRY",
        revenue=1000.0,
        net_income=200.0,
    )

    margin = calculate_net_profit_margin(
        revenue=statement.revenue,
        net_income=statement.net_income,
    )

    print(f"Company: {statement.ticker}")
    print(f"Period: {statement.period}")
    print(f"Revenue: {statement.revenue:.2f} {statement.currency}")
    print(f"Net profit margin: {margin:.2f}%")
