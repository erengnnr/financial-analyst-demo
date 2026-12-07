from dataclasses import dataclass


@dataclass
class FinancialStatement:
    ticker: str
    period: str
    currency: str
    revenue: float
    net_income: float
