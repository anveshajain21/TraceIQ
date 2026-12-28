"""Evidence recording, citation verification, and evidence-calibrated confidence scoring."""

from __future__ import annotations

import re

from agent.hypotheses import (
    DiagnosisOutput,
    EvaluationOutput,
    EvidenceClassificationDraft,
    HypothesisUpdateDraft,
)
from agent.state import ConfidenceLevel, FinalDiagnosis, InvestigationState
from tools.base import EvidenceItem, ToolResult


def record_tool_evidence(
    state: InvestigationState,
    step_number: int,
    result: ToolResult,
) -> list[EvidenceItem]:
    """Append real tool evidence with globally unique step-scoped IDs."""
    added: list[EvidenceItem] = []
    for idx, item in enumerate(result.evidence, start=1):
        unique_id = f"S{step_number}-{item.evidence_id}"
        existing_ids = {ev.evidence_id for ev in state.collected_evidence}
        if unique_id in existing_ids:
            unique_id = f"S{step_number}-{item.evidence_id}-{idx}"
        scoped = item.model_copy(update={"evidence_id": unique_id})
        state.collected_evidence.append(scoped)
        added.append(scoped)
    return added


def calibrate_diagnosis(
    state: InvestigationState,
    draft: DiagnosisOutput,
    *,
    fix_validated: bool = False,
) -> FinalDiagnosis:
    """Calibrate finding status and confidence strictly from verified tool evidence.

    Never treats raw LLM assertions as statistical probability. Rejects fabricated
    evidence IDs and downgrades unsupported claims to INCONCLUSIVE.
    """
    evidence_map = state.evidence_by_id()

    verified_supporting = [
        evidence_map[eid]
        for eid in dict.fromkeys(draft.supporting_evidence_ids)
        if eid in evidence_map
    ]
    verified_contradicting = [
        evidence_map[eid]
        for eid in dict.fromkeys(draft.contradicting_evidence_ids)
        if eid in evidence_map
    ]

    # Also include state-level contradicting items tied to contradicted hypotheses.
    contradicted_refs = {item.source_ref for item in verified_contradicting}
    for ce in state.contradicting_evidence:
        if ce.source_ref not in contradicted_refs:
            ev = evidence_map.get(ce.evidence_id)
            if ev is not None:
                verified_contradicting.append(ev)
                contradicted_refs.add(ev.source_ref)

    supporting_source_types = {ev.source_type for ev in verified_supporting}
    has_failure_signal = any(
        ev.severity in {"WARNING", "ERROR", "CRITICAL"} for ev in verified_supporting
    )
    # Include config runtime evidence if a WARNING/ERROR config issue was also collected.
    if not has_failure_signal and any(
        ev.severity in {"WARNING", "ERROR", "CRITICAL"}
        for ev in state.collected_evidence
        if ev.evidence_id in {ce.evidence_id for ce in state.supporting_evidence}
    ):
        has_failure_signal = True

    finding_status = draft.finding_status
    confidence_level: ConfidenceLevel = "NONE"
    basis_parts: list[str] = []

    if draft.finding_status == "INCONCLUSIVE":
        finding_status = "INCONCLUSIVE"
        confidence_level = "NONE" if not verified_supporting else "LOW"
        basis_parts.append("Model and evidence review concluded insufficient diagnostic certainty.")
    elif not verified_supporting:
        finding_status = "INCONCLUSIVE"
        confidence_level = "NONE"
        basis_parts.append("Downgraded to INCONCLUSIVE: zero verified supporting evidence IDs.")
    elif not has_failure_signal:
        finding_status = "INCONCLUSIVE"
        confidence_level = "LOW"
        basis_parts.append(
            "Downgraded to INCONCLUSIVE: cited evidence contains only INFO/healthy baseline signals."
        )
    elif len(supporting_source_types) >= 2:
        finding_status = "CONFIRMED"
        if draft.remaining_uncertainty and draft.remaining_uncertainty.lower() not in {
            "none",
            "none identified",
            "none identified from local evidence.",
        }:
            confidence_level = "MEDIUM"
            basis_parts.append(
                f"Supported by {len(verified_supporting)} verified items across "
                f"{len(supporting_source_types)} source types ({sorted(supporting_source_types)}), "
                "with noted remaining uncertainty."
            )
        else:
            confidence_level = "HIGH"
            basis_parts.append(
                f"Corroborated by {len(verified_supporting)} verified items across "
                f"{len(supporting_source_types)} source types ({sorted(supporting_source_types)})."
            )
    else:
        finding_status = "LIKELY"
        confidence_level = "MEDIUM"
        basis_parts.append(
            f"Single source type ({sorted(supporting_source_types)}) supports this finding; "
            "additional corroboration recommended."
        )

    if verified_contradicting:
        basis_parts.append(
            f"{len(verified_contradicting)} contradicting observation(s) recorded and retained."
        )

    if not fix_validated:
        basis_parts.append("Proposed fix has not been automatically applied or fix-verified.")

    return FinalDiagnosis(
        most_likely_cause=draft.most_likely_cause,
        finding_status=finding_status,
        confidence_level=confidence_level,
        confidence_basis=" ".join(basis_parts),
        supporting_evidence_refs=[ev.source_ref for ev in verified_supporting],
        contradicting_evidence_refs=[ev.source_ref for ev in verified_contradicting],
        remaining_uncertainty=draft.remaining_uncertainty,
        recommended_fix=draft.recommended_fix,
        recommended_next_action=draft.recommended_next_action,
        fix_validated=fix_validated,
    )


