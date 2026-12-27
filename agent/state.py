"""Typed Pydantic state models for the TraceIQ investigation state machine."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

from tools.base import EvidenceItem, SeverityLevel, SourceType, ToolResult

InvestigationStatus = Literal["IN_PROGRESS", "CONFIRMED", "LIKELY", "INCONCLUSIVE", "FAILED"]
HypothesisStatus = Literal["ACTIVE", "SUPPORTED", "CONTRADICTED", "REVISED", "INCONCLUSIVE"]
EvidenceStance = Literal["SUPPORTING", "CONTRADICTING", "NEUTRAL", "INSUFFICIENT"]
ConfidenceLevel = Literal["HIGH", "MEDIUM", "LOW", "NONE"]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class Hypothesis(BaseModel):
    """A testable root-cause hypothesis tracked across investigation steps."""

    hypothesis_id: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    rationale: str = Field(..., min_length=1)
    status: HypothesisStatus = "ACTIVE"
    supporting_evidence: list[ClassifiedEvidence] = Field(default_factory=list)
    contradicting_evidence: list[ClassifiedEvidence] = Field(default_factory=list)
    neutral_evidence: list[ClassifiedEvidence] = Field(default_factory=list)
    revision_note: str | None = None
    created_at_step: int = 0


class ClassifiedEvidence(BaseModel):
    """Observable evidence item linked to a hypothesis with an explicit stance."""

    evidence_id: str
    source_type: SourceType
    source_ref: str
    summary: str
    severity: SeverityLevel
    stance: EvidenceStance
    related_hypothesis_id: str | None = None
    note: str = ""


class ToolAction(BaseModel):
    """Record of a single controlled tool invocation."""

    step_number: int
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    execution_status: str
    summary: str
    evidence_ids: list[str] = Field(default_factory=list)
    error: str | None = None
    timestamp: str = Field(default_factory=utc_now_iso)


class TraceEvent(BaseModel):
    """Inspectable summary of one workflow step (no private chain-of-thought)."""

    timestamp: str = Field(default_factory=utc_now_iso)
    stage: str
    summary: str
    details: dict[str, Any] = Field(default_factory=dict)


class FinalDiagnosis(BaseModel):
    """Structured final root-cause report strictly grounded in collected evidence."""

    most_likely_cause: str
    finding_status: Literal["CONFIRMED", "LIKELY", "INCONCLUSIVE"]
    confidence_level: ConfidenceLevel
    confidence_basis: str
    supporting_evidence_refs: list[str] = Field(default_factory=list)
    contradicting_evidence_refs: list[str] = Field(default_factory=list)
    remaining_uncertainty: str = ""
    recommended_fix: str = ""
    recommended_next_action: str = ""
    fix_validated: bool = False


class InvestigationState(BaseModel):
    """Complete serializable state preserved across the investigation lifecycle."""

    incident_id: str
    incident_description: str
    incident_context: dict[str, Any] = Field(default_factory=dict)
    investigation_status: InvestigationStatus = "IN_PROGRESS"
    decomposed_questions: list[str] = Field(default_factory=list)
    hypotheses: list[Hypothesis] = Field(default_factory=list)
    selected_tools: list[str] = Field(default_factory=list)
    investigation_actions: list[ToolAction] = Field(default_factory=list)
    collected_evidence: list[EvidenceItem] = Field(default_factory=list)
    supporting_evidence: list[ClassifiedEvidence] = Field(default_factory=list)
    contradicting_evidence: list[ClassifiedEvidence] = Field(default_factory=list)
    neutral_evidence: list[ClassifiedEvidence] = Field(default_factory=list)
    insufficient_evidence: list[ClassifiedEvidence] = Field(default_factory=list)
    unresolved_questions: list[str] = Field(default_factory=list)
    root_cause: str | None = None
    confidence: ConfidenceLevel = "NONE"
    suggested_fix: str | None = None
    validation_results: list[ToolResult] = Field(default_factory=list)
    final_diagnosis: FinalDiagnosis | None = None
    investigation_trace: list[TraceEvent] = Field(default_factory=list)
    iteration_count: int = 0
    max_iterations: int = 6

    def add_trace(self, stage: str, summary: str, details: dict[str, Any] | None = None) -> None:
        self.investigation_trace.append(
            TraceEvent(stage=stage, summary=summary, details=details or {})
        )

    def evidence_by_id(self) -> dict[str, EvidenceItem]:
        return {item.evidence_id: item for item in self.collected_evidence}
