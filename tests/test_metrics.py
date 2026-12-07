import pytest

from financial_analyst.metrics import calculate_net_profit_margin


def test_positive_profit_margin():
    result = calculate_net_profit_margin(
        revenue=1000.0,
        net_income=200.0,
    )

    assert result == pytest.approx(20.0)


def test_negative_profit_margin():
    result = calculate_net_profit_margin(
        revenue=1000.0,
        net_income=-150.0,
    )

    assert result == pytest.approx(-15.0)


def test_zero_revenue_is_rejected():
    with pytest.raises(ValueError):
        calculate_net_profit_margin(
            revenue=0.0,
            net_income=200.0,
        )


def test_negative_revenue_is_rejected():
    with pytest.raises(ValueError):
        calculate_net_profit_margin(
            revenue=-1000.0,
            net_income=200.0,
        )
