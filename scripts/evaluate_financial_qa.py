"""Evaluate a running Analyst API against verified financial report questions."""

import argparse
from collections import Counter
from dataclasses import asdict
from datetime import UTC, datetime
import json
from pathlib import Path
import re
from time import perf_counter

import httpx

from financial_analyst.evaluation import (
    PASSING_OUTCOMES, CaseResult, EvaluationCase, ExpectedAmount, assess_answer,
    compare_runs, diagnose, measure_trace, read_baseline, summarize,
)


DATASET = Path(__file__).resolve().parents[1] / "evals" / "financial_qa.json"
LABELS = {
    "correct": "DOĞRU",
    "correct_refusal": "DOĞRU RET",
    "false_refusal": "YANLIŞ RET",
    "unsupported_answer": "DAYANAKSIZ YANIT",
    "wrong_amount_or_unit": "TUTAR/BİRİM HATASI",
    "insufficient_evidence": "KAYNAK EKSİK VEYA YANLIŞ",
    "request_error": "İSTEK HATASI",
}
STAGES = {
    "verified_table_answer": "finansal tablo doğrulaması",
    "retrieve_sources": "raporda arama",
    "select_source": "kaynak seçimi",
    "generate_answer": "yanıt üretimi",
    "validate_answer": "kanıt doğrulama",
    "repair_answer": "yanıtı düzeltme",
    "answer_or_evidence": "yanıt veya kanıt içeriği",
}
ROUTES = {"verified_table": "Doğrulanmış tablo", "rag": "RAG"}


def load_cases(dataset: dict) -> list[EvaluationCase]:
    cases = []
    for row in dataset["cases"]:
        expected = row["expected"]
        amount = None if expected is None else ExpectedAmount(
            expected["amount"], expected["scale"], tuple(expected["pages"]), tuple(expected["row_labels"]),
        )
        cases.append(EvaluationCase(row["id"], row["report"], row["question"], amount))
    return cases


def evaluate_case(client: httpx.Client, case: EvaluationCase, document_id: str) -> CaseResult:
    started = perf_counter()
    http_status = None
    run_id = None
    elapsed_ms = None
    try:
        response = client.post("/questions", json={"document_id": document_id, "question": case.question})
        elapsed_ms = round((perf_counter() - started) * 1000, 2)
        http_status = response.status_code
        run_id = response.headers.get("X-Run-ID")
        response.raise_for_status()
        data = response.json()
        if data["document_id"] != document_id:
            raise ValueError("API farklı belge kimliği döndürdü.")
        outcome, detail = assess_answer(case, data)
    except httpx.HTTPStatusError as exc:
        outcome, detail = "request_error", f"API HTTP {exc.response.status_code} döndürdü."
    except httpx.HTTPError as exc:
        outcome, detail = "request_error", f"API bağlantı hatası ({type(exc).__name__})."
    except (AttributeError, KeyError, TypeError, ValueError):
        outcome, detail = "request_error", "API beklenen soru yanıtı biçimini döndürmedi."
    if elapsed_ms is None:
        elapsed_ms = round((perf_counter() - started) * 1000, 2)

    stage = None
    metrics = None
    if run_id and re.fullmatch(r"[0-9a-f]{32}", run_id):
        try:
            trace_response = client.get(f"/question-runs/{run_id}", timeout=5)
            trace_response.raise_for_status()
            trace = trace_response.json()
            metrics = measure_trace(case, trace)
            if outcome not in PASSING_OUTCOMES:
                stage = diagnose(case, outcome, trace)
        except (httpx.HTTPError, AttributeError, KeyError, TypeError, ValueError):
            pass

    return CaseResult(case.id, case.report, case.expected is not None, outcome, detail,
                      elapsed_ms, http_status, run_id, stage, metrics)


def print_summary(summary: dict) -> None:
    print(f"\nÖzet · {summary['cases']} soru "
          f"({summary['answerable_cases']} yanıtlanabilir, {summary['unanswerable_cases']} rapor dışında)")
    for key, label in (
        ("grounded_accuracy", "Kaynaklı doğruluk"),
        ("false_refusal_rate", "Yanlış ret"),
        ("unsupported_answer_rate", "Dayanaksız yanıt"),
    ):
        value = summary[key]
        if value is not None:
            print(f"{label}: %{value * 100:.1f}")
    counts = Counter(summary["counts"])
    print(f"İstek hatası: {counts['request_error']}")
    if summary["latency_samples"]:
        print(f"Gecikme ({summary['latency_samples']} yanıt): "
              f"p50 {summary['p50_ms'] / 1000:.2f} sn · p95 {summary['p95_ms'] / 1000:.2f} sn")
    workflow = summary["workflow"]
    print(f"İşlem izi alınan soru · {workflow['traced_cases']}/{summary['cases']}")
    for route, row in workflow["routes"].items():
        latency = f" · p50 {row['p50_ms'] / 1000:.2f} sn" if row["p50_ms"] is not None else ""
        print(f"{ROUTES[route]} · {row['passed']}/{row['cases']} başarılı "
              f"· {row['model_calls']} model çağrısı{latency}")
    for key, label in (
        ("retrieved", "Aramada beklenen PDF sayfası"),
        ("selected", "Seçilen kaynakta beklenen PDF sayfası"),
    ):
        row = workflow["expected_pages"][key]
        if row["observations"]:
            print(f"{label} · {row['hits']}/{row['observations']}")


