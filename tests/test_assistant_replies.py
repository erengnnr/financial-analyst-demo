from fastapi.testclient import TestClient
import httpx
import pytest

from financial_analyst import api, weather
from financial_analyst.kap_discovery import UnknownIssuer


URL = "/research/answer"


@pytest.mark.parametrize(("question", "kind", "expected"), [
    ("Bugün nasıl hissediyorsun?", "small_talk", "İyiyim"),
    ("Selam, nasılsın?", "small_talk", "teşekkürler"),
    ("F/K nedir?", "finance_basics", "hisse başına"),
    ("Fizik sorusu çöz", "out_of_scope", "finans botuyum"),
    ("Kimya denklemini çözebilir misin?", "out_of_scope", "finans botuyum"),
    ("Hava nasıl?", "weather_city", "Hangi şehir"),
])
def test_quick_replies_do_not_search_for_a_company(monkeypatch, question, kind, expected):
    def must_not_fetch(*args):
        pytest.fail("Kısa yanıt KAP akışına gitmemeli.")

    monkeypatch.setattr(api, "answer_company_question", must_not_fetch)
    with TestClient(api.app) as client:
        response = client.post(URL, json={"question": question})
    assert response.status_code == 200
    reply = response.json()
    assert reply["kind"] == kind and expected in reply["answer"]


def test_weather_queries_only_city_and_coordinates(monkeypatch):
    requests = []
    real_client = httpx.Client

    def respond(request):
        requests.append(request)
        if request.url.host == "geocoding-api.open-meteo.com":
            return httpx.Response(200, json={"results": [{
                "name": "Ankara", "latitude": 39.92, "longitude": 32.85,
                "population": 4000000, "feature_code": "PPLC", "country": "Türkiye",
            }]})
        assert request.url.host == "api.open-meteo.com"
        return httpx.Response(200, json={"current": {"temperature_2m": 9.8, "weather_code": 3}})

    monkeypatch.setattr(weather.httpx, "Client", lambda **kwargs: real_client(
        transport=httpx.MockTransport(respond), **kwargs,
    ))
    with TestClient(api.app) as client:
        response = client.post(URL, json={"question": "Ankara’da hava bugün nasıl?"})
    assert response.json() == {
        "kind": "weather", "answer": "Ankara, Türkiye için şu an yaklaşık 10 °C, hava kapalı.",
        "source_url": "https://open-meteo.com/",
    }
    assert requests[0].url.params["name"] == "ankara"
    assert requests[1].url.params["latitude"] == "39.92"
    assert requests[1].url.params["current"] == "temperature_2m,weather_code"


def test_weather_provider_failure_has_no_temperature_or_source(monkeypatch):
    def unavailable(city):
        raise httpx.ConnectError("weather unavailable")

    monkeypatch.setattr("financial_analyst.assistant_replies.current_weather", unavailable)
    with TestClient(api.app) as client:
        response = client.post(URL, json={"question": "Hava durumu Ankara"})
    reply = response.json()
    assert reply["kind"] == "weather" and "alamadım" in reply["answer"]
    assert reply["source_url"] is None


def test_unknown_topic_and_unknown_financial_issuer_have_distinct_replies(monkeypatch, tmp_path):
    monkeypatch.setenv("FINANCIAL_ANALYST_DATA_DIR", str(tmp_path))

    def unknown(*args):
        raise UnknownIssuer("KAP şirketi bulunamadı.")

    monkeypatch.setattr(api, "answer_company_question", unknown)
    with TestClient(api.app) as client:
        everyday = client.post(URL, json={"question": "Bana bir film öner."})
        financial = client.post(URL, json={"question": "XQZ hissesi alınır mı?"})
    assert everyday.json()["kind"] == "out_of_scope"
    assert financial.status_code == 404
    assert financial.json()["detail"] == "KAP şirketi bulunamadı."
