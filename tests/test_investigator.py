"""Tests for TraceIQ's bounded investigation orchestration."""

from collections import deque

import pytest

from agent.hypotheses import (
    DiagnosisOutput,
    EvaluationOutput,
    EvidenceClassificationDraft,
    HypothesisDraft,
    HypothesisUpdateDraft,
    IntakeOutput,
    NextActionOutput,
)
from agent.investigator import TraceIQInvestigator
from agent.llm_client import LLMClientError
from tools.base import EvidenceItem, ToolResult
from agent.evidence import build_fallback_diagnosis
from agent.state import ClassifiedEvidence, Hypothesis, InvestigationState


class FakeLLM:
    """Return predetermined structured responses without calling Ollama."""

    def __init__(self, responses):
        self.responses = deque(responses)
        self.calls = []

    def generate_structured(self, **kwargs):
        self.calls.append(kwargs)
        if not self.responses:
            raise AssertionError("Unexpected LLM call: no responses remain.")

        response = self.responses.popleft()
        if isinstance(response, Exception):
            raise response
        return response


def make_intake():
    return IntakeOutput(
        decomposed_questions=["Which component is failing?"],
        hypotheses=[
            HypothesisDraft(
                hypothesis_id="H1",
                title="Database connection failure",
                rationale="The application may be unable to access its database.",
            ),
            HypothesisDraft(
                hypothesis_id="H2",
                title="Application configuration failure",
                rationale="A runtime setting may be incorrect.",
            ),
        ],
    )


def make_diagnosis():
    return DiagnosisOutput(
        most_likely_cause="Insufficient evidence to establish the root cause.",
        finding_status="INCONCLUSIVE",
        supporting_evidence_ids=[],
        contradicting_evidence_ids=[],
        remaining_uncertainty="More investigation is required.",
    )


def make_evidence():
    return EvidenceItem(
        evidence_id="E1",
        source_type="log",
        source_ref="sample_app.log:line-10",
        summary="A database connection error was observed.",
        severity="ERROR",
    )


def make_tool_result(*, include_evidence=True):
    return ToolResult(
        tool_name="log_analyzer",
        execution_status="ok",
        summary="Log analysis completed.",
        evidence=[make_evidence()] if include_evidence else [],
    )


def make_investigator(responses, max_iterations=6):
    client = FakeLLM(responses)
    investigator = TraceIQInvestigator(
        llm_client=client,
        max_iterations=max_iterations,
    )
    return investigator, client


def test_intake_and_stop_without_evidence():
    investigator, client = make_investigator(
        [
            make_intake(),
            NextActionOutput(decision="STOP", reason="No further investigation planned."),
        ]
    )

    state = investigator.investigate(
        incident_id="TEST-001",
        incident_description="The application is responding slowly.",
    )

    assert len(state.hypotheses) == 2
    assert state.decomposed_questions
    assert state.investigation_status == "INCONCLUSIVE"
    assert state.final_diagnosis is not None
    assert state.final_diagnosis.finding_status == "INCONCLUSIVE"
    assert not state.collected_evidence
    assert len(client.calls) == 2


def test_tool_execution_and_evidence_collection(monkeypatch):
    investigator, _ = make_investigator(
        [
            make_intake(),
            NextActionOutput(
                decision="CALL_TOOL",
                tool_name="log_analyzer",
                arguments={"incident_id": "TEST-002"},
            ),
            EvaluationOutput(
                classifications=[
                    EvidenceClassificationDraft(
                        evidence_id="S1-E1",
                        stance="SUPPORTING",
                        related_hypothesis_id="H1",
                        note="The log contains a database connection error.",
                    )
                ],
                hypothesis_updates=[
                    HypothesisUpdateDraft(
                        hypothesis_id="H1",
                        status="SUPPORTED",
                    )
                ],
                summary="Evidence supports the database failure hypothesis.",
            ),
            NextActionOutput(decision="STOP", reason="Evidence collected."),
            make_diagnosis(),
        ]
    )

    monkeypatch.setattr(
        investigator,
        "_execute_tool",
        lambda tool_name, arguments: make_tool_result(),
    )

    state = investigator.investigate(
        incident_id="TEST-002",
        incident_description="Database errors are appearing in the application.",
    )

    assert len(state.investigation_actions) == 1
    assert state.investigation_actions[0].tool_name == "log_analyzer"
    assert len(state.collected_evidence) == 1
    assert state.collected_evidence[0].evidence_id == "S1-E1"
    assert len(state.supporting_evidence) == 1
    assert state.hypotheses[0].status == "SUPPORTED"
    assert state.final_diagnosis is not None


