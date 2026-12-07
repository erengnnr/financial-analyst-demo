from contextlib import closing
from dataclasses import asdict, dataclass
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3

from pypdf import PdfReader
from pypdf.errors import PdfReadError


@dataclass
class ReportChunk:
    page_number: int
    text: str
    embedding: list[float]


@dataclass
class Report:
    document_id: str
    filename: str
    page_count: int
    embedding_model: str
    chunks: list[ReportChunk]


@dataclass(frozen=True)
class OfficialReportSource:
    candidate_id: str
    company: str
    year: int
    report_type: str
    title: str
    provider: str
    publication_date: str | None
    source_url: str
    pdf_url: str


@dataclass(frozen=True)
class ReportSummary:
    document_id: str
    filename: str
    page_count: int
    chunk_count: int
    official_source: OfficialReportSource | None = None


_SUMMARY_COLUMNS = """
    r.document_id, json_extract(r.payload, '$.filename'),
    json_extract(r.payload, '$.page_count'), json_array_length(r.payload, '$.chunks')
"""


def merge_chunk_texts(chunks: list[ReportChunk]) -> str:
    """Reassemble consecutive stored chunks without repeating their overlap."""
    if not chunks:
        return ""
    text = chunks[0].text
    for chunk in chunks[1:]:
        following = chunk.text
        overlap = next((
            size for size in range(min(200, len(text), len(following)), 0, -1)
            if text.endswith(following[:size])
        ), 0)
        text += following[overlap:] if overlap else "\n" + following
    return text


def reconstruct_report_pages(report: Report) -> dict[int, str]:
    pages: dict[int, list[ReportChunk]] = {}
    for chunk in report.chunks:
        pages.setdefault(chunk.page_number, []).append(chunk)
    return {number: merge_chunk_texts(chunks) for number, chunks in pages.items()}


def extract_pdf_chunks(content: bytes) -> tuple[int, list[ReportChunk]]:
    """Split each PDF page separately to retain physical page numbers."""
    if not content:
        raise ValueError("PDF dosyası boş.")

    try:
        reader = PdfReader(BytesIO(content))
        if reader.is_encrypted and not reader.decrypt(""):
            raise ValueError("PDF şifreli. Şifresiz bir kopyasını yükleyin.")

        chunks = []
        for page_number, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").strip()
            start = 0
            while start < len(text):
                end = min(start + 1200, len(text))
                excerpt = text[start:end].strip()
                if excerpt:
                    chunks.append(ReportChunk(page_number, excerpt, []))
                if end == len(text):
                    break
                start = end - 200

        page_count = len(reader.pages)
    except (PdfReadError, OSError, TypeError, KeyError) as exc:
        raise ValueError("PDF okunamadı. Geçerli bir PDF yükleyin.") from exc

    if not chunks:
        raise ValueError(
            "PDF içinde okunabilir metin bulunamadı. "
            "Taranmış sayfalar için önce OCR uygulanmalı."
        )
    return page_count, chunks


