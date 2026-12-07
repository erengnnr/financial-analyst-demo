"""Shared query contracts for the HTTP and MCP interfaces."""

from typing import Annotated

from pydantic import BaseModel, StringConstraints

from financial_analyst.documents import Report
from financial_analyst.rag import retrieve_chunks


NonEmptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class QuestionRequest(BaseModel):
    document_id: NonEmptyText
    question: NonEmptyText


class SourceResponse(BaseModel):
    source_id: str
    filename: str
    page_number: int
    excerpt: str


class QuestionResponse(BaseModel):
    document_id: str
    answer: str
    sources: list[SourceResponse]


def search_report_sources(report: Report, question: str) -> list[SourceResponse]:
    return [
        SourceResponse(
            source_id=f"S{index}",
            filename=report.filename,
            page_number=chunk.page_number,
            excerpt=chunk.text,
        )
        for index, chunk in enumerate(retrieve_chunks(report, question), start=1)
    ]
