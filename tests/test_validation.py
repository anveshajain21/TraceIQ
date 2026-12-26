"""Independent unit tests for tools/validator.py."""

from __future__ import annotations

from tools.validator import run_validation


def test_validator_runs_approved_target() -> None:
    result = run_validation("inc_005")
    assert result.tool_name == "validator"
    assert result.execution_status == "ok"
    obs = result.observations[0]
    assert obs["executed"] is True
    assert obs["exit_code"] == 0
    assert obs["counts"]["passed"] == 1
    assert obs["counts"]["failed"] == 0
    assert obs["unexecuted"] == []
    assert result.evidence[0].source_ref == (
        "pytest://tests/test_sample_app.py::test_incident_inc_005_reproduces"
    )


def test_validator_blocks_unapproved_and_shell_injection_targets() -> None:
    blocked_inputs = [
        "rm -rf /",
        "tests/test_sample_app.py && whoami",
        "arbitrary_test",
        "tests/test_foundation.py; echo pwned",
    ]
    for bad in blocked_inputs:
        res = run_validation(bad)
        assert res.execution_status == "blocked"
        assert res.observations[0]["executed"] is False
        assert res.observations[0]["unexecuted"] == [bad]
