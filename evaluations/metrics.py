
"""Scoring utilities for TraceIQ's isolated benchmark."""

from typing import Any

SOURCE_MAP = {
    "logs": "log",
    "api": "api",
    "sql": "sql",
    "config": "config",
}


def score_investigation(
    state: Any,
    ground_truth: dict[str, Any],
) -> dict[str, Any]:
    """Score a completed investigation against isolated ground truth."""

    diagnosis = state.final_diagnosis

    actual_status = (
        diagnosis.finding_status if diagnosis is not None else "FAILED"
    )
    expected_status = ground_truth["expected_status"]

    expected_sources = {
        SOURCE_MAP[source]
        for source in ground_truth.get("expected_evidence_sources", [])
        if source in SOURCE_MAP
    }

    observed_sources = {
        evidence.source_type
        for evidence in state.collected_evidence
    }

    covered_sources = expected_sources & observed_sources

    source_recall = (
        len(covered_sources) / len(expected_sources)
        if expected_sources
        else 1.0
    )

    return {
        "incident_id": state.incident_id,
        "expected_status": expected_status,
        "actual_status": actual_status,
        "status_correct": actual_status == expected_status,
        "expected_evidence_sources": sorted(expected_sources),
        "observed_evidence_sources": sorted(observed_sources),
        "covered_evidence_sources": sorted(covered_sources),
        "evidence_source_recall": round(source_recall, 3),
        "evidence_count": len(state.collected_evidence),
        "tool_calls": len(state.investigation_actions),
        "iterations": state.iteration_count,
        "confidence": (
            diagnosis.confidence_level if diagnosis is not None else "NONE"
        ),
        "fix_validated": (
            diagnosis.fix_validated if diagnosis is not None else False
        ),
        "root_cause_output": (
            diagnosis.most_likely_cause if diagnosis is not None else ""
        ),
        "root_cause_review": "REQUIRES_MANUAL_REVIEW",
        "contradiction_review": "REQUIRES_MANUAL_REVIEW",
    }


def aggregate_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Calculate aggregate benchmark metrics."""

    total = len(results)

    if not total:
        return {"incident_count": 0}

    correct = sum(item["status_correct"] for item in results)

    inconclusive_cases = [
        item for item in results
        if item["expected_status"] == "INCONCLUSIVE"
    ]

    inconclusive_correct = sum(
        item["status_correct"] for item in inconclusive_cases
    )

    return {
        "incident_count": total,
        "status_accuracy": round(correct / total, 3),
        "correct_statuses": correct,
        "average_evidence_source_recall": round(
            sum(item["evidence_source_recall"] for item in results) / total,
            3,
        ),
        "average_tool_calls": round(
            sum(item["tool_calls"] for item in results) / total, 2
        ),
        "average_iterations": round(
            sum(item["iterations"] for item in results) / total, 2
        ),
        "inconclusive_cases": len(inconclusive_cases),
        "inconclusive_accuracy": (
            round(inconclusive_correct / len(inconclusive_cases), 3)
            if inconclusive_cases else None
        ),
    }