class ReportStore:
    """Persist report text and vectors together in an atomic SQLite write."""

    def __init__(self) -> None:
        directory = Path(os.environ.get("FINANCIAL_ANALYST_DATA_DIR", "data"))
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "reports.sqlite3"
        with closing(sqlite3.connect(self.path, timeout=30)) as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS reports "
                "(document_id TEXT PRIMARY KEY, payload TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS official_report_sources "
                "(candidate_id TEXT PRIMARY KEY, document_id TEXT NOT NULL, "
                "source TEXT NOT NULL, FOREIGN KEY(document_id) REFERENCES reports(document_id))"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS official_source_document "
                "ON official_report_sources(document_id)"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS official_report_catalog "
                "(candidate_id TEXT PRIMARY KEY, company TEXT NOT NULL, source TEXT NOT NULL)"
            )

    def list_discovered_sources(self, company: str) -> list[OfficialReportSource]:
        with closing(sqlite3.connect(self.path, timeout=30)) as connection:
            rows = connection.execute(
                "SELECT source FROM official_report_catalog WHERE company = ?", (company,),
            ).fetchall()
        return [OfficialReportSource(**json.loads(row[0])) for row in rows]

    def list_imported_sources(self) -> list[OfficialReportSource]:
        with closing(sqlite3.connect(self.path, timeout=30)) as connection:
            rows = connection.execute("SELECT source FROM official_report_sources").fetchall()
        return [OfficialReportSource(**json.loads(row[0])) for row in rows]

    def save_discovered_sources(self, sources: list[OfficialReportSource]) -> int:
        with closing(sqlite3.connect(self.path, timeout=30)) as connection, connection:
            cursor = connection.executemany(
                "INSERT OR IGNORE INTO official_report_catalog VALUES (?, ?, ?)",
                [(item.candidate_id, item.company, json.dumps(asdict(item), ensure_ascii=False)) for item in sources],
            )
            return cursor.rowcount

    def save(self, report: Report) -> None:
        payload = json.dumps(asdict(report), ensure_ascii=False, allow_nan=False)
        with closing(sqlite3.connect(self.path, timeout=30)) as connection:
            with connection:
                connection.execute(
                    "INSERT INTO reports (document_id, payload) VALUES (?, ?)",
                    (report.document_id, payload),
                )

    def get(self, document_id: str) -> Report | None:
        with closing(sqlite3.connect(self.path, timeout=30)) as connection:
            row = connection.execute(
                "SELECT payload FROM reports WHERE document_id = ?",
                (document_id,),
            ).fetchone()
        if row is None:
            return None
        data = json.loads(row[0])
        data["chunks"] = [ReportChunk(**chunk) for chunk in data["chunks"]]
        return Report(**data)

    def delete(self, document_id: str) -> None:
        """Remove the indexed report and its saved source links in one transaction."""
        with closing(sqlite3.connect(self.path, timeout=30)) as connection, connection:
            connection.execute("DELETE FROM official_report_sources WHERE document_id = ?", (document_id,))
            connection.execute("DELETE FROM reports WHERE document_id = ?", (document_id,))

    def list_summaries(self) -> list[ReportSummary]:
        """Read only the metadata the report picker displays."""
        with closing(sqlite3.connect(self.path, timeout=30)) as connection:
            rows = connection.execute(
                f"""
                SELECT {_SUMMARY_COLUMNS},
                       (SELECT source FROM official_report_sources s
                        WHERE s.document_id = r.document_id ORDER BY s.rowid DESC LIMIT 1)
                FROM reports r ORDER BY r.rowid DESC
                """
            ).fetchall()
        return [self._summary(row) for row in rows]

    @staticmethod
    def _summary(row: tuple) -> ReportSummary:
        source = OfficialReportSource(**json.loads(row[4])) if row[4] else None
        return ReportSummary(*row[:4], source)

    def get_official(self, candidate_id: str) -> ReportSummary | None:
        with closing(sqlite3.connect(self.path, timeout=30)) as connection:
            row = self._official_row(connection, candidate_id)
        return self._summary(row) if row else None

    def official_source_for_report(self, document_id: str) -> OfficialReportSource | None:
        with closing(sqlite3.connect(self.path, timeout=30)) as connection:
            row = connection.execute(
                "SELECT source FROM official_report_sources WHERE document_id = ? ORDER BY rowid DESC LIMIT 1",
                (document_id,),
            ).fetchone()
        return OfficialReportSource(**json.loads(row[0])) if row else None

    @staticmethod
    def _official_row(connection: sqlite3.Connection, candidate_id: str) -> tuple | None:
        return connection.execute(
            f"SELECT {_SUMMARY_COLUMNS}, s.source FROM official_report_sources s "
            "JOIN reports r ON r.document_id = s.document_id WHERE s.candidate_id = ?",
            (candidate_id,),
        ).fetchone()

    def find_matching_report(self, page_count: int, chunks: list[ReportChunk]) -> str | None:
        """Reuse a previous upload only when its page numbers and text match exactly."""
        expected = [(chunk.page_number, chunk.text) for chunk in chunks]
        with closing(sqlite3.connect(self.path, timeout=30)) as connection:
            candidates = connection.execute(
                "SELECT document_id FROM reports WHERE json_extract(payload, '$.page_count') = ? "
                "AND json_array_length(payload, '$.chunks') = ? ORDER BY rowid DESC",
                (page_count, len(chunks)),
            )
            for (document_id,) in candidates:
                stored = connection.execute(
                    "SELECT json_extract(chunk.value, '$.page_number'), "
                    "json_extract(chunk.value, '$.text') "
                    "FROM reports r, json_each(r.payload, '$.chunks') chunk "
                    "WHERE r.document_id = ? ORDER BY chunk.key",
                    (document_id,),
                ).fetchall()
                if stored == expected:
                    return document_id
        return None

    def record_official(
        self, source: OfficialReportSource, document_id: str, new_report: Report | None
    ) -> tuple[ReportSummary, bool] | None:
        """Persist a source and any new index together. Concurrent imports share one record."""
        payload = json.dumps(asdict(new_report), ensure_ascii=False, allow_nan=False) if new_report else None
        with closing(sqlite3.connect(self.path, timeout=30)) as connection:
            with connection:
                connection.execute("PRAGMA foreign_keys = ON")
                connection.execute("BEGIN IMMEDIATE")
                row = self._official_row(connection, source.candidate_id)
                if row is not None:
                    return self._summary(row), True
                if payload is not None:
                    connection.execute("INSERT INTO reports VALUES (?, ?)", (document_id, payload))
                elif connection.execute(
                    "SELECT 1 FROM reports WHERE document_id = ?", (document_id,),
                ).fetchone() is None:
                    return None
                connection.execute(
                    "INSERT INTO official_report_sources VALUES (?, ?, ?)",
                    (source.candidate_id, document_id, json.dumps(asdict(source), ensure_ascii=False)),
                )
                return self._summary(self._official_row(connection, source.candidate_id)), new_report is None