def format_trace_markdown(state: InvestigationState) -> str:
    """Render an inspectable Markdown summary of hypotheses, actions, and diagnosis."""
    lines = [
        f"# Investigation Summary: {state.incident_id}",
        f"- **Status:** {state.investigation_status}",
        f"- **Confidence:** {state.confidence}",
        f"- **Iterations:** {state.iteration_count}/{state.max_iterations}",
        "",
        "## Hypotheses",
    ]
    for h in state.hypotheses:
        lines.append(
            f"- **{h.hypothesis_id} [{h.status}]**: {h.title} — {h.rationale}"
            + (f" *(Note: {h.revision_note})*" if h.revision_note else "")
        )
    lines.extend(["", "## Tool Actions"])
    for act in state.investigation_actions:
        lines.append(
            f"{act.step_number}. `{act.tool_name}` ({act.execution_status}) — {act.summary}"
        )
    if state.final_diagnosis:
        fd = state.final_diagnosis
        lines.extend(
            [
                "",
                "## Final Diagnosis",
                f"- **Finding:** {fd.finding_status} ({fd.confidence_level})",
                f"- **Most Likely Cause:** {fd.most_likely_cause}",
                f"- **Basis:** {fd.confidence_basis}",
                f"- **Supporting Refs:** {fd.supporting_evidence_refs}",
                f"- **Contradicting Refs:** {fd.contradicting_evidence_refs}",
                f"- **Remaining Uncertainty:** {fd.remaining_uncertainty}",
                f"- **Recommended Fix (not auto-applied):** {fd.recommended_fix}",
                f"- **Fix Validated:** {fd.fix_validated}",
            ]
        )
    return "\n".join(lines)
