
from agent.state import FinalDiagnosis, InvestigationState
from evaluations.metrics import aggregate_results, score_investigation


def make_state(status="CONFIRMED"):
    state = InvestigationState(
        incident_id="INC-001",
        incident_description="Test incident",
    )

    state.final_diagnosis = FinalDiagnosis(
        most_likely_cause="Test root cause",
        finding_status=status,
        confidence_level="HIGH",
        confidence_basis="Test evidence",
    )

    return state


def test_correct_status_is_scored():
    state = make_state("CONFIRMED")

    ground_truth = {
        "expected_status": "CONFIRMED",
        "expected_evidence_sources": ["logs", "api"],
    }

    result = score_investigation(state, ground_truth)

    assert result["status_correct"] is True
    assert result["actual_status"] == "CONFIRMED"
    assert result["evidence_source_recall"] == 0.0


def test_inconclusive_status_is_scored_correctly():
    state = make_state("INCONCLUSIVE")

    ground_truth = {
        "expected_status": "INCONCLUSIVE",
        "expected_evidence_sources": ["logs", "api", "config"],
    }

    result = score_investigation(state, ground_truth)

    assert result["status_correct"] is True
    assert result["actual_status"] == "INCONCLUSIVE"


def test_incorrect_status_is_detected():
    state = make_state("LIKELY")

    ground_truth = {
        "expected_status": "CONFIRMED",
        "expected_evidence_sources": ["logs"],
    }

    result = score_investigation(state, ground_truth)

    assert result["status_correct"] is False


def test_aggregate_metrics():
    results = [
        {
            "status_correct": True,
            "expected_status": "CONFIRMED",
            "evidence_source_recall": 1.0,
            "tool_calls": 3,
            "iterations": 3,
        },
        {
            "status_correct": True,
            "expected_status": "INCONCLUSIVE",
            "evidence_source_recall": 0.5,
            "tool_calls": 2,
            "iterations": 2,
        },
    ]

    aggregate = aggregate_results(results)

    assert aggregate["incident_count"] == 2
    assert aggregate["status_accuracy"] == 1.0
    assert aggregate["inconclusive_accuracy"] == 1.0
    assert aggregate["average_tool_calls"] == 2.5
    assert aggregate["average_iterations"] == 2.5