def test_contradicted_hypothesis_creates_revision(monkeypatch):
    investigator, _ = make_investigator(
        [
            make_intake(),
            NextActionOutput(
                decision="CALL_TOOL",
                tool_name="log_analyzer",
                arguments={"incident_id": "TEST-003"},
            ),
            EvaluationOutput(
                classifications=[
                    EvidenceClassificationDraft(
                        evidence_id="S1-E1",
                        stance="CONTRADICTING",
                        related_hypothesis_id="H1",
                        note="The evidence contradicts the database failure theory.",
                    )
                ],
                hypothesis_updates=[
                    HypothesisUpdateDraft(
                        hypothesis_id="H1",
                        status="CONTRADICTED",
                        revision_note="The database appears healthy.",
                    )
                ],
                revised_hypotheses=[
                    HypothesisDraft(
                        hypothesis_id="H3",
                        title="Application configuration issue",
                        rationale="The evidence suggests a configuration problem instead.",
                    )
                ],
                summary="The original hypothesis was contradicted.",
            ),
            NextActionOutput(decision="STOP", reason="Investigation stopped."),
            make_diagnosis(),
        ]
    )

    monkeypatch.setattr(
        investigator,
        "_execute_tool",
        lambda tool_name, arguments: make_tool_result(),
    )

    state = investigator.investigate(
        incident_id="TEST-003",
        incident_description="The service reports intermittent database failures.",
    )

    original = next(h for h in state.hypotheses if h.hypothesis_id == "H1")
    revised = next(h for h in state.hypotheses if h.title == "Application configuration issue")

    assert original.status == "CONTRADICTED"
    assert revised.status == "REVISED"
    assert revised.hypothesis_id != original.hypothesis_id
    assert any(event.stage == "SELF_CORRECTION" for event in state.investigation_trace)


def test_duplicate_tool_calls_are_blocked(monkeypatch):
    investigator, _ = make_investigator(
        [
            make_intake(),
            NextActionOutput(
                decision="CALL_TOOL",
                tool_name="log_analyzer",
                arguments={"incident_id": "TEST-004"},
            ),
            NextActionOutput(
                decision="CALL_TOOL",
                tool_name="log_analyzer",
                arguments={"incident_id": "TEST-004"},
            ),
            NextActionOutput(
                decision="CALL_TOOL",
                tool_name="log_analyzer",
                arguments={"incident_id": "TEST-004"},
            ),
        ],
        max_iterations=5,
    )

    executed = []

    def no_evidence_tool(tool_name, arguments):
        executed.append((tool_name, arguments))
        return make_tool_result(include_evidence=False)

    monkeypatch.setattr(investigator, "_execute_tool", no_evidence_tool)

    state = investigator.investigate(
        incident_id="TEST-004",
        incident_description="The application is unavailable.",
    )

    assert len(executed) == 1
    assert len(state.investigation_actions) == 1
    assert any(event.stage == "DUPLICATE_GUARD" for event in state.investigation_trace)
    assert state.investigation_status == "INCONCLUSIVE"


def test_maximum_iteration_limit_is_enforced(monkeypatch):
    investigator, _ = make_investigator(
        [
            make_intake(),
            NextActionOutput(
                decision="CALL_TOOL",
                tool_name="log_analyzer",
                arguments={"keyword": "database"},
            ),
            NextActionOutput(
                decision="CALL_TOOL",
                tool_name="log_analyzer",
                arguments={"keyword": "timeout"},
            ),
        ],
        max_iterations=2,
    )

    monkeypatch.setattr(
        investigator,
        "_execute_tool",
        lambda tool_name, arguments: make_tool_result(include_evidence=False),
    )

    state = investigator.investigate(
        incident_id="TEST-005",
        incident_description="The service is experiencing errors.",
    )

    assert state.iteration_count == 2
    assert len(state.investigation_actions) == 2
    assert state.investigation_status == "INCONCLUSIVE"


