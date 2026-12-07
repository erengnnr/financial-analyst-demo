from collections.abc import Iterator
from dataclasses import asdict
import json
import math
import re
from time import perf_counter
from typing import Literal, NotRequired, TypedDict
from uuid import uuid4

import httpx
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, TypeAdapter, ValidationError

from financial_analyst.documents import Report, ReportChunk, extract_pdf_chunks, merge_chunk_texts
from financial_analyst.llm import answer_report_question, select_report_sources
from financial_analyst.question_trace import QuestionStep, QuestionTrace, active_step, start_model_call
from financial_analyst.search_ranking import rank_anchors
from financial_analyst.verified_answers import (
    accounting_basis_question, answer_accounting_basis, answer_from_table, table_question,
)


EMBEDDING_MODEL = "embeddinggemma"
INSUFFICIENT_INFORMATION = "Bu soruyu yanıtlamak için raporda yeterli bilgi bulunamadı."
QUOTE_NOT_IN_SOURCE = "Ollama returned a quote that is absent from its source."


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: str
    quote: str = Field(min_length=1)


class GroundedAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    # Some Ollama paths sort schema keys. Keep generation order alphabetical too.
    evidence: list[Evidence] = Field(alias="a_evidence")
    answer: str = Field(min_length=1, alias="b_answer")
    answerable: bool = Field(alias="c_answerable")


class SourceSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: str = Field(min_length=1)


class ReportQuestionState(TypedDict):
    report: Report
    question: str
    sources: NotRequired[list[dict]]
    content: NotRequired[str]
    validation_error: NotRequired[str | None]
    repair_attempted: NotRequired[bool]
    result: NotRequired[tuple[str, list[dict]]]


def embed_texts(texts: list[str], model: str = EMBEDDING_MODEL) -> list[list[float]]:
    vectors = []
    vector_adapter = TypeAdapter(list[list[FiniteFloat]])
    with httpx.Client(timeout=180.0, trust_env=False) as client:
        for start in range(0, len(texts), 16):
            batch = texts[start:start + 16]
            call = start_model_call("embed", model)
            response = client.post(
                "http://localhost:11434/api/embed",
                json={"model": model, "input": batch, "truncate": False},
            )
            response.raise_for_status()
            try:
                data = response.json()
                batch_vectors = vector_adapter.validate_python(data["embeddings"])
            except (ValueError, KeyError, TypeError) as exc:
                raise httpx.HTTPError("Ollama returned invalid embeddings.") from exc
            if len(batch_vectors) != len(batch):
                raise httpx.HTTPError("Ollama returned an unexpected embedding count.")
            if call is not None:
                call.record_usage(data)
            for vector in batch_vectors:
                norm = math.hypot(*vector)
                if not norm or not math.isfinite(norm):
                    raise httpx.HTTPError("Ollama returned an empty or zero vector.")
                if vectors and len(vector) != len(vectors[0]):
                    raise httpx.HTTPError("Ollama returned inconsistent vector sizes.")
                vectors.append([value / norm for value in vector])
    return vectors


def index_report(content: bytes, filename: str) -> Report:
    page_count, chunks = extract_pdf_chunks(content)
    return index_report_chunks(filename, page_count, chunks)


def index_report_chunks(filename: str, page_count: int, chunks: list[ReportChunk]) -> Report:
    embeddings = embed_texts([chunk.text for chunk in chunks])
    for chunk, vector in zip(chunks, embeddings, strict=True):
        chunk.embedding = vector
    return Report(
        document_id=uuid4().hex,
        filename=filename,
        page_count=page_count,
        embedding_model=EMBEDDING_MODEL,
        chunks=chunks,
    )


def retrieve_chunks(report: Report, question: str) -> list[ReportChunk]:
    query_vector = embed_texts([question], model=report.embedding_model)[0]
    scores = []
    for chunk in report.chunks:
        if len(chunk.embedding) != len(query_vector):
            raise httpx.HTTPError(
                "Embedding dimensions changed. Upload the report again."
            )
        similarity = sum(
            stored * query
            for stored, query in zip(chunk.embedding, query_vector, strict=True)
        )
        scores.append(similarity)
    return _expand_context(report, rank_anchors(report.chunks, question, scores))


def _expand_context(report: Report, anchors: list[int]) -> list[ReportChunk]:
    """Keep nearby table headings and units with each retrieved passage."""
    windows: list[set[int]] = []
    for anchor in anchors:
        page_number = report.chunks[anchor].page_number
        window = {
            index
            for index in range(max(0, anchor - 1), min(len(report.chunks), anchor + 2))
            if report.chunks[index].page_number == page_number
        }
        overlapping = [index for index, old in enumerate(windows) if old & window]
        if overlapping:
            first = overlapping[0]
            windows[first].update(window)
            for index in reversed(overlapping[1:]):
                windows[first].update(windows.pop(index))
        else:
            windows.append(window)

    passages = []
    for window in windows:
        indices = sorted(window)
        text = merge_chunk_texts([report.chunks[index] for index in indices])
        passages.append(ReportChunk(report.chunks[indices[0]].page_number, text, []))
    return passages


