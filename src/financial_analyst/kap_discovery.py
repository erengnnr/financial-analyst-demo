"""Read public KAP issuer and financial-disclosure pages."""

from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
import json
import re

from financial_analyst.documents import OfficialReportSource, ReportStore
from financial_analyst.official_reports import (
    OfficialReportNotFound, OfficialSourceUnavailable, ReportType, _fetch_content, _kap_source,
    _normalize, catalog_official_reports,
)


_MEMBERS = {
    "ASELS": "4028e4a1413b7ef401413bc2251e0047",
    "KCHOL": "4028e4a140f2ed710140f2f4d6c70039",
}
_ISSUER_NAMES = {"ASELS": "ASELSAN", "KCHOL": "Koç Holding"}
_COMMON_ALIASES = {
    "ASELS": ("aselsan",), "KCHOL": ("koc holding",), "SISE": ("sisecam",),
    "TUPRS": ("tupras",), "THYAO": ("thy", "turk hava yollari"),
}
_NON_DISTINCTIVE = {"a", "b", "c", "d", "turkiye", "turk", "haci", "logo"}
_PERIODS: dict[int, tuple[str, ReportType, ReportType]] = {
    1: ("3 Aylık", "q1_financial", "q1_activity"),
    2: ("6 Aylık", "q2_financial", "q2_activity"),
    3: ("9 Aylık", "q3_financial", "q3_activity"),
    4: ("Yıllık", "annual_financial", "annual_activity"),
}
_SCRIPT = re.compile(r"<script[^>]*>self\.__next_f\.push\((.*?)\)</script>", re.DOTALL)
_MAX_NEW_NOTICES = 6
_DECODER = json.JSONDecoder()


@dataclass(frozen=True)
class KapIssuer:
    code: str
    member_id: str | None
    title: str


class UnknownIssuer(OfficialReportNotFound):
    pass


def _page_payload(content: bytes) -> str:
    try:
        parts = (json.loads(match[1]) for match in _SCRIPT.finditer(content.decode("utf-8")))
        payload = "".join(part[1] for part in parts if isinstance(part, list) and len(part) == 2 and part[0] == 1)
    except (TypeError, ValueError) as exc:
        raise OfficialSourceUnavailable("KAP sayfasının veri biçimi okunamadı.") from exc
    if not payload:
        raise OfficialSourceUnavailable("KAP sayfasında beklenen bildirim verisi bulunamadı.")
    return payload


def _properties(payload: str, name: str, opener: str):
    pattern = re.compile(rf'"{re.escape(name)}":\s*(?={re.escape(opener)})')
    for match in pattern.finditer(payload):
        try:
            value, _ = _DECODER.raw_decode(payload, match.end())
        except ValueError:
            continue
        yield value


@lru_cache(maxsize=1)
def _issuer_directory(hour: int) -> tuple[KapIssuer, ...]:
    payload = _page_payload(_fetch_content("https://www.kap.org.tr/tr/bist-sirketler", "kap_directory"))
    issuers = set()
    for rows in _properties(payload, "content", "["):
        for row in rows:
            if not isinstance(row, dict) or row.get("kapMemberType") != "IGS":
                continue
            codes, member, title = (row.get(key) for key in ("stockCode", "mkkMemberOid", "kapMemberTitle"))
            if not all(isinstance(value, str) and value.strip() for value in (codes, member, title)):
                continue
            if not re.fullmatch(r"[0-9a-f]{32}", member.lower()):
                continue
            issuers.update(KapIssuer(code, member.lower(), title) for code in re.split(r"\s*,\s*", codes)
                           if re.fullmatch(r"[A-Z][A-Z0-9]{2,9}", code))
    if not issuers:
        raise OfficialSourceUnavailable("KAP şirket listesi doğrulanamadı.")
    return tuple(sorted(issuers, key=lambda issuer: (issuer.code, issuer.member_id)))