def print_comparison(comparison: dict) -> None:
    print(f"\nÖnceki koşuya göre · {comparison['improved']} iyileşen · {comparison['regressed']} gerileyen")
    accuracy = comparison["grounded_accuracy"]
    if accuracy["before"] is not None:
        print(f"Kaynaklı doğruluk · %{accuracy['before'] * 100:.1f} → %{accuracy['after'] * 100:.1f}")
    before, after = comparison["paired_latency"]["before"], comparison["paired_latency"]["after"]
    if before["latency_samples"]:
        print(f"Eşleşen gecikmeler ({before['latency_samples']} soru) · "
              f"p50 {before['p50_ms'] / 1000:.2f} → {after['p50_ms'] / 1000:.2f} sn · "
              f"p95 {before['p95_ms'] / 1000:.2f} → {after['p95_ms'] / 1000:.2f} sn")
    for row in comparison["changed_outcomes"]:
        print(f"{row['case_id']} · {LABELS[row['before']]} → {LABELS[row['after']]}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Finansal RAG soru-cevap değerlendirmesi")
    parser.add_argument("--document-id", help="Koç Holding 2025 yıllık faaliyet raporunun belge kimliği")
    parser.add_argument("--tupras-document-id", help="Tüpraş 31.12.2025 konsolide tablolarının belge kimliği")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="FastAPI adresi")
    parser.add_argument("--case", help="Yalnızca bu soru kimliğini çalıştır")
    parser.add_argument("--output", type=Path, help="Değerlendirme JSON dosyasının yolu")
    parser.add_argument("--compare-with", type=Path, help="Aynı belge ve sorularla alınmış önceki JSON")
    args = parser.parse_args()

    dataset = json.loads(DATASET.read_text(encoding="utf-8"))
    document_ids = {
        key: document_id for key, document_id in (
            ("koc_2025", args.document_id), ("tupras_2025", args.tupras_document_id),
        ) if document_id
    }
    if not document_ids:
        parser.error("--document-id veya --tupras-document-id gerekli.")
    cases = [
        case for case in load_cases(dataset)
        if case.report in document_ids and (args.case is None or case.id == args.case)
    ]
    if not cases:
        parser.error("Verilen belge veya soru kimliğiyle eşleşen bir kontrol yok.")

    previous = None
    if args.compare_with:
        try:
            previous = read_baseline(json.loads(args.compare_with.read_text(encoding="utf-8")),
                                     dataset["version"], cases, document_ids)
        except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
            parser.error(f"Önceki koşu okunamadı. {exc}")

    results = []
    reports = {}
    timeout = httpx.Timeout(750.0, connect=5.0)
    with httpx.Client(base_url=args.base_url, timeout=timeout, trust_env=False) as client:
        try:
            registered = client.get("/documents", timeout=45)
            registered.raise_for_status()
            documents = {item["document_id"]: item for item in registered.json()}
            for report_key in sorted({case.report for case in cases}):
                reference = dataset["reports"][report_key]
                document = documents.get(document_ids[report_key])
                if document is None or document["page_count"] != reference["page_count"]:
                    raise ValueError(
                        f"{reference['name']} için kayıtlı {reference['page_count']} sayfalık PDF kimliğini kullan."
                    )
                reports[report_key] = document
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            print(f"Değerlendirme başlatılamadı. {exc}")
            return 2

        for case in cases:
            result = evaluate_case(client, case, document_ids[case.report])
            results.append(result)
            stage = f" · Olası sorun alanı {STAGES.get(result.diagnosis, result.diagnosis)}" if result.diagnosis else ""
            route = result.trace.route if result.trace else None
            workflow = f" · {ROUTES[route]} · {result.trace.model_calls} model çağrısı" if route else ""
            print(f"{LABELS[result.outcome]} | {case.id} | {result.elapsed_ms / 1000:.2f} sn"
                  f" | {result.detail}{workflow}{stage}", flush=True)

    summary = summarize(results)
    print_summary(summary)
    now = datetime.now(UTC)
    output = args.output or Path("data/evaluations") / f"financial-qa-{now:%Y%m%dT%H%M%S%fZ}.json"
    report = {
        "dataset_version": dataset["version"],
        "completed_at": now.isoformat(),
        "documents": reports,
        "summary": summary,
        "results": [asdict(result) for result in results],
    }
    if previous is not None:
        report["comparison"] = compare_runs(previous, results)
        print_comparison(report["comparison"])
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        print(f"Sonuç dosyasına yazılamadı. {exc}")
        return 2
    print(f"Sonuçlar: {output}")
    return int(any(result.outcome not in PASSING_OUTCOMES for result in results))


if __name__ == "__main__":
    raise SystemExit(main())
