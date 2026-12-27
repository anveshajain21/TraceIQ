
from agent.hypotheses import (
    EvaluationOutput,
    EvidenceClassificationDraft,
    HypothesisDraft,
    HypothesisUpdateDraft,
    apply_evidence_evaluation,
)
from agent.state import Hypothesis, InvestigationState
from tools.base import EvidenceItem


def make_state():
    return InvestigationState(
        incident_id="M6-TEST",
        incident_description="An API request fails.",
        hypotheses=[
            Hypothesis(
                hypothesis_id="H1",
                title="Database failure",
                rationale="The database may be unavailable.",
            ),
            Hypothesis(
                hypothesis_id="H2",
                title="Configuration failure",
                rationale="A setting may be incorrect.",
            ),
        ],
        collected_evidence=[
            EvidenceItem(
                evidence_id="E1",
                source_type="log",
                source_ref="app.log:10",
                summary="Database connection refused.",
                severity="ERROR",
            ),
            EvidenceItem(
                evidence_id="E2",
                source_type="api",
                source_ref="api://response/500",
                summary="API returned HTTP 500.",
                severity="ERROR",
            ),
        ],
    )


def test_insufficient_evidence_is_stored_separately():
    state = make_state()

    evaluation = EvaluationOutput(
        classifications=[
            EvidenceClassificationDraft(
                evidence_id="E1",
                stance="INSUFFICIENT",
            )
        ]
    )

    apply_evidence_evaluation(state, evaluation, {"E1"}, 1)

    assert len(state.insufficient_evidence) == 1
    assert not state.neutral_evidence
    assert not state.supporting_evidence


def test_neutral_evidence_is_stored_separately():
    state = make_state()

    evaluation = EvaluationOutput(
        classifications=[
            EvidenceClassificationDraft(
                evidence_id="E1",
                stance="NEUTRAL",
            )
        ]
    )

    apply_evidence_evaluation(state, evaluation, {"E1"}, 1)

    assert len(state.neutral_evidence) == 1
    assert not state.insufficient_evidence


def test_unknown_evidence_and_old_evidence_are_ignored():
    state = make_state()

    evaluation = EvaluationOutput(
        classifications=[
            EvidenceClassificationDraft(
                evidence_id="UNKNOWN",
                stance="SUPPORTING",
                related_hypothesis_id="H1",
            ),
            EvidenceClassificationDraft(
                evidence_id="E1",
                stance="SUPPORTING",
                related_hypothesis_id="H1",
            ),
        ]
    )

    apply_evidence_evaluation(state, evaluation, {"E2"}, 1)

    assert not state.supporting_evidence


def test_duplicate_classification_is_ignored():
    state = make_state()

    evaluation = EvaluationOutput(
        classifications=[
            EvidenceClassificationDraft(
                evidence_id="E1",
                stance="SUPPORTING",
                related_hypothesis_id="H1",
            ),
            EvidenceClassificationDraft(
                evidence_id="E1",
                stance="CONTRADICTING",
                related_hypothesis_id="H1",
            ),
        ]
    )

    apply_evidence_evaluation(state, evaluation, {"E1"}, 1)

    assert len(state.supporting_evidence) == 1
    assert not state.contradicting_evidence


def test_invalid_hypothesis_reference_is_not_attached():
    state = make_state()

    evaluation = EvaluationOutput(
        classifications=[
            EvidenceClassificationDraft(
                evidence_id="E1",
                stance="SUPPORTING",
                related_hypothesis_id="UNKNOWN",
            )
        ]
    )

    apply_evidence_evaluation(state, evaluation, {"E1"}, 1)

    assert state.supporting_evidence[0].related_hypothesis_id is None
    assert not state.hypotheses[0].supporting_evidence


def test_hypothesis_cannot_be_supported_without_supporting_evidence():
    state = make_state()

    evaluation = EvaluationOutput(
        hypothesis_updates=[
            HypothesisUpdateDraft(
                hypothesis_id="H1",
                status="SUPPORTED",
            )
        ]
    )

    apply_evidence_evaluation(state, evaluation, {"E1"}, 1)

    assert state.hypotheses[0].status == "ACTIVE"


def test_hypothesis_cannot_be_contradicted_without_contradicting_evidence():
    state = make_state()

    evaluation = EvaluationOutput(
        hypothesis_updates=[
            HypothesisUpdateDraft(
                hypothesis_id="H1",
                status="CONTRADICTED",
            )
        ]
    )

    result = apply_evidence_evaluation(state, evaluation, {"E1"}, 1)

    assert state.hypotheses[0].status == "ACTIVE"
    assert result == []


def test_valid_contradiction_is_recorded():
    state = make_state()

    evaluation = EvaluationOutput(
        classifications=[
            EvidenceClassificationDraft(
                evidence_id="E1",
                stance="CONTRADICTING",
                related_hypothesis_id="H1",
            )
        ],
        hypothesis_updates=[
            HypothesisUpdateDraft(
                hypothesis_id="H1",
                status="CONTRADICTED",
            )
        ],
    )

    result = apply_evidence_evaluation(state, evaluation, {"E1"}, 1)

    assert result == ["H1"]
    assert state.hypotheses[0].status == "CONTRADICTED"
    assert any(
    item.evidence_id == "E1"
    for item in state.hypotheses[0].contradicting_evidence
)


def test_revised_hypothesis_gets_a_unique_id():
    state = make_state()

    evaluation = EvaluationOutput(
        revised_hypotheses=[
            HypothesisDraft(
                hypothesis_id="H3",
                title="Revised database theory",
                rationale="A different database issue may explain the failure.",
            )
        ]
    )

    apply_evidence_evaluation(state, evaluation, set(), 1)

    assert len(state.hypotheses) == 3
    assert state.hypotheses[-1].hypothesis_id not in {"H1", "H2"}
    assert state.hypotheses[-1].status == "REVISED"


def test_duplicate_unresolved_questions_are_removed():
    state = make_state()
    state.unresolved_questions = ["Is the database available?"]

    evaluation = EvaluationOutput(
        unresolved_questions=[
            "Is the database available?",
            "  Is the database available?  ",
            "Check the database connection.",
        ]
    )

    apply_evidence_evaluation(state, evaluation, set(), 1)

    assert state.unresolved_questions == [
        "Is the database available?",
        "Check the database connection.",
    ]
