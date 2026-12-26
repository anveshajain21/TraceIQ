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
    """Update state with validated classifications, contradictions, and revised hypotheses.

    Strictly ignores any evidence_id not present in state.collected_evidence to prevent
    hallucinated citations. Returns a list of newly contradicted hypothesis IDs.
    """
    evidence_map = state.evidence_by_id()
    hyp_map = {h.hypothesis_id: h for h in state.hypotheses}
    contradicted_now: list[str] = []

    for item in evaluation.classifications:
        if item.evidence_id not in evidence_map or item.evidence_id not in new_evidence_ids:
            continue
        ev = evidence_map[item.evidence_id]
        classified = ClassifiedEvidence(
            evidence_id=ev.evidence_id,
            source_type=ev.source_type,
            source_ref=ev.source_ref,
            summary=ev.summary,
            severity=ev.severity,
            stance=item.stance,
            related_hypothesis_id=(
                item.related_hypothesis_id if item.related_hypothesis_id in hyp_map else None
            ),
            note=item.note,
        )
        if item.stance == "SUPPORTING":
            state.supporting_evidence.append(classified)
            if classified.related_hypothesis_id:
                target = hyp_map[classified.related_hypothesis_id]
                if ev.evidence_id not in target.supporting_evidence_ids:
                    target.supporting_evidence_ids.append(ev.evidence_id)
        elif item.stance == "CONTRADICTING":
            state.contradicting_evidence.append(classified)
            if classified.related_hypothesis_id:
                target = hyp_map[classified.related_hypothesis_id]
                if ev.evidence_id not in target.contradicting_evidence_ids:
                    target.contradicting_evidence_ids.append(ev.evidence_id)
        else:
            state.neutral_evidence.append(classified)

    for update in evaluation.hypothesis_updates:
        target = hyp_map.get(update.hypothesis_id)
        if target is None:
            continue
        previous_status: HypothesisStatus = target.status
        target.status = update.status
        if update.revision_note:
            target.revision_note = update.revision_note
        if update.status == "CONTRADICTED" and previous_status != "CONTRADICTED":
            contradicted_now.append(target.hypothesis_id)

    for revised in evaluation.revised_hypotheses:
        if revised.hypothesis_id in hyp_map:
            # Never overwrite an already contradicted hypothesis; assign a fresh ID.
            existing = hyp_map[revised.hypothesis_id]
            if existing.status == "CONTRADICTED":
                fresh_id = f"H{len(state.hypotheses) + 1}"
            else:
                continue
        else:
            fresh_id = revised.hypothesis_id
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

    if evaluation.unresolved_questions:
        existing_q = set(state.unresolved_questions)
        for q in evaluation.unresolved_questions:
            cleaned = q.strip()
            if cleaned and cleaned not in existing_q:
                state.unresolved_questions.append(cleaned)
                existing_q.add(cleaned)

    return contradicted_now
