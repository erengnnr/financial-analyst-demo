from datetime import date, datetime, timedelta, timezone

from fastapi.testclient import TestClient
import httpx
import pytest

from financial_analyst import market_price
from financial_analyst.api import app


_NOW = datetime(2026, 12, 3, 12, tzinfo=timezone(timedelta(hours=3)))
_ROUTE = "/research/market-price"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("TWELVE_DATA_API_KEY", raising=False)
    monkeypatch.setattr(market_price, "_market_now", lambda: _NOW)
    with TestClient(app) as test_client:
        yield test_client


def test_price_without_provider_can_be_entered_manually(client):
    missing = client.post(_ROUTE, json={"company": "ASELS"}).json()
    assert missing["price"] is None
    assert "elle girebilirsin" in missing["unavailable_reason"]
    response = client.post(_ROUTE, json={
        "company": "ASELS",
        "manual_price": {"amount": "123.450", "price_date": "2026-12-02", "source": "Aracı kurum"},
    })
    assert response.status_code == 200
    assert response.json()["price"] == {
        "company": "ASELS", "amount": "123.450", "currency": "TRY", "price_date": "2026-12-02",
        "source": "Aracı kurum", "kind": "manual_price", "source_url": None, "retrieved_at": None,
    }


@pytest.mark.parametrize("changes", [{"amount": "0"}, {"amount": "-1"}, {"price_date": "2026-12-04"}, {"source": " "}])
def test_manual_price_rejects_invalid_data(client, changes):
    payload = {"amount": "100", "price_date": "2026-12-02", "source": "Aracı kurum"}
    response = client.post(_ROUTE, json={"company": "ASELS", "manual_price": {**payload, **changes}})
    assert response.status_code == 422


def patch_provider(monkeypatch, metadata_changes=None):
    monkeypatch.setenv("TWELVE_DATA_API_KEY", "test-key")
    http_client = httpx.Client
    requests = []

    def response(request):
        requests.append(request)
        return httpx.Response(200, json={
            "meta": {"symbol": "ASELS", "mic_code": "XIST", "currency": "TRY", "interval": "1day", **(metadata_changes or {})},
            "values": [
                {"datetime": "2026-12-01", "close": "12.12"},
                {"datetime": "2026-12-03", "close": "18.00"},
                {"datetime": "2026-12-02", "close": "12.345"},
            ],
        })

    monkeypatch.setattr(market_price.httpx, "Client", lambda **kwargs: http_client(
        transport=httpx.MockTransport(response), **kwargs,
    ))
    return requests


def test_provider_price_uses_latest_completed_bist_bar(client, monkeypatch):
    requests = patch_provider(monkeypatch)
    response = client.post(_ROUTE, json={"company": "ASELS"})
    assert response.status_code == 200
    price = response.json()["price"]
    assert price["price_date"] == "2026-12-02"
    assert price["amount"] == "12.345"
    assert price["retrieved_at"] == "2026-12-03T12:00:00+03:00"
    assert price["kind"] == "closing_price"
    request, = requests
    assert request.url.params.get("symbol") == "ASELS"
    assert request.url.params.get("mic_code") == "XIST"
    assert request.url.params.get("adjust") == "none"
    assert request.url.params.get("apikey") is None
    assert request.headers["Authorization"] == "apikey test-key"


@pytest.mark.parametrize("metadata_changes", [{"currency": "USD"}, {"symbol": "KCHOL"}, {"mic_code": "XNYS"}])
def test_provider_price_is_rejected_when_instrument_or_currency_is_wrong(client, monkeypatch, metadata_changes):
    patch_provider(monkeypatch, metadata_changes)
    result = client.post(_ROUTE, json={"company": "ASELS"}).json()
    assert result["price"] is None
    assert "eşleşmedi" in result["unavailable_reason"]


def test_history_lookup_bounds_provider_request_and_ignores_later_prices(client, monkeypatch):
    requests = patch_provider(monkeypatch)
    cutoff = date(2026, 12, 1)
    result = market_price.lookup_market_price(market_price.MarketPriceRequest(company="ASELS"), on_or_before=cutoff)
    assert result.price.price_date == cutoff
    assert str(result.price.amount) == "12.12"
    request, = requests
    assert request.url.params.get("end_date") == "2026-12-02"
