from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP, localcontext


@dataclass(frozen=True)
class PeriodChange:
    difference: Decimal
    percentage: Decimal | None
    percentage_unavailable_reason: str | None


def calculate_period_change(base: Decimal, current: Decimal) -> PeriodChange:
    """Compare exact amounts; percentage growth needs a positive base."""
    if not base.is_finite() or not current.is_finite():
        raise ValueError("Amounts must be finite.")
    with localcontext() as context:
        context.prec = max(38, len(base.as_tuple().digits), len(current.as_tuple().digits)) + 8
        difference = current - base
        if base <= 0:
            reason = "zero_base" if base == 0 else "negative_base"
            return PeriodChange(difference, None, reason)
        percentage = (difference / base * 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return PeriodChange(difference, percentage, None)


def calculate_net_profit_margin(
    revenue: float,
    net_income: float,
) -> float:
    """Return net profit margin as a percentage."""
    if revenue <= 0:
        raise ValueError("Revenue must be greater than zero.")

    return (net_income / revenue) * 100
