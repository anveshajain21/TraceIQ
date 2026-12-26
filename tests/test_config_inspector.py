"""Independent unit tests for tools/config_inspector.py."""

from __future__ import annotations

from tools.config_inspector import inspect_config


def test_config_inspector_flags_real_missing_billing_webhook() -> None:
    result = inspect_config(scope="all")
    assert result.execution_status == "ok"
    serialized = result.model_dump_json()
    assert "local-demo-service-token" not in serialized

    sample_obs = next(o for o in result.observations if o.get("scope") == "sample_app")
    assert sample_obs["values"]["auth_bearer_token"] == "[REDACTED]"

    issue_refs = [ev.source_ref for ev in result.evidence if ev.severity in {"WARNING", "ERROR"}]
    assert "config://sample_app/billing_webhook_url" in issue_refs
    assert "config://sample_app/slow_sync_default_delay_seconds" in issue_refs


def test_config_inspector_drops_unapproved_keys_and_masks_secrets() -> None:
    result = inspect_config(
        scope="sample_app",
        override_values={
            "billing_webhook_url": "http://127.0.0.1:9000/hook",
            "currency_code": "invalid",
            "tax_rate_percent": -5,
            "db_foreign_keys_enabled": False,
            "auth_bearer_token": "raw-secret-token",
            "unexpected_secret_password": "should-never-appear",
        },
    )
    assert result.execution_status == "ok"
    dump = result.model_dump_json()
    assert "raw-secret-token" not in dump
    assert "should-never-appear" not in dump
    sample_obs = result.observations[0]
    assert sample_obs["unapproved_keys_omitted"] == ["unexpected_secret_password"]
    assert sample_obs["values"]["auth_bearer_token"] == "[REDACTED]"

    issues = result.observations[1]["issues"]
    keys_flagged = {item["key"] for item in issues}
    assert {"currency_code", "tax_rate_percent", "db_foreign_keys_enabled"} == keys_flagged


def test_config_inspector_blocks_invalid_scope() -> None:
    result = inspect_config(scope="system_env")
    assert result.execution_status == "blocked"