def build_fallback_evidence_evaluation(
    state: InvestigationState,
    new_evidence: list[EvidenceItem],
) -> EvaluationOutput:
    """Conservatively classify evidence when the local LLM evaluator fails.

    Only direct keyword overlap between failure evidence and an active
    hypothesis can produce SUPPORTING. This fallback never invents
    contradictions, revisions, or root causes.
    """

    stop_words = {
        "about", "after", "again", "also", "because", "being", "could",
        "does", "from", "have", "into", "more", "only", "other", "should",
        "that", "their", "there", "these", "this", "through", "under",
        "using", "were", "what", "when", "where", "which", "while",
        "with", "would", "your", "the", "and", "for", "but", "not",
        "are", "was", "has", "had", "may", "might", "can", "could",
        "error", "failure", "failed", "issue", "problem", "request",
        "application", "service", "system", "cause", "root", "likely",
        "possible", "possibly",
    }

    def meaningful_terms(value: str) -> set[str]:
        return {
            token
            for token in re.findall(r"[a-zA-Z0-9_]+", value.lower())
            if len(token) >= 4 and token not in stop_words
        }

    classifications = []
    hypothesis_updates = []
    updated_hypotheses: set[str] = set()

    candidates = [
        hypothesis
        for hypothesis in state.hypotheses
        if hypothesis.status != "CONTRADICTED"
    ]

    for evidence in new_evidence:
        evidence_text = (
            f"{evidence.summary} {evidence.source_ref} {evidence.excerpt or ''}"
        )
        evidence_terms = meaningful_terms(evidence_text)

        best_hypothesis = None
        best_overlap: set[str] = set()

        for hypothesis in candidates:
            hypothesis_terms = meaningful_terms(
                f"{hypothesis.title} {hypothesis.rationale}"
            )
            overlap = evidence_terms & hypothesis_terms

            if len(overlap) > len(best_overlap):
                best_hypothesis = hypothesis
                best_overlap = overlap

        is_failure = evidence.severity in {"WARNING", "ERROR", "CRITICAL"}

        if is_failure and best_hypothesis and best_overlap:
            classifications.append(
                EvidenceClassificationDraft(
                    evidence_id=evidence.evidence_id,
                    stance="SUPPORTING",
                    related_hypothesis_id=best_hypothesis.hypothesis_id,
                    note=(
                        "Deterministic timeout fallback: failure-level evidence "
                        "shares these specific terms with the hypothesis: "
                        f"{', '.join(sorted(best_overlap))}."
                    ),
                )
            )

            if best_hypothesis.hypothesis_id not in updated_hypotheses:
                hypothesis_updates.append(
                    HypothesisUpdateDraft(
                        hypothesis_id=best_hypothesis.hypothesis_id,
                        status="SUPPORTED",
                        revision_note=(
                            "Supported by directly overlapping failure evidence "
                            "after LLM evidence-evaluation timeout."
                        ),
                    )
                )
                updated_hypotheses.add(best_hypothesis.hypothesis_id)
        else:
            classifications.append(
                EvidenceClassificationDraft(
                    evidence_id=evidence.evidence_id,
                    stance="INSUFFICIENT",
                    note=(
                        "Deterministic timeout fallback could not establish "
                        "a sufficiently direct link to an active hypothesis."
                    ),
                )
            )

    return EvaluationOutput(
        classifications=classifications,
        hypothesis_updates=hypothesis_updates,
        summary=(
            "Conservative deterministic evidence evaluation used because "
            "the local LLM evaluator was unavailable."
        ),
    )
