"""Controlled validation runner executing only approved Pytest suites."""

from __future__ import annotations

import re
import subprocess
import sys
from typing import Any

from config import PROJECT_ROOT
from tools.base import EvidenceItem, ToolResult

APPROVED_TEST_TARGETS: dict[str, str] = {
    "foundation": "tests/test_foundation.py",
    "sample_app": "tests/test_sample_app.py",
    "db_constraints": "tests/test_sample_app.py::test_database_schema_and_constraints",
    "ground_truth_isolation": "tests/test_sample_app.py::test_log_generation_and_ground_truth_isolation",
    "inc_001": "tests/test_sample_app.py::test_incident_inc_001_reproduces",
    "inc_002": "tests/test_sample_app.py::test_incident_inc_002_reproduces",
    "inc_003": "tests/test_sample_app.py::test_incident_inc_003_reproduces",
    "inc_004": "tests/test_sample_app.py::test_incident_inc_004_reproduces",
    "inc_005": "tests/test_sample_app.py::test_incident_inc_005_reproduces",
    "inc_006": "tests/test_sample_app.py::test_incident_inc_006_reproduces",
    "inc_007": "tests/test_sample_app.py::test_incident_inc_007_reproduces",
}

_SUMMARY_COUNT_RE = re.compile(r"(\d+)\s+(passed|failed|error|errors|skipped|xfailed|xpassed)")
_TEST_LINE_RE = re.compile(r"^(tests/[^\s]+::[^\s]+)\s+(PASSED|FAILED|ERROR|SKIPPED)\b", re.MULTILINE)


def _resolve_approved_node(target: str) -> str | None:
    cleaned = target.strip()
    if cleaned in APPROVED_TEST_TARGETS:
        return APPROVED_TEST_TARGETS[cleaned]
    if cleaned in APPROVED_TEST_TARGETS.values():
        return cleaned
    return None


def _parse_pytest_output(output: str) -> dict[str, Any]:
    counts = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0}
    test_cases: list[dict[str, str]] = []

    for node, outcome in _TEST_LINE_RE.findall(output):
        test_cases.append({"test": node, "outcome": outcome})

    summary_lines = [line for line in output.splitlines() if " in " in line and ("passed" in line or "failed" in line or "error" in line)]
    if summary_lines:
        last_summary = summary_lines[-1].lower()
        for num_str, label in _SUMMARY_COUNT_RE.findall(last_summary):
            num = int(num_str)
            if label == "passed":
                counts["passed"] = num
            elif label == "failed":
                counts["failed"] = num
            elif label in {"error", "errors"}:
                counts["errors"] = num
            elif label == "skipped":
                counts["skipped"] = num

    return {"counts": counts, "test_cases": test_cases}


def run_validation(
    target: str,
    *,
    timeout_seconds: int = 30,
) -> ToolResult:
    """Run an approved Pytest validation target with shell=False and capture real output."""
    node_id = _resolve_approved_node(target)
    if node_id is None:
        return ToolResult(
            tool_name="validator",
            execution_status="blocked",
            summary=f"Validation target '{target}' is not in the approved allowlist.",
            observations=[
                {
                    "requested_target": target,
                    "executed": False,
                    "passed": [],
                    "failed": [],
                    "unexecuted": [target],
                }
            ],
            errors=[
                f"Blocked unapproved validation target: {target!r}. "
                f"Approved keys: {sorted(APPROVED_TEST_TARGETS)}"
            ],
        )

    bounded_timeout = max(5, min(int(timeout_seconds), 60))
    cmd = [sys.executable, "-m", "pytest", node_id, "-v", "--no-header"]
    source_ref = f"pytest://{node_id}"

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=bounded_timeout,
            shell=False,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        partial_out = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
        return ToolResult(
            tool_name="validator",
            execution_status="timeout",
            summary=f"Pytest target '{node_id}' timed out after {bounded_timeout}s.",
            observations=[
                {
                    "target": node_id,
                    "executed": True,
                    "exit_code": None,
                    "passed": [],
                    "failed": [],
                    "unexecuted": [node_id],
                    "output_tail": partial_out[-1500:],
                }
            ],
            evidence=[
                EvidenceItem(
                    evidence_id="ev-val-timeout",
                    source_type="validation",
                    source_ref=source_ref,
                    summary=f"Validation timed out after {bounded_timeout}s.",
                    excerpt={"timeout_seconds": bounded_timeout},
                    severity="ERROR",
                )
            ],
            errors=[f"Timeout after {bounded_timeout}s"],
        )
    except OSError as exc:
        return ToolResult(
            tool_name="validator",
            execution_status="error",
            summary=f"Failed to start pytest subprocess: {exc}",
            errors=[str(exc)],
        )

    combined_output = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    parsed = _parse_pytest_output(combined_output)
    passed_tests = [c["test"] for c in parsed["test_cases"] if c["outcome"] == "PASSED"]
    failed_tests = [c["test"] for c in parsed["test_cases"] if c["outcome"] in {"FAILED", "ERROR"}]
    counts = parsed["counts"]

    exec_status = "ok" if proc.returncode == 0 else "error"
    severity = "INFO" if proc.returncode == 0 else "ERROR"
    summary = (
        f"Pytest target '{node_id}' finished with exit_code={proc.returncode} "
        f"(passed={counts['passed']}, failed={counts['failed']}, errors={counts['errors']}, "
        f"skipped={counts['skipped']})."
    )

    return ToolResult(
        tool_name="validator",
        execution_status=exec_status,  # type: ignore[arg-type]
        summary=summary,
        observations=[
            {
                "target": node_id,
                "executed": True,
                "exit_code": proc.returncode,
                "counts": counts,
                "passed": passed_tests,
                "failed": failed_tests,
                "unexecuted": [] if parsed["test_cases"] else [node_id],
                "output_tail": combined_output[-2000:],
            }
        ],
        evidence=[
            EvidenceItem(
                evidence_id="ev-val-result",
                source_type="validation",
                source_ref=source_ref,
                summary=summary,
                excerpt={
                    "exit_code": proc.returncode,
                    "counts": counts,
                    "passed": passed_tests,
                    "failed": failed_tests,
                },
                severity=severity,  # type: ignore[arg-type]
            )
        ],
        errors=[] if proc.returncode == 0 else [f"pytest exited with code {proc.returncode}"],
    )
