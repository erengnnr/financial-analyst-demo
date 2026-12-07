"""Discover and import public reports from verified issuer and KAP sources."""

from datetime import date
from hashlib import sha256
from html.parser import HTMLParser
import json
import re
from time import monotonic
from typing import Literal, NotRequired, TypedDict
import unicodedata
from urllib.parse import urljoin, urlsplit

import httpx
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from financial_analyst.documents import (
    OfficialReportSource, ReportStore, ReportSummary, extract_pdf_chunks,
)
from financial_analyst.rag import index_report_chunks


ReportType = Literal[
    "annual_activity", "annual_financial", "q1_activity", "q2_activity", "q3_activity", "q3_financial",
    "q1_financial", "q2_financial",
]
REPORT_END_MONTH: dict[ReportType, int] = {
    "annual_financial": 12, "annual_activity": 12,
    "q1_financial": 3, "q1_activity": 3,
    "q2_financial": 6, "q2_activity": 6,
    "q3_financial": 9, "q3_activity": 9,
}
FetchPurpose = Literal["archive", "pdf", "kap_history", "kap_notice", "kap_directory"]
CompanyCode = Literal["KCHOL", "ASELS"]
_COMPANY_ALIASES: dict[str, CompanyCode] = {
    "kchol": "KCHOL",
    "koc": "KCHOL",
    "kocholding": "KCHOL",
    "kocholdingas": "KCHOL",
    "asels": "ASELS",
    "aselsan": "ASELS",
    "aselsanelektroniksanayiveticaretas": "ASELS",
    "aselsanelektroniksanayiveticaretanonimsirketi": "ASELS",
}
KOC_ARCHIVE = "https://www.koc.com.tr/yatirimci-iliskileri/raporlar"
KOC_PDF_PATH = "/cmscontainer/kocholding/media/koc/"
KAP_HOSTS = {"kap.org.tr", "www.kap.org.tr"}
MAX_ARCHIVE_BYTES = 3 * 1024 * 1024
MAX_PDF_BYTES = 40 * 1024 * 1024
# KAP also serves attachments as a serialized Java byte array. This constant
# matches only the byte[] header; no Java object deserialization is needed.
_KAP_BYTE_ARRAY_HEADER = bytes.fromhex("aced0005757200025b42acf317f8060854e00200007870")
ACTIVITY_TITLES = {
    "annual_activity": "Yıllık Faaliyet Raporu",
    "q1_activity": "1. Çeyrek Ara Dönem Faaliyet Raporu",
    "q2_activity": "2. Çeyrek Ara Dönem Faaliyet Raporu",
    "q3_activity": "3. Çeyrek Ara Dönem Faaliyet Raporu",
}


class OfficialReportQuery(BaseModel):
    company: str = Field(min_length=1, max_length=60)
    year: int = Field(ge=1900, le=2100)
    report_type: ReportType = "annual_activity"
    discover: bool = False


class OfficialImportRequest(OfficialReportQuery):
    candidate_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class OfficialSourceUnavailable(ValueError):
    pass


class OfficialReportNotFound(ValueError):
    pass


def _normalize(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value.casefold().replace("ı", "i"))
    return " ".join(
        "".join(char for char in decomposed if not unicodedata.combining(char)).split()
    )


def resolve_company(company: str) -> CompanyCode | None:
    return _COMPANY_ALIASES.get(re.sub(r"[^a-z0-9]", "", _normalize(company)))


def _catalog_code(company: str) -> str | None:
    known = resolve_company(company)
    if known is not None:
        return known
    return company if re.fullmatch(r"[A-Z][A-Z0-9]{2,9}", company) else None


