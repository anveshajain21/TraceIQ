"""Pydantic schemas for LLM planning/evaluation steps and hypothesis revision helpers."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from agent.state import (
    ClassifiedEvidence,
    EvidenceStance,
    Hypothesis,
    HypothesisStatus,
    InvestigationState,
)


class HypothesisDraft(BaseModel):
    hypothesis_id: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    rationale: str = Field(..., min_length=1)


class IntakeOutput(BaseModel):
    decomposed_questions: list[str] = Field(default_factory=list)
    hypotheses: list[HypothesisDraft] = Field(..., min_length=1)


class NextActionOutput(BaseModel):
    decision: Literal["CALL_TOOL", "STOP"]
    tool_name: Literal[
        "log_analyzer",
        "api_inspector",
        "sql_inspector",
        "config_inspector",
        "validator",
    ] | None = None
    arguments: dict[str, Any] = Field(default_factory=dict)
    reason: str = ""


class EvidenceClassificationDraft(BaseModel):
    evidence_id: str
    stance: EvidenceStance
    related_hypothesis_id: str | None = None
    note: str = ""


class HypothesisUpdateDraft(BaseModel):
    hypothesis_id: str
    status: Literal["ACTIVE", "SUPPORTED", "CONTRADICTED", "INCONCLUSIVE"]
    revision_note: str | None = None


class EvaluationOutput(BaseModel):
    classifications: list[EvidenceClassificationDraft] = Field(default_factory=list)
    hypothesis_updates: list[HypothesisUpdateDraft] = Field(default_factory=list)
    revised_hypotheses: list[HypothesisDraft] = Field(default_factory=list)
    unresolved_questions: list[str] = Field(default_factory=list)
    summary: str = ""


class DiagnosisOutput(BaseModel):
    most_likely_cause: str = Field(..., min_length=1)
    finding_status: Literal["CONFIRMED", "LIKELY", "INCONCLUSIVE"]
    supporting_evidence_ids: list[str] = Field(default_factory=list)
    contradicting_evidence_ids: list[str] = Field(default_factory=list)
    remaining_uncertainty: str = ""
    recommended_fix: str = ""
    recommended_next_action: str = ""



def apply_evidence_evaluation(
    state: InvestigationState,
    evaluation: EvaluationOutput,
    new_evidence_ids: set[str],
    step_number: int,
) -> list[str]:
    """Apply validated evidence classifications and hypothesis updates."""
    evidence_map = state.evidence_by_id()
    hyp_map = {h.hypothesis_id: h for h in state.hypotheses}
    contradicted_now: list[str] = []

    # Prevent evidence from being classified more than once.
    classified_ids = {
        item.evidence_id
        for collection in (
            state.supporting_evidence,
            state.contradicting_evidence,
            state.neutral_evidence,
            state.insufficient_evidence,
        )
        for item in collection
    }

    processed_ids: set[str] = set()

    for item in evaluation.classifications:
        evidence_id = item.evidence_id

        if evidence_id not in evidence_map:
            continue
        if evidence_id not in new_evidence_ids:
            continue
        if evidence_id in classified_ids or evidence_id in processed_ids:
            continue

        processed_ids.add(evidence_id)
        ev = evidence_map[evidence_id]

        related_id = item.related_hypothesis_id
        if related_id not in hyp_map:
            related_id = None

        classified = ClassifiedEvidence(
            evidence_id=ev.evidence_id,
            source_type=ev.source_type,
            source_ref=ev.source_ref,
            summary=ev.summary,
            severity=ev.severity,
            stance=item.stance,
            related_hypothesis_id=related_id,
            note=item.note,
        )

        if item.stance == "SUPPORTING":
            state.supporting_evidence.append(classified)

            if related_id:
                target = hyp_map[related_id]
                if not any(
                    e.evidence_id == evidence_id
                    for e in target.supporting_evidence
                ):
                    target.supporting_evidence.append(classified)

        elif item.stance == "CONTRADICTING":
            state.contradicting_evidence.append(classified)

            if related_id:
                target = hyp_map[related_id]
                if not any(
                    e.evidence_id == evidence_id
                    for e in target.contradicting_evidence
                ):
                    target.contradicting_evidence.append(classified)

        elif item.stance == "NEUTRAL":
            state.neutral_evidence.append(classified)

        elif item.stance == "INSUFFICIENT":
            state.insufficient_evidence.append(classified)

    # Apply no more than one update per hypothesis.
    updated_hypotheses: set[str] = set()

    for update in evaluation.hypothesis_updates:
        target = hyp_map.get(update.hypothesis_id)

        if target is None or target.hypothesis_id in updated_hypotheses:
            continue

        updated_hypotheses.add(target.hypothesis_id)

        if update.status == "SUPPORTED" and not target.supporting_evidence:
            continue

        if update.status == "CONTRADICTED" and not target.contradicting_evidence:
            continue

        previous_status = target.status
        target.status = update.status

        if update.revision_note:
            target.revision_note = update.revision_note

        if update.status == "CONTRADICTED" and previous_status != "CONTRADICTED":
            contradicted_now.append(target.hypothesis_id)

    # Add revised hypotheses with collision-safe IDs.
    existing_ids = set(hyp_map)

    for revised in evaluation.revised_hypotheses:
        if revised.hypothesis_id in existing_ids:
            continue

        number = len(state.hypotheses) + 1
        fresh_id = f"H{number}"

        while fresh_id in existing_ids:
            number += 1
            fresh_id = f"H{number}"

        new_hyp = Hypothesis(
            hypothesis_id=fresh_id,
            title=revised.title,
            rationale=revised.rationale,
            status="REVISED",
            revision_note="Proposed after evaluating new evidence.",
            created_at_step=step_number,
        )

        state.hypotheses.append(new_hyp)
        hyp_map[fresh_id] = new_hyp
        existing_ids.add(fresh_id)

    # Deduplicate unresolved questions.
    existing_questions = set(state.unresolved_questions)

    for question in evaluation.unresolved_questions:
        cleaned = question.strip()

        if cleaned and cleaned not in existing_questions:
            state.unresolved_questions.append(cleaned)
            existing_questions.add(cleaned)

    return contradicted_now