def ask_report(
    report: Report, question: str, trace: QuestionTrace | None = None
) -> tuple[str, list[dict]]:
    result = _question_graph.invoke({"report": report, "question": question}, context=trace)
    return result["result"]


def stream_report_question(report: Report, question: str, trace: QuestionTrace) -> Iterator[dict]:
    result = None
    for mode, event in _question_graph.stream(
        {"report": report, "question": question}, context=trace, stream_mode=["custom", "updates"]
    ):
        if mode == "custom":
            yield event
        else:
            for node in ("verified_table_answer", "verified_accounting_basis", "validate_answer"):
                update = event.get(node)
                if update and "result" in update:
                    result = update["result"]
    if result is None:
        raise RuntimeError("Question workflow ended without an answer.")
    answer, sources = result
    yield {"type": "result", "answer": answer, "sources": sources}


def _retrieve_question_sources(state: ReportQuestionState) -> dict:
    report = state["report"]
    chunks = retrieve_chunks(report, state["question"])
    sources = [
        {
            "source_id": f"S{index}",
            "filename": report.filename,
            "page_number": chunk.page_number,
            "excerpt": chunk.text,
        }
        for index, chunk in enumerate(chunks, start=1)
    ]
    return {"sources": sources}


def _try_table_answer(state: ReportQuestionState) -> dict:
    result = answer_from_table(state["report"], state["question"])
    return {"result": result, "sources": result[1]} if result is not None else {}


def _try_accounting_basis(state: ReportQuestionState) -> dict:
    result = answer_accounting_basis(state["report"], state["question"])
    return {"result": result, "sources": result[1]} if result is not None else {}


def _question_entry(state: ReportQuestionState) -> Literal["table", "accounting_basis", "retrieve"]:
    if table_question(state["question"]):
        return "table"
    return "accounting_basis" if accounting_basis_question(state["question"]) else "retrieve"


def _after_verified_lookup(state: ReportQuestionState) -> Literal["done", "retrieve"]:
    return "done" if state.get("result") is not None else "retrieve"


def _choose_question_sources(state: ReportQuestionState) -> dict:
    return {"sources": _select_answer_sources(state["question"], state["sources"])}


def _request_grounded_answer(
    question: str,
    sources: list[dict],
    *,
    previous_answer: str | None = None,
    correction: str | None = None,
) -> str:
    schema = GroundedAnswer.model_json_schema()
    schema["$defs"]["Evidence"]["properties"]["source_id"]["enum"] = [
        source["source_id"] for source in sources
    ]
    if correction == QUOTE_NOT_IN_SOURCE:
        # Source selection provides one passage. Let the repair pick a
        # verbatim line from it so the model cannot retype that line incorrectly.
        lines = dict.fromkeys(
            line.strip()
            for source in sources
            for line in source["excerpt"].splitlines()
            if 8 <= len(line.strip()) <= 320
        )
        if lines:
            schema["$defs"]["Evidence"]["properties"]["quote"]["enum"] = list(lines)
    return answer_report_question(
        question,
        json.dumps(sources, ensure_ascii=False),
        schema,
        previous_answer=previous_answer,
        correction=correction,
    )


def _generate_question_answer(state: ReportQuestionState) -> dict:
    return {"content": _request_grounded_answer(state["question"], state["sources"])}


def _validate_question_answer(state: ReportQuestionState) -> dict:
    try:
        result = _validate_grounded_answer(state["content"], state["sources"])
    except httpx.HTTPError as exc:
        if state.get("repair_attempted", False):
            raise
        return {"validation_error": str(exc)}
    return {"result": result, "validation_error": None}


def _route_after_validation(state: ReportQuestionState) -> Literal["repair", "done"]:
    return "repair" if state["validation_error"] is not None else "done"


def _repair_question_answer(state: ReportQuestionState) -> dict:
    content = _request_grounded_answer(
        state["question"],
        state["sources"],
        previous_answer=state["content"],
        correction=state["validation_error"],
    )
    return {"content": content, "repair_attempted": True}


