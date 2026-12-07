"""Fetch current conditions for a city explicitly entered by the user."""

import httpx
from pydantic import BaseModel, Field, FiniteFloat

from financial_analyst.search_ranking import normalize_text


WEATHER_SOURCE = "https://open-meteo.com/"
_GEOCODING = "https://geocoding-api.open-meteo.com/v1/search"
_FORECAST = "https://api.open-meteo.com/v1/forecast"
_CONDITIONS = {
    0: "açık", 1: "az bulutlu", 2: "parçalı bulutlu", 3: "kapalı",
    45: "sisli", 48: "sisli", 51: "çiseli", 53: "çiseli", 55: "çiseli",
    56: "donan çiseli", 57: "donan çiseli",
    61: "yağmurlu", 63: "yağmurlu", 65: "yağmurlu",
    66: "donan yağmurlu", 67: "donan yağmurlu",
    71: "karlı", 73: "karlı", 75: "karlı", 77: "karlı",
    80: "sağanak yağışlı", 81: "sağanak yağışlı", 82: "sağanak yağışlı",
    85: "kar sağanaklı", 86: "kar sağanaklı",
    95: "gök gürültülü", 96: "gök gürültülü", 97: "gök gürültülü", 99: "gök gürültülü",
}


class CityNotFound(ValueError):
    pass


class Place(BaseModel):
    name: str
    latitude: FiniteFloat = Field(ge=-90, le=90)
    longitude: FiniteFloat = Field(ge=-180, le=180)
    country: str
    feature_code: str
    admin1: str | None = None
    population: int = 0


class PlaceResults(BaseModel):
    results: list[Place] = Field(default_factory=list)


class Conditions(BaseModel):
    temperature_2m: FiniteFloat
    weather_code: int


class WeatherResult(BaseModel):
    current: Conditions


def current_weather(city: str) -> str:
    with httpx.Client(timeout=5, follow_redirects=False) as client:
        response = client.get(_GEOCODING, params={"name": city, "count": 12, "language": "tr"})
        response.raise_for_status()
        city_name = normalize_text(city.split(",", 1)[0].strip())
        places = [
            place for place in PlaceResults.model_validate(response.json()).results
            if place.feature_code.startswith("PPL") and normalize_text(place.name) == city_name
        ]
        if not places:
            raise CityNotFound("Şehri bulamadım. Örneğin ‘Ankara’da hava nasıl?’ diye yazabilirsin.")
        places.sort(key=lambda place: place.population, reverse=True)
        place = places[0]
        if len(places) > 1 and place.population < 3 * max(places[1].population, 1):
            raise CityNotFound("Birden fazla yer buldum. Şehirle birlikte ülkeyi veya ili de yazabilir misin?")
        response = client.get(_FORECAST, params={
            "latitude": place.latitude, "longitude": place.longitude,
            "current": "temperature_2m,weather_code", "forecast_days": 1, "temperature_unit": "celsius",
        })
        response.raise_for_status()
        weather = WeatherResult.model_validate(response.json()).current

    place_label = ", ".join(dict.fromkeys(part for part in (place.name, place.admin1, place.country) if part))
    temperature = round(weather.temperature_2m)
    description = _CONDITIONS.get(weather.weather_code)
    detail = f", hava {description}" if description else ""
    return f"{place_label} için şu an yaklaşık {temperature} °C{detail}."