def test_llm_intake_failure_is_handled():
    investigator, _ = make_investigator(
        [LLMClientError("Ollama is unavailable.")]
    )

    state = investigator.investigate(
        incident_id="TEST-006",
        incident_description="The application is not responding.",
    )

    assert state.investigation_status == "FAILED"
    assert state.final_diagnosis is not None
    assert state.final_diagnosis.finding_status == "INCONCLUSIVE"
    assert "Ollama is unavailable" in state.final_diagnosis.remaining_uncertainty
    assert not state.collected_evidence


def test_unapproved_tool_is_blocked():
    investigator, _ = make_investigator([])

    result = investigator._execute_tool(
        "arbitrary_shell",
        {"command": "whoami"},
    )

    assert result.execution_status == "blocked"
    assert result.errors
    assert "not permitted" in result.summary

def test_fallback_diagnosis_uses_supported_hypothesis():
    evidence = make_evidence()

    state = InvestigationState(
        incident_id="TEST-FALLBACK-001",
        incident_description="Order creation returns HTTP 500.",
        hypotheses=[
            Hypothesis(
                hypothesis_id="H1",
                title="Invalid quantity conversion",
                rationale="The API converts malformed quantity input without validation.",
                status="SUPPORTED",
            )
        ],
        collected_evidence=[evidence],
        supporting_evidence=[
            ClassifiedEvidence(
                evidence_id="E1",
                source_type="log",
                source_ref=evidence.source_ref,
                summary=evidence.summary,
                severity="ERROR",
                stance="SUPPORTING",
                related_hypothesis_id="H1",
            )
        ],
    )

    diagnosis = build_fallback_diagnosis(state)

    assert diagnosis.finding_status == "LIKELY"
    assert diagnosis.confidence_level == "MEDIUM"
    assert diagnosis.fix_validated is False
    assert evidence.source_ref in diagnosis.supporting_evidence_refs
    assert "Invalid quantity conversion" in diagnosis.most_likely_cause


def test_fallback_diagnosis_remains_inconclusive_without_support():
    state = InvestigationState(
        incident_id="TEST-FALLBACK-002",
        incident_description="Dashboard appears slow.",
    )

    diagnosis = build_fallback_diagnosis(state)

    assert diagnosis.finding_status == "INCONCLUSIVE"
    assert diagnosis.confidence_level == "NONE"
    assert diagnosis.fix_validated is False

def test_planner_context_includes_self_correction_evidence():
    investigator, _ = make_investigator([])

    state = InvestigationState(
        incident_id="TEST-M7",
        incident_description="The application reports database failures.",
        max_iterations=5,
        hypotheses=[
            Hypothesis(
                hypothesis_id="H1",
                title="Database connection failure",
                rationale="The database may be unavailable.",
                status="CONTRADICTED",
                revision_note="Database health checks succeeded.",
            ),
            Hypothesis(
                hypothesis_id="H2",
                title="Configuration failure",
                rationale="A runtime setting may be incorrect.",
                status="REVISED",
                revision_note="Investigate configuration instead.",
            ),
        ],
        contradicting_evidence=[
            ClassifiedEvidence(
                evidence_id="E1",
                source_type="sql",
                source_ref="database.health_ping",
                summary="Database health check returned ok=1.",
                severity="INFO",
                stance="CONTRADICTING",
                related_hypothesis_id="H1",
                note="Database is operational.",
            )
        ],
    )

    context = investigator._build_planner_context(state, set())
    import json
    payload = json.loads(context)

    assert payload["hypotheses"][0]["status"] == "CONTRADICTED"
    assert payload["hypotheses"][1]["status"] == "REVISED"
    assert payload["active_hypotheses"][0]["hypothesis_id"] == "H2"

    contradiction = payload["evidence_evaluation"]["contradicting"][0]
    assert contradiction["evidence_id"] == "E1"
    assert contradiction["related_hypothesis_id"] == "H1"
    assert "health check" in contradiction["summary"]

