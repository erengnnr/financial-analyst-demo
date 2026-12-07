"""Deterministic checks for the financial question-answer reference set."""

from collections import Counter
from dataclasses import dataclass
from math import ceil, isfinite
import re
from statistics import median
from typing import Literal
import unicodedata

from financial_analyst.rag import INSUFFICIENT_INFORMATION


Outcome = Literal[
    "correct", "correct_refusal", "false_refusal", "unsupported_answer",
    "wrong_amount_or_unit", "insufficient_evidence", "request_error",
]
PASSING_OUTCOMES = frozenset({"correct", "correct_refusal"})
OUTCOMES = PASSING_OUTCOMES | {
    "false_refusal", "unsupported_answer", "wrong_amount_or_unit",
    "insufficient_evidence", "request_error",
}
_NUMBER = r"(?:\(\s*\d+(?:[.,]\d+)*\s*\)|[−–-]?\d+(?:[.,]\d+)*)"
_NUMBERS = re.compile(rf"(?<![\d.,]){_NUMBER}(?![\d.,]\d)")
_MONEY = re.compile(
    rf"(?<![\d.,])(?P<number>{_NUMBER})\s*\(?\s*(?P<scale>milyon|bin)\s+"
    r"(?:TL|TRY|Türk\s+Lirası)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ExpectedAmount:
    amount: int
    scale: Literal["milyon", "bin"]
    pages: tuple[int, ...]
    row_labels: tuple[str, ...]


@dataclass(frozen=True)
class EvaluationCase:
    id: str
    report: str
    question: str
    expected: ExpectedAmount | None


@dataclass(frozen=True)
class EvaluationTrace:
    route: Literal["verified_table", "rag"] | None
    model_calls: int
    expected_page_retrieved: bool | None
    expected_page_selected: bool | None


@dataclass(frozen=True)
class CaseResult:
    case_id: str
    report: str
    answerable: bool
    outcome: Outcome
    detail: str
    elapsed_ms: float
    http_status: int | None = None
    run_id: str | None = None
    diagnosis: str | None = None
    trace: EvaluationTrace | None = None


def _integer(token: str) -> int | None:
    token = re.sub(r"\s+", "", token)
    negative = token[0] in "−–-("
    digits = token.strip("−–-()")
    if digits.isdecimal():
        value = int(digits)
    elif re.fullmatch(r"[1-9]\d{0,2}(?P<group>[.,])\d{3}(?:(?P=group)\d{3})*", digits):
        value = int(digits.replace(".", "").replace(",", ""))
    else:
        return None
    return -value if negative else value


def _label(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text.casefold().replace("ı", "i"))
    plain = "".join(char for char in normalized if not unicodedata.combining(char))
    return " ".join(re.findall(r"\w+", plain))


def source_supports(source: dict, expected: ExpectedAmount) -> bool:
    if source.get("page_number") not in expected.pages:
        return False
    excerpt = source.get("excerpt")
    if not isinstance(excerpt, str):
        return False
    labels = [f" {_label(label)} " for label in expected.row_labels]
    for line in excerpt.splitlines():
        normalized = f" {_label(line)} "
        if any(label in normalized for label in labels) and any(
            _integer(match.group()) == expected.amount for match in _NUMBERS.finditer(line)
        ):
            return True
    return False


def assess_answer(case: EvaluationCase, response: dict) -> tuple[Outcome, str]:
    answer = response["answer"].strip()
    sources = response["sources"]
    refused = answer == INSUFFICIENT_INFORMATION and not sources
    expected = case.expected
    if expected is None:
        if refused:
            return "correct_refusal", "Raporda olmayan bilgi için yanıt vermedi."
        return "unsupported_answer", "Bu sorunun yanıtı verilen raporda bulunmuyor."
    if refused:
        return "false_refusal", "Yanıt raporda var."

    amounts = {
        (_integer(match["number"]), match["scale"].lower())
        for match in _MONEY.finditer(answer)
    }
    if amounts != {(expected.amount, expected.scale)}:
        return "wrong_amount_or_unit", f"Beklenen tek tutar {expected.amount} {expected.scale} TL."
    if not any(source_supports(source, expected) for source in sources):
        return "insufficient_evidence", "Tutarı ve tablo satırını birlikte gösteren kaynak eksik."
    return "correct", "Tutar, birim ve kaynak satırı eşleşti."


def diagnose(case: EvaluationCase, outcome: Outcome, trace: dict) -> str | None:
    if outcome == "request_error":
        return next((step["node"] for step in trace["steps"] if step["status"] == "error"), None)
    if case.expected is None or outcome == "correct":
        return None

    expected_pages = set(case.expected.pages)
    steps = {step["node"]: step for step in trace["steps"]}
    for node in ("retrieve_sources", "select_source"):
        step = steps.get(node)
        if step is None:
            return None
        if expected_pages.isdisjoint(step["source_pages"]):
            return node
    return "answer_or_evidence"


def measure_trace(case: EvaluationCase, trace: dict) -> EvaluationTrace:
    steps = {step["node"]: step for step in trace["steps"]}
    table = steps.get("verified_table_answer")
    retrieval = steps.get("retrieve_sources")
    if retrieval is not None:
        route = "rag"
    elif table and table.get("source_pages") and trace["outcome"] == "answered":
        route = "verified_table"
    else:
        route = None

    def page_hit(node: str) -> bool | None:
        step = steps.get(node)
        if case.expected is None or step is None or step["status"] != "ok":
            return None
        return not set(case.expected.pages).isdisjoint(step["source_pages"])

    model_calls = trace["model_call_count"]
    if type(model_calls) is not int or model_calls < 0:
        raise ValueError("Trace contains an invalid model call count.")
    return EvaluationTrace(route, model_calls, page_hit("retrieve_sources"), page_hit("select_source"))


def _latency(times: list[float]) -> dict:
    times = sorted(times)
    return {
        "latency_samples": len(times),
        "p50_ms": round(median(times), 2) if times else None,
        "p95_ms": times[ceil(0.95 * len(times)) - 1] if times else None,
    }


def _route_summary(results: list[CaseResult]) -> dict:
    routes = {}
    for name in ("verified_table", "rag"):
        rows = [result for result in results if result.trace and result.trace.route == name]
        if rows:
            routes[name] = {
                "cases": len(rows),
                "passed": sum(result.outcome in PASSING_OUTCOMES for result in rows),
                "model_calls": sum(result.trace.model_calls for result in rows),
                **_latency([result.elapsed_ms for result in rows if result.outcome != "request_error"]),
            }
    traced = [result.trace for result in results if result.trace is not None]
    pages = {}
    for name, checks in (
        ("retrieved", [trace.expected_page_retrieved for trace in traced]),
        ("selected", [trace.expected_page_selected for trace in traced]),
    ):
        observed = [value for value in checks if value is not None]
        pages[name] = {"hits": sum(observed), "observations": len(observed)}
    return {
        "traced_cases": len(traced),
        "routes": routes,
        "expected_pages": pages,
        "diagnoses": dict(Counter(result.diagnosis for result in results if result.diagnosis)),
    }


def summarize(results: list[CaseResult]) -> dict:
    counts = Counter(result.outcome for result in results)
    answerable = sum(result.answerable for result in results)
    unanswerable = len(results) - answerable
    times = [result.elapsed_ms for result in results if result.outcome != "request_error"]
    return {
        "cases": len(results),
        "answerable_cases": answerable,
        "unanswerable_cases": unanswerable,
        "counts": dict(counts),
        "grounded_accuracy": counts["correct"] / answerable if answerable else None,
        "false_refusal_rate": counts["false_refusal"] / answerable if answerable else None,
        "unsupported_answer_rate": counts["unsupported_answer"] / unanswerable if unanswerable else None,
        **_latency(times),
        "workflow": _route_summary(results),
    }


def read_baseline(
    baseline: dict, dataset_version: int, cases: list[EvaluationCase], document_ids: dict[str, str],
) -> dict[str, CaseResult]:
    if baseline["dataset_version"] != dataset_version:
        raise ValueError("Referans soru seti sürümleri farklı.")
    reports = {case.report for case in cases}
    if set(baseline["documents"]) != reports or any(
        baseline["documents"][report]["document_id"] != document_ids[report] for report in reports
    ):
        raise ValueError("Aynı rapor kayıtlarının belge kimliklerini kullan.")

    rows = baseline["results"]
    by_id = {row["case_id"]: row for row in rows}
    if len(by_id) != len(rows) or set(by_id) != {case.id for case in cases}:
        raise ValueError("Önceki koşuyla aynı soruları seç.")
    results = {}
    for case in cases:
        row = by_id[case.id]
        outcome, elapsed_ms = row["outcome"], row["elapsed_ms"]
        answerable = case.expected is not None
        if (
            row["report"] != case.report
            or row["answerable"] is not answerable
            or outcome not in OUTCOMES
            or type(elapsed_ms) not in (float, int)
            or not isfinite(elapsed_ms)
            or elapsed_ms < 0
        ):
            raise ValueError(f"Önceki koşudaki {case.id} kaydı geçersiz.")
        results[case.id] = CaseResult(case.id, case.report, answerable, outcome, "", elapsed_ms)
    return results


def compare_runs(previous: dict[str, CaseResult], current: list[CaseResult]) -> dict:
    pairs = [(previous[result.case_id], result) for result in current]
    paired_times = [(before.elapsed_ms, after.elapsed_ms) for before, after in pairs
                    if before.outcome != "request_error" and after.outcome != "request_error"]
    transitions = [
        {"case_id": after.case_id, "before": before.outcome, "after": after.outcome}
        for before, after in pairs if before.outcome != after.outcome
    ]
    before_accuracy = summarize([before for before, _ in pairs])["grounded_accuracy"]
    after_accuracy = summarize(current)["grounded_accuracy"]
    return {
        "grounded_accuracy": {"before": before_accuracy, "after": after_accuracy},
        "paired_latency": {
            "before": _latency([before for before, _ in paired_times]),
            "after": _latency([after for _, after in paired_times]),
        },
        "improved": sum(before.outcome not in PASSING_OUTCOMES and after.outcome in PASSING_OUTCOMES
                        for before, after in pairs),
        "regressed": sum(before.outcome in PASSING_OUTCOMES and after.outcome not in PASSING_OUTCOMES
                         for before, after in pairs),
        "changed_outcomes": transitions,
    }
