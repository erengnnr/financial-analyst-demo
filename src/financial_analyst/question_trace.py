"""Keep local timings and model usage for report questions."""

from contextlib import closing
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
import json
import logging
import os
from pathlib import Path
import sqlite3
from time import perf_counter
from typing import Any, Literal
from uuid import uuid4


logger = logging.getLogger(__name__)
MAX_SAVED_RUNS = 500
RunOutcome = Literal["answered", "insufficient_information", "error", "interrupted"]


def _token_count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


@dataclass
class ModelCall:
    endpoint: Literal["embed", "chat"]
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None

    def record_usage(self, payload: dict) -> None:
        self.input_tokens = _token_count(payload.get("prompt_eval_count"))
        self.output_tokens = _token_count(payload.get("eval_count"))


@dataclass
class QuestionStep:
    node: str
    elapsed_ms: float = 0.0
    status: Literal["ok", "needs_repair", "error"] = "ok"
    error_type: str | None = None
    source_pages: list[int] = field(default_factory=list)
    model_calls: list[ModelCall] = field(default_factory=list)


active_step: ContextVar[QuestionStep | None] = ContextVar("active_question_step", default=None)


def start_model_call(endpoint: Literal["embed", "chat"], model: str) -> ModelCall | None:
    step = active_step.get()
    if step is None:
        return None
    call = ModelCall(endpoint, model)
    step.model_calls.append(call)
    return call


@dataclass
class QuestionTrace:
    run_id: str = field(default_factory=lambda: uuid4().hex)
    started_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    steps: list[QuestionStep] = field(default_factory=list)
    _started: float = field(default_factory=perf_counter, repr=False)

    def finish(self, outcome: RunOutcome) -> dict[str, Any]:
        trace = {
            "run_id": self.run_id,
            "started_at": self.started_at,
            "outcome": outcome,
            "elapsed_ms": round((perf_counter() - self._started) * 1000, 2),
            "repair_attempts": sum(step.node == "repair_answer" for step in self.steps),
            "model_call_count": sum(len(step.model_calls) for step in self.steps),
            "steps": [asdict(step) for step in self.steps],
        }
        try:
            _save_trace(trace)
        except (OSError, sqlite3.Error):
            logger.warning("Could not save question run %s", self.run_id, exc_info=True)
        return trace


def _trace_path() -> Path:
    return Path(os.environ.get("FINANCIAL_ANALYST_DATA_DIR", "data")) / "question-runs.sqlite3"


def _save_trace(trace: dict) -> None:
    path = _trace_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=2)) as connection, connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS question_runs (run_id TEXT PRIMARY KEY, payload TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO question_runs VALUES (?, ?)", (trace["run_id"], json.dumps(trace))
        )
        connection.execute(
            "DELETE FROM question_runs WHERE rowid IN "
            "(SELECT rowid FROM question_runs ORDER BY rowid DESC LIMIT -1 OFFSET ?)",
            (MAX_SAVED_RUNS,),
        )


def get_question_trace(run_id: str) -> dict | None:
    path = _trace_path()
    if not path.exists():
        return None
    with closing(sqlite3.connect(path, timeout=2)) as connection:
        if connection.execute(
            "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'question_runs'"
        ).fetchone() is None:
            return None
        row = connection.execute(
            "SELECT payload FROM question_runs WHERE run_id = ?", (run_id,)
        ).fetchone()
    return json.loads(row[0]) if row else None