def test_deterministic_planner_fallback_after_llm_timeout(monkeypatch):
    investigator, client = make_investigator(
        [
            make_intake(),
            LLMClientError("Planner timed out."),
            EvaluationOutput(
                classifications=[
                    EvidenceClassificationDraft(
                        evidence_id="S1-E1",
                        stance="SUPPORTING",
                        related_hypothesis_id="H1",
                        note="The log contains relevant failure evidence.",
                    )
                ],
                hypothesis_updates=[
                    HypothesisUpdateDraft(
                        hypothesis_id="H1",
                        status="SUPPORTED",
                    )
                ],
                summary="Evidence supports the hypothesis.",
            ),
            make_diagnosis(),
        ]
    )

    monkeypatch.setattr(
        investigator,
        "_execute_tool",
        lambda tool_name, arguments: make_tool_result(),
    )

    state = investigator.investigate(
        incident_id="TEST-FALLBACK-PLANNER",
        incident_description="Order creation returns HTTP 500 due to malformed quantity.",
        incident_context={
            "title": "Malformed quantity causes HTTP 500",
            "reproduction_steps": [
                "POST /api/orders with quantity='two'"
            ],
        },
    )

    assert len(state.investigation_actions) == 1
    assert state.investigation_actions[0].tool_name == "log_analyzer"
    assert any(
        event.stage == "FALLBACK_PLANNER"
        for event in state.investigation_trace
    )
    assert any(
        "deterministic fallback planning activated" in question
        for question in state.unresolved_questions
    )
    assert len(client.calls) == 4

def test_fallback_confirms_correlated_api_and_log_evidence():
    api_evidence = EvidenceItem(
        evidence_id="API-1",
        source_type="api",
        source_ref="POST /api/orders",
        summary="HTTP 500",
        severity="ERROR",
        excerpt={
            "method": "POST",
            "path": "/api/orders",
            "status_code": 500,
            "request_body": {"quantity": "two"},
        },
    )

    log_evidence = EvidenceItem(
        evidence_id="LOG-1",
        source_type="log",
        source_ref="sample_app.log:line-20",
        summary="Unhandled ValueError: invalid literal for int() with base 10: 'two'",
        severity="ERROR",
        excerpt={
            "method": "POST",
            "path": "/api/orders",
            "status_code": 500,
            "error_type": "ValueError",
            "message": "Unhandled ValueError: invalid literal for int() with base 10: 'two'",
        },
    )

    state = InvestigationState(
        incident_id="TEST-INC-001",
        incident_description="Malformed quantity causes HTTP 500.",
        hypotheses=[
            Hypothesis(
                hypothesis_id="H1",
                title="Missing quantity validation",
                rationale="A non-numeric quantity reaches integer conversion.",
                status="SUPPORTED",
            )
        ],
        collected_evidence=[api_evidence, log_evidence],
        supporting_evidence=[
            ClassifiedEvidence(
                evidence_id="API-1",
                source_type="api",
                source_ref=api_evidence.source_ref,
                summary=api_evidence.summary,
                severity="ERROR",
                stance="SUPPORTING",
                related_hypothesis_id="H1",
            ),
            ClassifiedEvidence(
                evidence_id="LOG-1",
                source_type="log",
                source_ref=log_evidence.source_ref,
                summary=log_evidence.summary,
                severity="ERROR",
                stance="SUPPORTING",
                related_hypothesis_id="H1",
            ),
        ],
    )

    diagnosis = build_fallback_diagnosis(state)

    assert diagnosis.finding_status == "CONFIRMED"
    assert diagnosis.confidence_level == "HIGH"
    assert diagnosis.fix_validated is False
    assert "ValueError" in diagnosis.most_likely_cause