def _allowed_url(url: str, purpose: FetchPurpose) -> bool:
    try:
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.port not in (None, 443) or parts.username is not None:
            return False
    except ValueError:
        return False
    if purpose == "archive":
        return parts.hostname in {"www.koc.com.tr", "koc.com.tr"} and parts.path.rstrip("/") == (
            "/yatirimci-iliskileri/raporlar"
        )
    if purpose == "kap_directory":
        return parts.hostname in KAP_HOSTS and parts.path == "/tr/bist-sirketler" and not parts.query
    if purpose == "kap_history":
        return (
            parts.hostname in KAP_HOSTS and parts.path == "/tr/bildirim-sorgu-sonuc"
            and re.fullmatch(r"disclosureClass=FR&member=[0-9a-f]{32}", parts.query) is not None
        )
    if purpose == "kap_notice":
        return parts.hostname in KAP_HOSTS and re.fullmatch(r"/tr/Bildirim/[0-9]{1,12}", parts.path) is not None
    if parts.hostname == "cdn.koc.com.tr":
        return parts.path.startswith(KOC_PDF_PATH) and parts.path.lower().endswith(".pdf")
    if parts.hostname in KAP_HOSTS:
        return re.fullmatch(r"/tr/api/file/download/[0-9a-f]{32}", parts.path) is not None
    return False


def _fetch_content(url: str, purpose: FetchPurpose) -> bytes:
    max_size = {"pdf": MAX_PDF_BYTES, "kap_notice": 12 * 1024 * 1024}.get(purpose, MAX_ARCHIVE_BYTES)
    is_discovery = purpose in {"kap_directory", "kap_history", "kap_notice"}
    deadline = monotonic() + (18 if is_discovery else 90)
    try:
        with httpx.Client(timeout=6 if is_discovery else 15, follow_redirects=False) as client:
            for _ in range(4):
                if not _allowed_url(url, purpose):
                    raise OfficialSourceUnavailable("Resmî kaynak bağlantısı doğrulanamadı.")
                with client.stream("GET", url) as response:
                    if response.is_redirect:
                        location = response.headers.get("location", "")
                        url = urljoin(url, location) if location else ""
                        continue
                    response.raise_for_status()
                    content = bytearray()
                    for chunk in response.iter_bytes(chunk_size=65536):
                        if monotonic() > deadline:
                            raise OfficialSourceUnavailable("Resmî kaynağın yanıt süresi aşıldı.")
                        if len(content) + len(chunk) > max_size:
                            raise OfficialSourceUnavailable("Resmî kaynaktaki dosya boyut sınırını aştı.")
                        content.extend(chunk)
                    return bytes(content)
    except httpx.HTTPError as exc:
        raise OfficialSourceUnavailable("Resmî kaynağa ulaşılamadı. Biraz sonra tekrar dene.") from exc
    raise OfficialSourceUnavailable("Resmî kaynak çok fazla yönlendirme döndürdü.")


