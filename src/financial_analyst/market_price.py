"""Get a dated BIST closing price or accept a clearly labeled manual price."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import os
from typing import Annotated, Literal

import httpx
from pydantic import BaseModel, Field, StringConstraints, ValidationError

from financial_analyst.official_reports import CompanyCode


_API_URL = "https://api.twelvedata.com/time_series"
_SOURCE_URL = "https://twelvedata.com/exchanges/XIST"
# Istanbul currently uses UTC+03 year-round. This also works on Windows
# installations without an IANA time zone database.
_ISTANBUL_CLOCK = timezone(timedelta(hours=3))
_Price = Annotated[Decimal, Field(gt=0, max_digits=16, decimal_places=6)]


class ManualPrice(BaseModel):
    amount: _Price
    price_date: date
    source: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class MarketPriceRequest(BaseModel):
    company: CompanyCode
    manual_price: ManualPrice | None = None


class MarketPrice(BaseModel):
    company: CompanyCode
    amount: _Price
    currency: Literal["TRY"] = "TRY"
    price_date: date
    source: str
    kind: Literal["closing_price", "manual_price"]
    source_url: str | None = None
    retrieved_at: datetime | None = None


class MarketPriceResult(BaseModel):
    price: MarketPrice | None = None
    unavailable_reason: str | None = None


class _PriceSeriesMetadata(BaseModel):
    symbol: str
    mic_code: str
    currency: str
    interval: str


class _DailyPrice(BaseModel):
    datetime: date
    close: _Price | None = None


class _PriceSeries(BaseModel):
    meta: _PriceSeriesMetadata
    values: list[_DailyPrice]


def _market_now() -> datetime:
    return datetime.now(_ISTANBUL_CLOCK)


def lookup_market_price(request: MarketPriceRequest, *, on_or_before: date | None = None) -> MarketPriceResult:
    today = _market_now().date()
    if manual := request.manual_price:
        if manual.price_date > today:
            raise ValueError("Fiyat tarihi gelecekte olamaz.")
        return MarketPriceResult(price=MarketPrice(
            company=request.company, amount=manual.amount, price_date=manual.price_date,
            source=manual.source, kind="manual_price",
        ))

    key = os.environ.get("TWELVE_DATA_API_KEY", "").strip()
    if not key:
        return MarketPriceResult(unavailable_reason="Twelve Data anahtarı tanımlı değil. Tarihli bir fiyatı elle girebilirsin.")

    # The provider excludes end_date from the returned series.
    end_date = on_or_before + timedelta(days=1) if on_or_before and on_or_before < today else today
    try:
        with httpx.Client(timeout=8, follow_redirects=False) as client:
            response = client.get(
                _API_URL,
                headers={"Authorization": f"apikey {key}"},
                params={
                    "symbol": request.company, "mic_code": "XIST", "interval": "1day",
                    "adjust": "none", "outputsize": 5,
                    "end_date": end_date.isoformat(),
                },
            )
            response.raise_for_status()
            series = _PriceSeries.model_validate(response.json())
    except (httpx.HTTPError, ValidationError, ValueError):
        return MarketPriceResult(unavailable_reason="Twelve Data kapanış fiyatı veremedi. Anahtarı ve BIST erişimini kontrol et.")
    if (series.meta.symbol, series.meta.mic_code, series.meta.currency, series.meta.interval) != (
        request.company, "XIST", "TRY", "1day",
    ):
        return MarketPriceResult(unavailable_reason="Sağlayıcı yanıtındaki hisse, borsa, para birimi veya periyot eşleşmedi.")
    completed = [
        bar for bar in series.values
        if bar.datetime < today and bar.close is not None and (on_or_before is None or bar.datetime <= on_or_before)
    ]
    if not completed:
        return MarketPriceResult(unavailable_reason="Önceki işlem günlerine ait kapanış verisi bulunamadı.")
    last_date = max(bar.datetime for bar in completed)
    amounts = {bar.close for bar in completed if bar.datetime == last_date}
    if len(amounts) != 1:
        return MarketPriceResult(unavailable_reason="Aynı işlem günü için birden fazla kapanış fiyatı döndü.")
    return MarketPriceResult(price=MarketPrice(
        company=request.company, amount=amounts.pop(), price_date=last_date, source="Twelve Data",
        kind="closing_price", source_url=_SOURCE_URL, retrieved_at=_market_now(),
    ))
