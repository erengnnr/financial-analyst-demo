import pytest

from financial_analyst.evaluation import (
    CaseResult, EvaluationCase, ExpectedAmount, assess_answer, compare_runs, diagnose,
    measure_trace, read_baseline, summarize,
)
from financial_analyst.rag import INSUFFICIENT_INFORMATION


LOSS = EvaluationCase(
    "loss", "koc", "Konsolide dönem zararı nedir?",
    ExpectedAmount(-6922, "milyon", (208,), ("Dönem kârı/zararı",)),
)
MISSING = EvaluationCase("missing", "koc", "2030 yılı hasılatı nedir?", None)


@pytest.mark.parametrize(
    "answer,page,row,expected",
    [
        ("−6.922 milyon TL.", 208, "Dönem kârı/(zararı) 685 809 34.628 (6.922)", "correct"),
        ("6.922 milyon TL.", 208, "Dönem kârı/(zararı) 685 809 34.628 (6.922)", "wrong_amount_or_unit"),
        ("−6.922 bin TL.", 208, "Dönem kârı/(zararı) 685 809 34.628 (6.922)", "wrong_amount_or_unit"),
        ("−6.922 milyon TL.", 208, "Dönem kârı/(zararı) 34.628\nBaşka satır (6.922)", "insufficient_evidence"),
        ("−6.922 milyon TL.", 232, "Dönem kârı/(zararı) 34.628 (6.922)", "insufficient_evidence"),
    ],
)
def test_score_distinguishes_sign_scale_and_relevant_source(answer, page, row, expected):
    assert assess_answer(LOSS, {"answer": answer, "sources": [{"page_number": page, "excerpt": row}]})[0] == expected


def test_matched_and_false_refusal_are_distinct():
    refusal = {"answer": INSUFFICIENT_INFORMATION, "sources": []}
    assert assess_answer(LOSS, refusal)[0] == "false_refusal"
    assert assess_answer(MISSING, refusal)[0] == "correct_refusal"
    assert assess_answer(MISSING, {"answer": "Gelir 7 milyon TL.", "sources": []})[0] == "unsupported_answer"


def test_diagnose_identifies_search_and_selection_misses():
    retrieval = {"node": "retrieve_sources", "source_pages": [209]}
    selection = {"node": "select_source", "source_pages": [209]}
    trace = {"steps": [retrieval, selection]}
    assert diagnose(LOSS, "false_refusal", trace) == "retrieve_sources"
    retrieval["source_pages"].append(208)
    assert diagnose(LOSS, "false_refusal", trace) == "select_source"
    selection["source_pages"] = [208]
    assert diagnose(LOSS, "false_refusal", trace) == "answer_or_evidence"


def test_summary_uses_correct_denominators_and_excludes_request_errors_from_latency():
    rows = [
        CaseResult("a", "koc", True, "correct", "", 100),
        CaseResult("b", "koc", True, "false_refusal", "", 200),
        CaseResult("c", "koc", True, "request_error", "", 5000),
        CaseResult("d", "koc", False, "unsupported_answer", "", 400),
        CaseResult("e", "koc", False, "correct_refusal", "", 500),
    ]
    summary = summarize(rows)
    assert summary["grounded_accuracy"] == 1 / 3
    assert summary["false_refusal_rate"] == 1 / 3
    assert summary["unsupported_answer_rate"] == 1 / 2
    assert summary["latency_samples"] == 4
    assert summary["p50_ms"] == 300
    assert summary["p95_ms"] == 500


def test_trace_counts_verified_table_only_when_it_answers_and_measures_rag_pages():
    table = {"node": "verified_table_answer", "status": "ok", "source_pages": [208]}
    direct = measure_trace(LOSS, {"steps": [table], "outcome": "answered", "model_call_count": 0})
    assert direct.route == "verified_table"
    assert direct.expected_page_retrieved is None

    table["source_pages"] = []
    search = {"node": "retrieve_sources", "status": "ok", "source_pages": [209, 208]}
    selection = {"node": "select_source", "status": "ok", "source_pages": [209]}
    fallback = measure_trace(LOSS, {
        "steps": [table, search, selection], "outcome": "insufficient_information", "model_call_count": 3,
    })
    assert fallback.route == "rag"
    assert fallback.expected_page_retrieved is True
    assert fallback.expected_page_selected is False
    selection["status"] = "error"
    failed = measure_trace(LOSS, {"steps": [search, selection], "outcome": "error", "model_call_count": 2})
    assert failed.expected_page_selected is None
    missing = measure_trace(MISSING, {"steps": [search], "outcome": "insufficient_information",
                                      "model_call_count": 1})
    assert missing.expected_page_retrieved is None

    rows = [
        CaseResult("a", "koc", True, "correct", "", 10, trace=direct),
        CaseResult("b", "koc", True, "false_refusal", "", 200, diagnosis="select_source", trace=fallback),
        CaseResult("c", "koc", True, "request_error", "", 500, trace=failed),
        CaseResult("d", "koc", False, "correct_refusal", "", 55),
    ]
    workflow = summarize(rows)["workflow"]
    assert workflow["traced_cases"] == 3
    assert workflow["routes"]["verified_table"]["model_calls"] == 0
    assert workflow["routes"]["rag"]["model_calls"] == 5
    assert workflow["routes"]["rag"]["p50_ms"] == 200
    assert workflow["expected_pages"] == {
        "retrieved": {"hits": 2, "observations": 2},
        "selected": {"hits": 0, "observations": 1},
    }
    assert workflow["diagnoses"] == {"select_source": 1}


def legacy_baseline():
    return {
        "dataset_version": 1,
        "documents": {"koc": {"document_id": "original"}},
        "results": [
            {"case_id": "loss", "report": "koc", "answerable": True,
             "outcome": "wrong_amount_or_unit", "elapsed_ms": 14000},
            {"case_id": "missing", "report": "koc", "answerable": False,
             "outcome": "correct_refusal", "elapsed_ms": 20000},
        ],
    }


def test_compare_accepts_previous_report_format_and_pairs_latency_without_request_errors():
    before = read_baseline(legacy_baseline(), 1, [LOSS, MISSING], {"koc": "original"})
    current = [
        CaseResult("missing", "koc", False, "request_error", "", 50000),
        CaseResult("loss", "koc", True, "correct", "", 20),
    ]
    comparison = compare_runs(before, current)
    assert comparison["grounded_accuracy"] == {"before": 0, "after": 1}
    assert comparison["improved"] == comparison["regressed"] == 1
    assert comparison["paired_latency"] == {
        "before": {"latency_samples": 1, "p50_ms": 14000, "p95_ms": 14000},
        "after": {"latency_samples": 1, "p50_ms": 20, "p95_ms": 20},
    }
    assert comparison["changed_outcomes"][1] == {
        "case_id": "loss", "before": "wrong_amount_or_unit", "after": "correct",
    }


@pytest.mark.parametrize(
    "version,cases,document_id,error",
    [
        (2, [LOSS, MISSING], "original", "sürümleri farklı"),
        (1, [LOSS, MISSING], "different", "belge kimliklerini kullan"),
        (1, [LOSS], "original", "aynı soruları seç"),
    ],
)
def test_compare_rejects_incompatible_baselines(version, cases, document_id, error):
    with pytest.raises(ValueError, match=error):
        read_baseline(legacy_baseline(), version, cases, {"koc": document_id})
