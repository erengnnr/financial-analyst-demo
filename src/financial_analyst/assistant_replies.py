"""Short replies that do not require a company report or an LLM."""

from datetime import datetime, timedelta, timezone
import re
from typing import Literal

import httpx
from pydantic import BaseModel

from financial_analyst.search_ranking import normalize_text
from financial_analyst.weather import CityNotFound, WEATHER_SOURCE, current_weather


class ShortReply(BaseModel):
    kind: Literal["small_talk", "finance_basics", "weather", "weather_city", "out_of_scope"]
    answer: str
    source_url: str | None = None


_OUTSIDE = "Ben bir finans botuyum. Bu konuda yardımcı olamam ama şirket raporları ve temel finans terimleri hakkında soru sorabilirsin."
_GREETING = r"(?:selam(?:lar)?|merhaba(?:lar)?|gunaydin|iyi (?:gunler|aksamlar|geceler))"
_CHECK_IN = r"(?:(?:sen |bugun |simdi )*(?:nasilsin|nasil hissediyorsun|naber|ne haber|keyfin nasil|isler nasil)(?: (?:bugun|sen))?)"
_FINANCE_NOTE = re.compile(
    r"\b(?:hisse\w*|borsa\w*|sirket\w*|finans\w*|rapor\w*|konsolide|hasilat\w*|gelir\w*|bilanco\w*|"
    r"kar marj\w*|almak mantikli mi)\b"
)
_OTHER_TOPIC = re.compile(
    r"\b(?:fizik|kimya|biyoloji|integral|turev|denklem|ucgen|kod yaz|(?:kek|yemek|kurabiye) tarif\w*|"
    r"mac|macta|maclar|maci|astroloji)\b"
)
_WEATHER = re.compile(r"\b(?:hava(?: durumu)?\s+(?:nasil(?: olacak)?|kac derece|nedir|ne)|hava durumu|sicaklik kac(?: derece)?)\b")
_CITY = re.compile(r"[a-z]+(?:[ -][a-z]+)*(?:,\s*[a-z]+(?:[ -][a-z]+)*)?")
_TERMS = {
    "f/k": "F/K, hisse fiyatının hisse başına kâra oranıdır. Şirketin piyasa değeri yıllık net kâra bölünerek de hesaplanabilir.",
    "fiyat kazanc orani": "F/K, hisse fiyatının hisse başına kâra oranıdır.",
    "hasilat": "Hasılat, şirketin ana faaliyetlerinden elde ettiği gelirdir.",
    "net kar": "Net kâr, gelirlerden giderler ve vergiler çıkarıldıktan sonra kalan tutardır.",
    "net kar marji": "Net kâr marjı, net kârın gelire bölünüp 100 ile çarpılmasıyla bulunur.",
    "brut kar": "Brüt kâr, hasılattan satışların maliyeti çıkarıldıktan sonra kalan tutardır.",
    "bilanco": "Bilanço, şirketin belirli bir tarihteki varlıklarını, borçlarını ve özkaynaklarını gösterir.",
    "piyasa degeri": "Piyasa değeri, bir hissenin fiyatının toplam hisse adediyle çarpılmasıyla bulunur.",
    "temettu": "Temettü, şirketin dağıtmaya karar verdiği kârdan hissedarlara ödenen paydır.",
    "enflasyon": "Enflasyon, genel fiyat düzeyinin artması ve paranın satın alma gücünün azalmasıdır.",
    "faiz": "Faiz, borçlanmanın maliyeti veya birikimden elde edilen getiridir.",
    "nakit akisi": "Nakit akışı, belirli bir dönemde şirkete giren ve şirketten çıkan parayı gösterir.",
}
_WEEKDAYS = ("Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar")
_TURKEY_TIME = timezone(timedelta(hours=3))


def outside_reply() -> ShortReply:
    return ShortReply(kind="out_of_scope", answer=_OUTSIDE)


def is_financial(text: str) -> bool:
    return _FINANCE_NOTE.search(normalize_text(text)) is not None


def _valid_city(text: str) -> bool:
    name = normalize_text(text).strip(". ")
    return len(name) <= 64 and len(name.split()) <= 4 and _CITY.fullmatch(name) is not None


def _answer_weather(location: str) -> ShortReply:
    city = re.sub(r"['’](?:de|da|te|ta)\b", "", location)
    city = re.sub(r"\b(?:bugun|su an|simdi|lutfen|peki)\b", "", city)
    city = " ".join(city.split()).strip(" ,.!?:")
    if not city or city in {"burada", "orada", "buralarda"}:
        return ShortReply(kind="weather_city", answer="Hangi şehir için hava durumuna bakalım?")
    if not _valid_city(city):
        return ShortReply(kind="weather_city", answer="Şehir adını yazabilir misin? Örneğin Ankara.")
    try:
        answer = current_weather(city)
    except CityNotFound as exc:
        return ShortReply(kind="weather_city", answer=str(exc))
    except (httpx.HTTPError, ValueError):
        return ShortReply(kind="weather", answer="Şu an güncel hava durumunu alamadım. Biraz sonra tekrar deneyebilirsin.")
    return ShortReply(kind="weather", answer=answer, source_url=WEATHER_SOURCE)


def short_reply(question: str) -> ShortReply | None:
    text = normalize_text(question).strip(" .!?,")
    if re.fullmatch(_GREETING, text):
        return ShortReply(kind="small_talk", answer="Merhaba! Hangi konuda yardımcı olayım?")
    text = re.sub(rf"^{_GREETING}[!, ]+", "", text)
    if re.fullmatch(_CHECK_IN, text):
        return ShortReply(kind="small_talk", answer="İyiyim, teşekkürler! Sana nasıl yardımcı olayım?")
    if re.fullmatch(r"(?:tesekkur(?:ler| ederim)|sag ?ol)(?: analyst)?", text):
        return ShortReply(kind="small_talk", answer="Rica ederim!")
    if text in {"sen kimsin", "kimsin", "ne ise yariyorsun", "ne yapabilirsin", "ne yaparsin"}:
        return ShortReply(kind="small_talk", answer="Ben Analyst, finans botuyum. Şirket raporlarını bulur ve finans sorularını yanıtlarım.")
    if text in {"saat kac", "su an saat kac", "bugun gunlerden ne", "bugun hangi gun", "bugunun tarihi ne"}:
        now = datetime.now(_TURKEY_TIME)
        value = f"Türkiye saatiyle {now:%H:%M}." if "saat" in text else f"Bugün {_WEEKDAYS[now.weekday()]}, {now:%d.%m.%Y}."
        return ShortReply(kind="small_talk", answer=value)
    term = re.sub(r"\s+(?:nedir|ne demek|ne anlama gelir)$", "", text)
    if term != text and term in _TERMS:
        return ShortReply(kind="finance_basics", answer=_TERMS[term])
    if _FINANCE_NOTE.search(text):
        return None
    weather_text = re.sub(r"\b(?:bugun|su an|simdi|anlik)\b", "", text)
    if weather := _WEATHER.search(weather_text):
        if re.search(r"\b(?:yarin|dun|haftaya)\b", text):
            return ShortReply(kind="weather_city", answer="Şu anki hava durumunu gösterebilirim. Hangi şehre bakalım?")
        return _answer_weather(f"{weather_text[:weather.start()]} {weather_text[weather.end():]}")
    if _OTHER_TOPIC.search(text):
        return outside_reply()
    return None