class _ArchiveData(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.reading = False
        self.fragments: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script":
            self.reading = dict(attrs).get("id") == "__NEXT_DATA__"

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self.reading = False

    def handle_data(self, data: str) -> None:
        if self.reading:
            self.fragments.append(data)


def _source(
    company: CompanyCode, year: int, report_type: ReportType, title: str, provider: str,
    publication_date: str | None, source_url: str, pdf_url: str, *, revision: str = "",
) -> OfficialReportSource:
    key = f"{company}|{year}|{report_type}|{pdf_url}|{revision or publication_date}"
    return OfficialReportSource(
        sha256(key.encode()).hexdigest()[:32], company, year, report_type, title,
        provider, publication_date, source_url, pdf_url,
    )


def _kap_source(
    company: CompanyCode, year: int, report_type: ReportType, title: str, publication: str,
    notice: int, attachment: str,
) -> OfficialReportSource:
    return _source(
        company, year, report_type, title, "KAP", publication,
        f"https://www.kap.org.tr/tr/Bildirim/{notice}",
        f"https://www.kap.org.tr/tr/api/file/download/{attachment}",
    )


# KAP notice/attachment pairs verified against the original disclosures.
_KAP_REPORTS = [
    _kap_source(
        "KCHOL", 2024, "annual_financial", "Koç Holding 2024 Konsolide Finansal Raporu",
        "2025-02-18", 1393799, "4028328c950ba8c70195198658a15697",
    ),
    _kap_source(
        "KCHOL", 2025, "annual_financial", "Koç Holding 2025 Konsolide Finansal Raporu",
        "2026-02-11", 1555903, "4028328d9c4c12ca019c4d2886e80e0e",
    ),
    _kap_source(
        "KCHOL", 2025, "annual_activity", "Koç Holding 2025 Yıllık Faaliyet Raporu (Konsolide)",
        "2026-02-24", 1561073, "4028328c9c81f417019c904726276a70",
    ),
    _kap_source(
        "ASELS", 2024, "annual_financial", "ASELSAN 2024 Konsolide Finansal Raporu",
        "2025-02-25", 1395801, "4028328c950ba8c701953dae164c66bb",
    ),
    _kap_source(
        "ASELS", 2025, "annual_financial", "ASELSAN 2025 Konsolide Finansal Raporu",
        "2026-02-24", 1561039, "4028328d9c81f588019c9013a93861e2",
    ),
    _kap_source(
        "ASELS", 2025, "annual_activity", "ASELSAN 2025 Yıllık Faaliyet Raporu (Konsolide)",
        "2026-02-24", 1561038, "4028328d9c81f588019c902f2a8b64ff",
    ),
    _kap_source(
        "ASELS", 2026, "q3_financial", "ASELSAN 2026 Dokuz Aylık Konsolide Finansal Raporu",
        "2026-10-27", 1688432, "4028328da16c7fe501a17df6956f2be0",
    ),
    _kap_source(
        "ASELS", 2026, "q3_activity", "ASELSAN 2026 Dokuz Aylık Faaliyet Raporu (Konsolide)",
        "2026-10-27", 1688437, "4028328da16c7fe501a17df74a5f2c57",
    ),
]


def _find_activity_reports(content: bytes, query: OfficialReportQuery) -> list[OfficialReportSource]:
    parser = _ArchiveData()
    try:
        parser.feed(content.decode("utf-8-sig"))
        parser.close()
        data = json.loads("".join(parser.fragments))
        sections = data["props"]["pageProps"]["initialReduxState"]["investorDetail"]["Sections"]
        folders = next(
            tab["FolderItems"]
            for section in sections
            for tab in section.get("Tabs", [])
            if _normalize(tab.get("Title", "")) == "faaliyet raporlari"
        )
        title = _normalize(f"{query.year} {ACTIVITY_TITLES[query.report_type]}")
        candidates = {}
        for folder in folders:
            if folder.get("Year") != query.year:
                continue
            for entry in folder["Folders"]:
                entry_title = entry.get("Title", "")
                if _normalize(entry_title) != title:
                    continue
                pdf_url = entry.get("ViewLink")
                if not isinstance(pdf_url, str) or not _allowed_url(pdf_url, "pdf"):
                    continue
                raw_date = entry.get("Date") or ""
                publication = date.fromisoformat(raw_date[:10]).isoformat() if raw_date else None
                candidate = _source(
                    "KCHOL", query.year, query.report_type, f"Koç Holding {entry_title}",
                    "Koç Holding Yatırımcı İlişkileri", publication, KOC_ARCHIVE, pdf_url,
                    revision=raw_date,
                )
                candidates[candidate.candidate_id] = candidate
        return list(candidates.values())
    except (AttributeError, KeyError, StopIteration, TypeError, ValueError) as exc:
        raise OfficialSourceUnavailable("Koç Holding arşivi şu anda okunamadı.") from exc


def catalog_official_reports(company: str | None, store: ReportStore | None = None) -> list[OfficialReportSource]:
    if company is None:
        return []
    records = {source.candidate_id: source for source in _KAP_REPORTS if source.company == company}
    if store is not None:
        for source in store.list_discovered_sources(company):
            records[source.candidate_id] = source
    return list(records.values())


def official_revision_order(source: OfficialReportSource) -> tuple[str, int]:
    notice = source.source_url.rsplit("/", 1)[-1]
    return source.publication_date or "", int(notice) if notice.isascii() and notice.isdigit() else 0


def find_official_reports(query: OfficialReportQuery, store: ReportStore | None = None) -> list[OfficialReportSource]:
    company = _catalog_code(query.company)
    kap_reports = [
        source for source in catalog_official_reports(company, store)
        if (source.year, source.report_type) == (query.year, query.report_type)
    ]
    kap_reports.sort(key=official_revision_order, reverse=True)
    if company != "KCHOL" or query.report_type not in ACTIVITY_TITLES:
        return kap_reports
    try:
        candidates = _find_activity_reports(_fetch_content(KOC_ARCHIVE, "archive"), query)
    except OfficialSourceUnavailable:
        if kap_reports:
            return kap_reports
        raise
    return candidates + kap_reports


class _ImportState(TypedDict):
    query: OfficialImportRequest
    store: ReportStore
    source: NotRequired[OfficialReportSource]
    content: NotRequired[bytes]
    result: NotRequired[tuple[ReportSummary, bool]]


def _find_cached(state: _ImportState) -> dict:
    query = state["query"]
    cached = state["store"].get_official(query.candidate_id)
    if cached is not None:
        source = cached.official_source
        if source is None or (_catalog_code(query.company), query.year, query.report_type) != (
            source.company, source.year, source.report_type,
        ):
            raise OfficialReportNotFound("Bu seçim için resmî rapor bulunamadı.")
        return {"result": (cached, True)}
    return {}


def _download_report(state: _ImportState) -> dict:
    query = state["query"]
    source = next(
        (candidate for candidate in find_official_reports(query, state["store"]) if candidate.candidate_id == query.candidate_id),
        None,
    )
    if source is None:
        raise OfficialReportNotFound("Resmî rapor listesi değişti. Yeniden arama yap.")
    return {"source": source, "content": download_official_pdf(source)}


def download_official_pdf(source: OfficialReportSource) -> bytes:
    content = _fetch_content(source.pdf_url, "pdf")
    if source.provider == "KAP" and content.startswith(_KAP_BYTE_ARRAY_HEADER):
        start = len(_KAP_BYTE_ARRAY_HEADER)
        length = int.from_bytes(content[start:start + 4], "big")
        content = content[start + 4:]
        if len(content) != length:
            raise OfficialSourceUnavailable("KAP PDF ekinin dosya boyutu doğrulanamadı.")
    if not content.startswith(b"%PDF-"):
        raise OfficialSourceUnavailable("Resmî bağlantı geçerli bir PDF döndürmedi.")
    return content


def _index_or_reuse(state: _ImportState) -> dict:
    store, source = state["store"], state["source"]
    page_count, chunks = extract_pdf_chunks(state["content"])
    document_id = store.find_matching_report(page_count, chunks)
    if document_id is not None:
        reused = store.record_official(source, document_id, None)
        if reused is not None:
            return {"result": reused}
    filename = f"{source.title}.pdf"
    report = index_report_chunks(filename, page_count, chunks)
    result = store.record_official(source, report.document_id, report)
    assert result is not None
    return {"result": result}


_official_import_graph = (
    StateGraph(_ImportState)
    .add_node("find_cached", _find_cached)
    .add_node("download_report", _download_report)
    .add_node("index_or_reuse", _index_or_reuse)
    .add_edge(START, "find_cached")
    .add_conditional_edges("find_cached", lambda state: "cached" if "result" in state else "download", {
        "cached": END, "download": "download_report",
    })
    .add_edge("download_report", "index_or_reuse")
    .add_edge("index_or_reuse", END)
    .compile()
)


def import_official_report(query: OfficialImportRequest, store: ReportStore) -> tuple[ReportSummary, bool]:
    return _official_import_graph.invoke({"query": query, "store": store})["result"]