def list_issuers() -> tuple[KapIssuer, ...]:
    return _issuer_directory(int(datetime.now(timezone.utc).timestamp()) // 3600)


def issuer_by_code(code: str) -> KapIssuer:
    if code in _MEMBERS:
        return KapIssuer(code, _MEMBERS[code], _ISSUER_NAMES[code])
    matches = [issuer for issuer in list_issuers() if issuer.code == code]
    if len(matches) != 1:
        raise UnknownIssuer("KAP şirket kodu doğrulanamadı.")
    return matches[0]


def match_issuer(question: str, *, issuers: Iterable[KapIssuer] | None = None) -> tuple[KapIssuer, str]:
    words = re.findall(r"[a-z0-9]+", _normalize(question))
    question_text = " ".join(words)
    tickers = set(re.findall(r"(?<!\w)[A-Z][A-Z0-9]{2,9}(?!\w)", question))
    candidates: list[tuple[KapIssuer, str, int]] = []
    for issuer in list_issuers() if issuers is None else issuers:
        code = issuer.code.lower()
        title = " ".join(re.findall(r"[a-z0-9]+", _normalize(issuer.title)))
        title = re.sub(r"\s+(?:a s|t a s|t a o|anonim sirketi)$", "", title)
        if not title:
            continue
        first = title.split()[0]
        aliases = [title, *_COMMON_ALIASES.get(issuer.code, ())]
        if len(first) >= 4 and first not in _NON_DISTINCTIVE:
            aliases.append(first)
        if issuer.code in tickers or (words and words[0] == code):
            aliases.append(code)
        for alias in aliases:
            if match := re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", question_text):
                candidates.append((issuer, alias, match.start()))
    # A legal name may contain another issuer's short name. Keep the longer
    # match for those overlapping mentions, and reject separate company mentions.
    matches = [
        (issuer, name) for issuer, name, start in candidates
        if not any(other_start <= start and start + len(name) <= other_start + len(other) and len(other) > len(name)
                   for _, other, other_start in candidates)
    ]
    unique = {issuer.member_id or issuer.code for issuer, _ in matches}
    if not unique:
        raise UnknownIssuer("Soruda bir KAP şirketi tanıyamadım. Şirket adını veya BIST kodunu yaz.")
    if len(unique) > 1:
        raise ValueError("Birden fazla KAP şirketi eşleşti. Soruda tek bir BIST kodu kullan.")
    return max(matches, key=lambda match: len(match[1]))


def _listing(payload: str, company: str) -> list[dict]:
    rows = {}
    seen_listing = False
    for data in _properties(payload, "data", "["):
        if not data or not all(isinstance(row, dict) and "disclosureBasic" in row for row in data):
            continue
        seen_listing = True
        for record in data:
            row = record["disclosureBasic"]
            if not isinstance(row, dict):
                continue
            notice, year, period = (row.get(key) for key in ("disclosureIndex", "year", "period"))
            if (
                company in re.split(r"\s*,\s*", str(row.get("stockCode", ""))) and row.get("disclosureClass") == "FR"
                and row.get("title") in {"Finansal Rapor", "Faaliyet Raporu (Konsolide)"}
                and type(notice) is int and 0 < notice < 10**12 and type(year) is int and 1900 <= year <= 2100
                and type(period) is int and period in _PERIODS and row.get("donem") == _PERIODS[period][0]
                and type(row.get("attachmentCount")) is int and row["attachmentCount"] > 0
            ):
                rows[notice] = row
    if not seen_listing:
        raise OfficialSourceUnavailable("KAP finansal bildirim listesi doğrulanamadı.")
    return sorted(rows.values(), key=lambda row: row["disclosureIndex"], reverse=True)


def _discover_notice(row: dict, issuer: KapIssuer) -> OfficialReportSource | None:
    notice = row["disclosureIndex"]
    content = _fetch_content(f"https://www.kap.org.tr/tr/Bildirim/{notice}", "kap_notice")
    payload = _page_payload(content)
    record = next((
        item for item in _properties(payload, "disclosure", "{")
        if isinstance(item.get("disclosureBasic"), dict) and item["disclosureBasic"].get("disclosureIndex") == notice
    ), None)
    if not record:
        return None
    basic = record["disclosureBasic"]
    financial = row["title"] == "Finansal Rapor"
    detail = record.get("disclosureDetail")
    if (
        issuer.code not in re.split(r"\s*,\s*", str(basic.get("stockCode", "")))
        or basic.get("mkkMemberOid", "") != issuer.member_id
        or basic.get("year") != row["year"] or basic.get("donem") != row["period"]
        or basic.get("title") != row["title"] or basic.get("disclosureClass") != "FR"
        or basic.get("isBlocked") is not False
        or (financial and (not isinstance(detail, dict) or detail.get("ftNiteligi") != "CS"))
    ):
        return None
    try:
        published = datetime.strptime(row["publishDate"], "%d.%m.%Y %H:%M:%S")
        published_detail = datetime.strptime(basic["publishDate"], "%Y.%m.%d %H:%M:%S")
    except (KeyError, TypeError, ValueError):
        return None
    if published != published_detail:
        return None

    attachment_ids = set()
    named_report_ids = set()
    for attachments in _properties(payload, "attachments", "["):
        for item in attachments:
            if not isinstance(item, dict):
                continue
            attachment, name = item.get("objId"), item.get("fileName")
            if not isinstance(attachment, str) or not re.fullmatch(r"[0-9a-f]{32}", attachment):
                continue
            if not isinstance(name, str) or not name.lower().endswith(".pdf"):
                continue
            normalized = re.sub(r"[\W_]+", " ", _normalize(name[:-4]))
            if re.search(
                r"\b(?:english|eng|ingilizce|en|cmb|unconsolidated|standalone)\b"
                r"|\b(?:konsolide olmayan|sorumluluk beyani|responsibility statement"
                r"|financial statements|financial report|activity report)\b",
                normalized,
            ):
                continue
            attachment_ids.add(attachment)
            if re.search(r"\b(?:spk|finansal|konsolide|faaliyet)\b|\bmali tablolar\b", normalized):
                named_report_ids.add(attachment)
    # Some consolidated financial disclosures name the main PDF after only
    # the ticker and report date. Use it if there is one eligible attachment.
    candidates = named_report_ids or (attachment_ids if financial else set())
    if len(candidates) != 1:
        return None
    period, financial_type, activity_type = _PERIODS[row["period"]]
    title = f"{issuer.title} {row['year']} {period} Konsolide {'Finansal Rapor' if financial else 'Faaliyet Raporu'}"
    return _kap_source(
        issuer.code, row["year"], financial_type if financial else activity_type,
        title, published.date().isoformat(), notice, candidates.pop(),
    )


def refresh_issuer_reports(
    issuer: KapIssuer, store: ReportStore, *, year: int | None = None, month: int | None = None,
    report_kind: str | None = None,
) -> tuple[int, int]:
    if issuer.member_id is None:
        issuer = issuer_by_code(issuer.code)
    url = f"https://www.kap.org.tr/tr/bildirim-sorgu-sonuc?disclosureClass=FR&member={issuer.member_id}"
    rows = [
        row for row in _listing(_page_payload(_fetch_content(url, "kap_history")), issuer.code)
        if (year is None or row["year"] == year) and (month is None or row["period"] * 3 == month)
        and (report_kind is None or row["title"] == report_kind)
    ]
    known = {source.source_url.rsplit("/", 1)[-1] for source in catalog_official_reports(issuer.code, store)}
    new = [row for row in rows if str(row["disclosureIndex"]) not in known]

    def check(row):
        try:
            return _discover_notice(row, issuer)
        except OfficialSourceUnavailable:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        verified = [source for source in pool.map(check, new[:_MAX_NEW_NOTICES]) if source is not None]
    return store.save_discovered_sources(verified), len(new) - len(verified)