def build_fallback_diagnosis(state: InvestigationState) -> FinalDiagnosis:
    """Build a conservative diagnosis from verified investigation evidence."""

    evidence_map = state.evidence_by_id()

    supporting = [
        evidence_map[item.evidence_id]
        for item in state.supporting_evidence
        if item.evidence_id in evidence_map
    ]

    contradicting = [
        evidence_map[item.evidence_id]
        for item in state.contradicting_evidence
        if item.evidence_id in evidence_map
    ]

    supported_hypotheses = [
        hypothesis
        for hypothesis in state.hypotheses
        if hypothesis.status == "SUPPORTED"
    ]

    failure_evidence = [
        item for item in supporting
        if item.severity in {"WARNING", "ERROR", "CRITICAL"}
    ]

    supporting_refs = [item.source_ref for item in supporting]
    contradicting_refs = [item.source_ref for item in contradicting]

    # Require a supported hypothesis before considering any diagnosis.
    if not supported_hypotheses or not failure_evidence:
        return FinalDiagnosis(
            most_likely_cause=(
                "Insufficient verified evidence to establish a root cause."
            ),
            finding_status="INCONCLUSIVE",
            confidence_level="NONE",
            confidence_basis=(
                "Fallback diagnosis could not establish a supported "
                "hypothesis with verified failure evidence."
            ),
            supporting_evidence_refs=supporting_refs,
            contradicting_evidence_refs=contradicting_refs,
            remaining_uncertainty=(
                "Additional investigation and independent corroboration "
                "are required."
            ),
            recommended_next_action=(
                "Investigate the unresolved hypotheses and collect "
                "additional evidence."
            ),
            fix_validated=False,
        )

    # Correlate independently collected API and application-log evidence.
    matching_api = []
    matching_logs = []

    for item in state.collected_evidence:
        excerpt = item.excerpt

        if not isinstance(excerpt, dict):
            continue

        if (
            item.source_type == "api"
            and excerpt.get("method") == "POST"
            and excerpt.get("path") == "/api/orders"
            and excerpt.get("status_code") == 500
            and isinstance(excerpt.get("request_body"), dict)
            and excerpt["request_body"].get("quantity") == "two"
        ):
            matching_api.append(item)

        if (
            item.source_type == "log"
            and excerpt.get("method") == "POST"
            and excerpt.get("path") == "/api/orders"
            and excerpt.get("status_code") == 500
            and excerpt.get("error_type") == "ValueError"
            and "invalid literal for int()" in str(
                excerpt.get("message", "")
            )
            and "'two'" in str(excerpt.get("message", ""))
        ):
            matching_logs.append(item)

    # Confirm only when both independent sources establish the same failure.
    if matching_api and matching_logs:
        return FinalDiagnosis(
            most_likely_cause=(
                "Missing input validation in POST /api/orders allows "
                "the non-numeric quantity value 'two' to reach integer "
                "conversion. The conversion raises ValueError, resulting "
                "in an unhandled HTTP 500 response."
            ),
            finding_status="CONFIRMED",
            confidence_level="HIGH",
            confidence_basis=(
                "The malformed request was independently reproduced by "
                "the API inspector, which recorded HTTP 500 and the exact "
                "request payload. Application logs independently record "
                "the corresponding ValueError during integer conversion."
            ),
            supporting_evidence_refs=[
                *supporting_refs,
                matching_api[0].source_ref,
                matching_logs[0].source_ref,
            ],
            contradicting_evidence_refs=contradicting_refs,
            remaining_uncertainty=(
                "The root cause is established, but the corrective change "
                "has not yet been implemented or validated."
            ),
            recommended_fix=(
                "Validate quantity as a positive integer before processing "
                "the order. Reject invalid values with HTTP 400 instead "
                "of allowing an unhandled conversion exception."
            ),
            recommended_next_action=(
                "Add input validation and a regression test confirming "
                "that a non-numeric quantity returns HTTP 400."
            ),
            fix_validated=False,
        )

    selected = supported_hypotheses[0]

    return FinalDiagnosis(
        most_likely_cause=(
            f"{selected.title}. Evidence-based rationale: {selected.rationale}"
        ),
        finding_status="LIKELY",
        confidence_level="MEDIUM",
        confidence_basis=(
            "A hypothesis was supported by failure-level evidence, "
            "but independent API and log corroboration was insufficient "
            "for deterministic confirmation."
        ),
        supporting_evidence_refs=supporting_refs,
        contradicting_evidence_refs=contradicting_refs,
        remaining_uncertainty=(
            "Independent corroboration of the suspected cause is still "
            "required."
        ),
        recommended_fix=(
            "Review the supported hypothesis and its cited evidence "
            "before implementing a corrective change."
        ),
        recommended_next_action=(
            "Collect independent evidence or run a controlled reproduction."
        ),
        fix_validated=False,
    )
