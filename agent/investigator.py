"""Modular, typed Python state machine driving TraceIQ investigations."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agent.evidence import (
    build_fallback_diagnosis,
    build_fallback_evidence_evaluation,
    calibrate_diagnosis,
    record_tool_evidence,
)
from agent.hypotheses import (
    DiagnosisOutput,
    EvaluationOutput,
    IntakeOutput,
    NextActionOutput,
    apply_evidence_evaluation,
)
from agent.llm_client import LLMClientError, OllamaClient
from agent.prompts import (
    EVALUATE_EVIDENCE_PROMPT,
    FINAL_DIAGNOSIS_PROMPT,
    INTAKE_AND_HYPOTHESES_PROMPT,
    NEXT_ACTION_PROMPT,
)
from agent.state import (
    FinalDiagnosis,
    Hypothesis,
    InvestigationState,
    ToolAction,
)
from config import load_settings
from tools import (
    analyze_logs,
    inspect_api,
    inspect_config,
    inspect_sql,
    run_validation,
)
from tools.base import ToolResult

ALLOWED_TOOL_NAMES = {
    "log_analyzer",
    "api_inspector",
    "sql_inspector",
    "config_inspector",
    "validator",
}


def _canonical_action_key(tool_name: str, arguments: dict[str, Any]) -> str:
    return f"{tool_name}:{json.dumps(arguments, sort_keys=True, default=str)}"

def _build_fallback_plan(
    state: InvestigationState,
    executed_keys: set[str],
) -> NextActionOutput:
    """Choose a safe diagnostic action without relying on the LLM."""

    candidates: list[tuple[str, dict[str, Any]]] = []

    # Logs are the first diagnostic source for every incident.
    candidates.append((
        "log_analyzer",
        {"incident_id": state.incident_id},
    ))

    context = state.incident_context or {}
    steps = context.get("reproduction_steps", [])

    if isinstance(steps, list):
        for step in steps:
            if not isinstance(step, str):
                continue

            upper_step = step.upper()

            # Extract an explicitly documented POST request payload.
            if "POST " in upper_step and "/API/ORDERS" in upper_step:
                start = step.find("{")
                end = step.rfind("}")

                if start >= 0 and end > start:
                    try:
                        payload = json.loads(step[start:end + 1])

                        if isinstance(payload, dict):
                            candidates.append((
                                "api_inspector",
                                {
                                    "endpoint_key": "create_order",
                                    "json_body": payload,
                                },
                            ))
                    except json.JSONDecodeError:
                        pass

            # Map documented GET requests to approved API endpoints.
            endpoint_map = {
                "/api/admin/audit-logs": "admin_audit_logs",
                "/api/reports/slow-sync": "slow_sync",
                "/api/billing/preview": "billing_preview",
                "/api/config/safe": "safe_config",
                "/health": "health",
            }

            if upper_step.startswith("GET "):
                for path, endpoint_key in endpoint_map.items():
                    if path.upper() in upper_step:
                        candidates.append((
                            "api_inspector",
                            {"endpoint_key": endpoint_key},
                        ))
                        break

    # Additional diagnostic options based on reported symptoms.
    description = state.incident_description.lower()

    if any(term in description for term in (
        "database", "constraint", "foreign key",
        "customer_id", "persistence", "duplicate",
    )):
        candidates.append((
            "sql_inspector",
            {"query_name": "foreign_key_check"},
        ))

    if any(term in description for term in (
        "configuration", "billing", "webhook",
    )):
        candidates.append((
            "config_inspector",
            {"scope": "sample_app"},
        ))

    for tool_name, arguments in candidates:
        action_key = _canonical_action_key(tool_name, arguments)

        if action_key not in executed_keys:
            return NextActionOutput(
                decision="CALL_TOOL",
                tool_name=tool_name,
                arguments=arguments,
                reason="Deterministic fallback selected an unexecuted diagnostic action.",
            )

    return NextActionOutput(
        decision="STOP",
        tool_name=None,
        reason="No additional unexecuted fallback diagnostic actions remain.",
    )
class TraceIQInvestigator:
    """Bounded, evidence-based technical incident investigation state machine."""

    def __init__(
        self,
        llm_client: OllamaClient | None = None,
        *,
        max_iterations: int | None = None,
        sample_app_base_url: str | None = None,
        sample_db_path: Path | None = None,
        sample_log_path: Path | None = None,
    ) -> None:
        settings = load_settings()
        self.llm = llm_client or OllamaClient()
        self.max_iterations = (
            max_iterations
            if max_iterations is not None
            else settings.max_investigation_iterations
        )
        self.sample_app_base_url = sample_app_base_url or settings.sample_app_base_url
        self.sample_db_path = sample_db_path or settings.resolve_path(settings.sample_app_db_path)
        self.sample_log_path = sample_log_path or (
            settings.resolve_path(settings.sample_app_log_dir) / "sample_app.log"
        )

    def _execute_tool(self, tool_name: str, arguments: dict[str, Any]) -> ToolResult:
        """Dispatch strictly to one of the five approved Milestone 4 tools."""
        if tool_name not in ALLOWED_TOOL_NAMES:
            return ToolResult(
                tool_name=tool_name,
                execution_status="blocked",
                summary=f"Tool '{tool_name}' is not permitted.",
                errors=[f"Blocked unapproved tool: {tool_name}"],
            )

        try:
            if tool_name == "log_analyzer":
                severities = arguments.get("severities")
                if isinstance(severities, str):
                    severities = [severities]
                return analyze_logs(
                    log_path=self.sample_log_path,
                    incident_id=arguments.get("incident_id"),
                    request_id=arguments.get("request_id"),
                    severities=severities if isinstance(severities, list) else None,
                    keyword=arguments.get("keyword"),
                    max_entries=int(arguments.get("max_entries", 20)),
                )

            if tool_name == "sql_inspector":
                query_name = str(arguments.get("query_name", "")).strip()
                params = arguments.get("params") if isinstance(arguments.get("params"), dict) else {}
                return inspect_sql(
                    query_name=query_name,
                    db_path=self.sample_db_path,
                    params=params,
                )

            if tool_name == "api_inspector":
                timeout_override = arguments.get("timeout_seconds")
                return inspect_api(
                    endpoint_key=arguments.get("endpoint_key"),
                    method=arguments.get("method"),
                    path=arguments.get("path"),
                    path_params=(
                        arguments.get("path_params")
                        if isinstance(arguments.get("path_params"), dict)
                        else None
                    ),
                    query_params=(
                        arguments.get("query_params")
                        if isinstance(arguments.get("query_params"), dict)
                        else None
                    ),
                    json_body=(
                        arguments.get("json_body")
                        if isinstance(arguments.get("json_body"), dict)
                        else None
                    ),
                    headers=(
                        arguments.get("headers")
                        if isinstance(arguments.get("headers"), dict)
                        else None
                    ),
                    base_url=self.sample_app_base_url,
                    timeout_seconds=(
                        float(timeout_override) if timeout_override is not None else None
                    ),
                )

            if tool_name == "config_inspector":
                scope = str(arguments.get("scope", "sample_app"))
                return inspect_config(scope=scope)

            if tool_name == "validator":
                target = str(arguments.get("target", ""))
                return run_validation(target)
        except Exception as exc:
            return ToolResult(
                tool_name=tool_name,
                execution_status="error",
                summary=f"Tool '{tool_name}' raised an unexpected error: {exc}",
                errors=[f"{type(exc).__name__}: {exc}"],
            )

        return ToolResult(
            tool_name=tool_name,
            execution_status="blocked",
            summary=f"Unhandled tool '{tool_name}'.",
            errors=["Dispatch fell through allowlist check."],
        )

    def _build_planner_context(self, state: InvestigationState, executed_keys: set[str]) -> str:
        payload = {
            "incident_id": state.incident_id,
            "incident_description": state.incident_description,
            "incident_context": state.incident_context,
            "iteration": f"{state.iteration_count}/{state.max_iterations}",

            "hypotheses": [h.model_dump() for h in state.hypotheses],
            "active_hypotheses": [
                h.model_dump()
                for h in state.hypotheses
                if h.status != "CONTRADICTED"
            ],

            "evidence_evaluation": {
                "supporting": [
                    ev.model_dump() for ev in state.supporting_evidence
                ],
                "contradicting": [
                    ev.model_dump() for ev in state.contradicting_evidence
                ],
                "neutral": [
                    ev.model_dump() for ev in state.neutral_evidence
                ],
                "insufficient": [
                    ev.model_dump() for ev in state.insufficient_evidence
                ],
            },

            "collected_evidence_summary": [
                {
                    "evidence_id": ev.evidence_id,
                    "source_type": ev.source_type,
                    "source_ref": ev.source_ref,
                    "severity": ev.severity,
                    "summary": ev.summary,
                }
                for ev in state.collected_evidence[-15:]
            ],

            "executed_actions": [
                {
                    "tool_name": a.tool_name,
                    "arguments": a.arguments,
                    "execution_status": a.execution_status,
                    "summary": a.summary,
                }
                for a in state.investigation_actions
            ],

            "unresolved_questions": state.unresolved_questions,
            "contradicted_count": len(state.contradicting_evidence),
            "executed_signatures_count": len(executed_keys),
        }

        return json.dumps(payload, indent=2)

    def investigate(
        self,
        *,
        incident_id: str,
        incident_description: str,
        incident_context: dict[str, Any] | None = None,
    ) -> InvestigationState:
        """Run the full bounded investigation state machine for one incident."""
        state = InvestigationState(
            incident_id=incident_id,
            incident_description=incident_description,
            incident_context=incident_context or {},
            max_iterations=self.max_iterations,
        )
        state.add_trace(
            "INCIDENT_INTAKE",
            f"Received incident {incident_id}.",
            {"context_keys": sorted(state.incident_context.keys())},
        )

        # Stage A–C: Problem decomposition + competing hypotheses
        try:
            intake_input = json.dumps(
                {
                    "incident_id": incident_id,
                    "incident_description": incident_description,
                    "incident_context": state.incident_context,
                },
                indent=2,
            )
            intake = self.llm.generate_structured(
                system_prompt=INTAKE_AND_HYPOTHESES_PROMPT,
                user_prompt=intake_input,
                response_model=IntakeOutput,
                num_predict=256,
            )
        except LLMClientError as exc:
            state.investigation_status = "FAILED"
            state.unresolved_questions.append(f"LLM unavailable during intake: {exc}")
            state.add_trace("ERROR", f"Intake failed: {exc}")
            state.final_diagnosis = FinalDiagnosis(
                most_likely_cause="Investigation could not start due to model error.",
                finding_status="INCONCLUSIVE",
                confidence_level="NONE",
                confidence_basis="No evidence collected; local model call failed.",
                remaining_uncertainty=str(exc),
                recommended_next_action="Verify local Ollama service and retry investigation.",
                fix_validated=False,
            )
            return state

        state.decomposed_questions = intake.decomposed_questions
        state.hypotheses = [
            Hypothesis(
                hypothesis_id=h.hypothesis_id,
                title=h.title,
                rationale=h.rationale,
                status="ACTIVE",
                created_at_step=0,
            )
            for h in intake.hypotheses
        ]
        state.add_trace(
            "HYPOTHESIS_GENERATION",
            f"Decomposed into {len(state.decomposed_questions)} question(s) and "
            f"{len(state.hypotheses)} competing hypothesis/es.",
            {
                "questions": state.decomposed_questions,
                "hypotheses": [f"{h.hypothesis_id}: {h.title}" for h in state.hypotheses],
            },
        )

        executed_keys: set[str] = set()
        duplicate_attempts = 0
        planner_fallback_mode = False

        # Stage D–I: Bounded plan -> execute -> collect -> evaluate -> self-correct loop
        while state.iteration_count < state.max_iterations:
            state.iteration_count += 1
            step = state.iteration_count

            if not planner_fallback_mode:
                try:
                    plan = self.llm.generate_structured(
                        system_prompt=NEXT_ACTION_PROMPT,
                        user_prompt=self._build_planner_context(
                            state, executed_keys
                        ),
                        response_model=NextActionOutput,
                        num_predict=128,
                    )

                except LLMClientError as exc:
                    planner_fallback_mode = True

                    state.unresolved_questions.append(
                        f"LLM planner unavailable at step {step}; "
                        "deterministic fallback planning activated."
                    )

                    state.add_trace(
                        "FALLBACK_PLANNER",
                        f"LLM planner failed: {exc}. "
                        "Switching to deterministic planning.",
                    )

                    plan = _build_fallback_plan(state, executed_keys)

            else:
                plan = _build_fallback_plan(state, executed_keys)

                state.add_trace(
                    "FALLBACK_PLANNER",
                    f"Deterministic planner selected "
                    f"{plan.tool_name or 'STOP'}.",
                )

            if plan.decision == "STOP" or not plan.tool_name:
                state.add_trace(
                    "INVESTIGATION_PLANNING",
                    f"Planner chose STOP at step {step}: {plan.reason or 'sufficient or exhausted'}",
                )
                break

            action_key = _canonical_action_key(plan.tool_name, plan.arguments)
            if action_key in executed_keys:
                duplicate_attempts += 1
                state.add_trace(
                    "DUPLICATE_GUARD",
                    f"Skipped duplicate call {plan.tool_name}({plan.arguments}) at step {step}.",
                )
                if duplicate_attempts >= 2:
                    state.add_trace(
                        "INVESTIGATION_PLANNING",
                        "Terminating loop after repeated duplicate tool requests.",
                    )
                    break
                continue

            executed_keys.add(action_key)
            if plan.tool_name not in state.selected_tools:
                state.selected_tools.append(plan.tool_name)

            state.add_trace(
                "TOOL_SELECTION",
                f"Step {step}: selected {plan.tool_name} — {plan.reason}",
                {"tool_name": plan.tool_name, "arguments": plan.arguments},
            )

            # Execute approved Milestone 4 tool
            result = self._execute_tool(plan.tool_name, plan.arguments)
            new_ev_items = record_tool_evidence(state, step, result)
            new_ev_ids = {ev.evidence_id for ev in new_ev_items}

            if result.tool_name == "validator":
                state.validation_results.append(result)

            action_record = ToolAction(
                step_number=step,
                tool_name=plan.tool_name,
                arguments=plan.arguments,
                execution_status=result.execution_status,
                summary=result.summary,
                evidence_ids=[ev.evidence_id for ev in new_ev_items],
                error="; ".join(result.errors) if result.errors else None,
            )
            state.investigation_actions.append(action_record)
            state.add_trace(
                "TOOL_EXECUTION",
                f"Step {step}: {plan.tool_name} -> {result.execution_status}: {result.summary}",
                {
                    "evidence_refs": [ev.source_ref for ev in new_ev_items],
                    "errors": result.errors,
                },
            )

            if not new_ev_items:
                # No new evidence to evaluate (e.g. blocked or empty query); continue loop.
                continue

            # Evaluate new evidence and detect contradictions / trigger self-correction
            eval_payload = {
                "incident_id": state.incident_id,
                "incident_description": state.incident_description,
                "hypotheses": [h.model_dump() for h in state.hypotheses],
                "new_evidence": [ev.model_dump() for ev in new_ev_items],
            }
            try:
                evaluation = self.llm.generate_structured(
                    system_prompt=EVALUATE_EVIDENCE_PROMPT,
                    user_prompt=json.dumps(eval_payload, indent=2),
                    response_model=EvaluationOutput,
                    num_predict=256,
                )
                contradicted = apply_evidence_evaluation(state, evaluation, new_ev_ids, step)
                state.add_trace(
                    "HYPOTHESIS_EVALUATION",
                    evaluation.summary or f"Evaluated {len(new_ev_items)} new evidence item(s).",
                    {
                        "contradicted_hypotheses": contradicted,
                        "revised_added": [r.title for r in evaluation.revised_hypotheses],
                    },
                )
                if contradicted:
                    state.add_trace(
                        "SELF_CORRECTION",
                        f"Evidence contradicted hypothesis/es {contradicted}; investigation plan updated.",
                        {"contradicted": contradicted},
                    )
            except LLMClientError as exc:
                state.unresolved_questions.append(
                    f"LLM evidence evaluation unavailable at step {step}: {exc}"
                )

                fallback_evaluation = build_fallback_evidence_evaluation(
                    state,
                    new_ev_items,
                )

                contradicted = apply_evidence_evaluation(
                    state,
                    fallback_evaluation,
                    new_ev_ids,
                    step,
                )

                state.add_trace(
                    "FALLBACK_EVIDENCE_EVALUATION",
                    fallback_evaluation.summary,
                    {
                        "classified_count": len(
                            fallback_evaluation.classifications
                        ),
                        "supporting_count": sum(
                            item.stance == "SUPPORTING"
                            for item in fallback_evaluation.classifications
                        ),
                        "insufficient_count": sum(
                            item.stance == "INSUFFICIENT"
                            for item in fallback_evaluation.classifications
                        ),
                    },
                )

        # Stage J: Final diagnosis strictly calibrated against collected evidence
        if not state.collected_evidence:
            state.investigation_status = "INCONCLUSIVE"
            state.confidence = "NONE"
            state.final_diagnosis = FinalDiagnosis(
                most_likely_cause="Insufficient evidence collected to determine a root cause.",
                finding_status="INCONCLUSIVE",
                confidence_level="NONE",
                confidence_basis="Zero observable evidence items were collected.",
                remaining_uncertainty="All diagnostic sources remain unverified.",
                recommended_next_action="Inspect application logs, service health, and runtime config.",
                fix_validated=False,
            )
            state.add_trace("ROOT_CAUSE_REPORTING", "No evidence collected; returned INCONCLUSIVE.")
            return state

        diagnosis_payload = {
            "incident_id": state.incident_id,
            "incident_description": state.incident_description,
            "hypotheses": [h.model_dump() for h in state.hypotheses],
            "collected_evidence": [ev.model_dump() for ev in state.collected_evidence],
            "supporting_evidence": [ce.model_dump() for ce in state.supporting_evidence],
            "contradicting_evidence": [ce.model_dump() for ce in state.contradicting_evidence],
            "unresolved_questions": state.unresolved_questions,
            "validation_results": [
                {"summary": vr.summary, "execution_status": vr.execution_status}
                for vr in state.validation_results
            ],
        }
        try:
            draft = self.llm.generate_structured(
                system_prompt=FINAL_DIAGNOSIS_PROMPT,
                user_prompt=json.dumps(diagnosis_payload, indent=2),
                response_model=DiagnosisOutput,
                num_predict=192,
            )
            # Note: validator targets currently verify bug *reproduction*, not applied code fixes.
            final = calibrate_diagnosis(state, draft, fix_validated=False)
        except LLMClientError as exc:
               state.unresolved_questions.append(
                f"Diagnosis generation failed: {exc}"
                 )
               state.add_trace(
                 "FALLBACK_DIAGNOSIS",
                 "Final LLM synthesis failed; using conservative evidence-based fallback.",
                  )
               final = build_fallback_diagnosis(state)

        state.final_diagnosis = final
        state.root_cause = final.most_likely_cause
        state.confidence = final.confidence_level
        state.suggested_fix = final.recommended_fix
        state.investigation_status = final.finding_status

        state.add_trace(
            "ROOT_CAUSE_REPORTING",
            f"Final status={final.finding_status}, confidence={final.confidence_level}.",
            {
                "supporting_refs": final.supporting_evidence_refs,
                "contradicting_refs": final.contradicting_evidence_refs,
                "fix_validated": final.fix_validated,
            },
        )
        return state