def _validate_grounded_answer(content: str, sources: list[dict]) -> tuple[str, list[dict]]:
    try:
        result = GroundedAnswer.model_validate_json(content)
    except ValidationError as exc:
        raise httpx.HTTPError("Ollama returned an invalid answer format.") from exc

    if not result.answerable or not result.evidence:
        return INSUFFICIENT_INFORMATION, []
    sources_by_id = {source["source_id"]: source for source in sources}
    used_ids = set()
    for evidence in result.evidence:
        source = sources_by_id.get(evidence.source_id)
        if source is None:
            raise httpx.HTTPError("Ollama cited a source that was not provided.")
        quote = " ".join(evidence.quote.split())
        excerpt = " ".join(source["excerpt"].split())
        if not quote or quote not in excerpt:
            raise httpx.HTTPError(QUOTE_NOT_IN_SOURCE)
        used_ids.add(evidence.source_id)
    mentioned_ids = re.findall(r"\bS\d+\b", result.answer, flags=re.IGNORECASE)
    if not {source_id.upper() for source_id in mentioned_ids}.issubset(used_ids):
        raise httpx.HTTPError("Ollama mentioned a source without quoted evidence.")
    if not result.answer.strip():
        raise httpx.HTTPError("Ollama returned an empty report answer.")
    cited_sources = [source for source in sources if source["source_id"] in used_ids]
    note_pattern = r"\b(?:not|dipnot)\s+(\d+(?:\.\d+)*)\b"
    mentioned_notes = set(re.findall(note_pattern, result.answer, flags=re.IGNORECASE))
    supported_notes = set(re.findall(
        note_pattern,
        "\n".join(source["excerpt"] for source in cited_sources),
        flags=re.IGNORECASE,
    ))
    if not mentioned_notes.issubset(supported_notes):
        raise httpx.HTTPError("Ollama referenced a note absent from its cited sources.")
    return result.answer.strip(), cited_sources


def _select_answer_sources(question: str, sources: list[dict]) -> list[dict]:
    schema = SourceSelection.model_json_schema()
    schema["properties"]["source_id"]["enum"] = [source["source_id"] for source in sources]
    content = select_report_sources(question, json.dumps(sources, ensure_ascii=False), schema)
    try:
        selection = SourceSelection.model_validate_json(content)
    except ValidationError as exc:
        raise httpx.HTTPError("Ollama returned an invalid source selection.") from exc
    sources_by_id = {source["source_id"]: source for source in sources}
    if selection.source_id not in sources_by_id:
        raise httpx.HTTPError("Ollama selected a source that was not provided.")
    return [sources_by_id[selection.source_id]]


def _observe_node(name, node):
    def run(state: ReportQuestionState, runtime: Runtime[QuestionTrace]) -> dict:
        trace = runtime.context
        if trace is None:
            return node(state)
        runtime.stream_writer({"type": "step_started", "node": name})
        step = QuestionStep(name)
        started = perf_counter()
        token = active_step.set(step)
        try:
            update = node(state)
            if update.get("validation_error"):
                step.status = "needs_repair"
            if "sources" in update:
                step.source_pages = list(dict.fromkeys(source["page_number"] for source in update["sources"]))
            return update
        except Exception as exc:
            step.status = "error"
            step.error_type = type(exc).__name__
            raise
        finally:
            active_step.reset(token)
            step.elapsed_ms = round((perf_counter() - started) * 1000, 2)
            trace.steps.append(step)
            runtime.stream_writer({"type": "step_finished", "step": asdict(step)})

    return run


_question_graph = (
    StateGraph(ReportQuestionState, context_schema=QuestionTrace)
    .add_node("verified_table_answer", _observe_node("verified_table_answer", _try_table_answer))
    .add_node("verified_accounting_basis", _observe_node("verified_accounting_basis", _try_accounting_basis))
    .add_node("retrieve_sources", _observe_node("retrieve_sources", _retrieve_question_sources))
    .add_node("select_source", _observe_node("select_source", _choose_question_sources))
    .add_node("generate_answer", _observe_node("generate_answer", _generate_question_answer))
    .add_node("validate_answer", _observe_node("validate_answer", _validate_question_answer))
    .add_node("repair_answer", _observe_node("repair_answer", _repair_question_answer))
    .add_conditional_edges(START, _question_entry, {
        "table": "verified_table_answer", "accounting_basis": "verified_accounting_basis",
        "retrieve": "retrieve_sources",
    })
    .add_conditional_edges("verified_table_answer", _after_verified_lookup, {
        "done": END, "retrieve": "retrieve_sources",
    })
    .add_conditional_edges("verified_accounting_basis", _after_verified_lookup, {
        "done": END, "retrieve": "retrieve_sources",
    })
    .add_edge("retrieve_sources", "select_source")
    .add_edge("select_source", "generate_answer")
    .add_edge("generate_answer", "validate_answer")
    .add_conditional_edges(
        "validate_answer", _route_after_validation, {"repair": "repair_answer", "done": END}
    )
    .add_edge("repair_answer", "validate_answer")
    .compile()
)
