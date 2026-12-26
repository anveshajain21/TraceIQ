"""Safe configuration inspector with strict key allowlists and secret redaction."""

from __future__ import annotations

import re
from typing import Any

from config import load_settings, redact_mapping
from sample_app.runtime_config import SampleAppConfig
from tools.base import EvidenceItem, ToolResult

_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")

APPROVED_SAMPLE_KEYS = {
    "service_name",
    "environment",
    "db_foreign_keys_enabled",
    "currency_code",
    "tax_rate_percent",
    "billing_webhook_url",
    "billing_retry_attempts",
    "slow_sync_default_delay_seconds",
    "max_simulated_delay_seconds",
    "auth_bearer_token",
}

APPROVED_TRACEIQ_KEYS = {
    "ollama_base_url",
    "ollama_model",
    "ollama_timeout_seconds",
    "max_investigation_iterations",
    "default_confidence_threshold",
    "sample_app_host",
    "sample_app_port",
    "sample_app_request_timeout_seconds",
}


def inspect_config(
    *,
    scope: str = "sample_app",
    override_values: dict[str, Any] | None = None,
) -> ToolResult:
    """Inspect approved non-secret configuration fields and flag missing or inconsistent values."""
    if scope not in {"sample_app", "traceiq", "all"}:
        return ToolResult(
            tool_name="config_inspector",
            execution_status="blocked",
            summary=f"Unsupported configuration scope: {scope!r}.",
            errors=["Allowed scopes: 'sample_app', 'traceiq', 'all'."],
        )

    settings = load_settings()
    observations: list[dict[str, Any]] = []
    evidence: list[EvidenceItem] = []
    issues: list[dict[str, str]] = []

    if scope in {"sample_app", "all"}:
        raw_sample = (
            override_values
            if (override_values is not None and scope == "sample_app")
            else SampleAppConfig().to_safe_dict()
        )
        # Keep only approved keys and always run defense-in-depth redaction.
        filtered = {k: v for k, v in raw_sample.items() if k in APPROVED_SAMPLE_KEYS}
        safe_sample = redact_mapping(filtered)
        dropped_keys = sorted(set(raw_sample.keys()) - APPROVED_SAMPLE_KEYS)

        webhook = str(safe_sample.get("billing_webhook_url") or "").strip()
        if "billing_webhook_url" in safe_sample:
            if not webhook:
                issues.append(
                    {
                        "scope": "sample_app",
                        "key": "billing_webhook_url",
                        "severity": "ERROR",
                        "issue": "Required configuration key 'billing_webhook_url' is empty/missing.",
                    }
                )
            elif not webhook.startswith(("http://", "https://")):
                issues.append(
                    {
                        "scope": "sample_app",
                        "key": "billing_webhook_url",
                        "severity": "ERROR",
                        "issue": f"Invalid URL scheme in 'billing_webhook_url': {webhook!r}.",
                    }
                )

        currency = str(safe_sample.get("currency_code") or "")
        if "currency_code" in safe_sample and not _CURRENCY_RE.match(currency):
            issues.append(
                {
                    "scope": "sample_app",
                    "key": "currency_code",
                    "severity": "WARNING",
                    "issue": f"Invalid ISO currency code: {currency!r}.",
                }
            )

        if "tax_rate_percent" in safe_sample:
            try:
                tax = float(safe_sample["tax_rate_percent"])
                if tax < 0 or tax > 50:
                    issues.append(
                        {
                            "scope": "sample_app",
                            "key": "tax_rate_percent",
                            "severity": "WARNING",
                            "issue": f"tax_rate_percent out of expected bounds (0-50): {tax}.",
                        }
                    )
            except (TypeError, ValueError):
                issues.append(
                    {
                        "scope": "sample_app",
                        "key": "tax_rate_percent",
                        "severity": "ERROR",
                        "issue": "tax_rate_percent is not numeric.",
                    }
                )

        if safe_sample.get("db_foreign_keys_enabled") is False:
            issues.append(
                {
                    "scope": "sample_app",
                    "key": "db_foreign_keys_enabled",
                    "severity": "WARNING",
                    "issue": "SQLite foreign key enforcement is disabled.",
                }
            )

        slow_delay = safe_sample.get("slow_sync_default_delay_seconds")
        if isinstance(slow_delay, (int, float)) and slow_delay > settings.sample_app_request_timeout_seconds:
            issues.append(
                {
                    "scope": "sample_app",
                    "key": "slow_sync_default_delay_seconds",
                    "severity": "WARNING",
                    "issue": (
                        f"Default sync delay ({slow_delay}s) exceeds TraceIQ client timeout "
                        f"({settings.sample_app_request_timeout_seconds}s)."
                    ),
                }
            )

        observations.append(
            {
                "scope": "sample_app",
                "values": safe_sample,
                "unapproved_keys_omitted": dropped_keys,
            }
        )
        evidence.append(
            EvidenceItem(
                evidence_id="ev-cfg-sample-app",
                source_type="config",
                source_ref="config://sample_app/runtime",
                summary=f"Inspected {len(safe_sample)} approved sample_app config keys.",
                excerpt=safe_sample,
                severity="INFO",
            )
        )

    if scope in {"traceiq", "all"}:
        raw_traceiq = settings.to_safe_dict()
        filtered_traceiq = {k: v for k, v in raw_traceiq.items() if k in APPROVED_TRACEIQ_KEYS}
        safe_traceiq = redact_mapping(filtered_traceiq)
        observations.append({"scope": "traceiq", "values": safe_traceiq})
        evidence.append(
            EvidenceItem(
                evidence_id="ev-cfg-traceiq",
                source_type="config",
                source_ref="config://traceiq/settings",
                summary=f"Inspected {len(safe_traceiq)} approved TraceIQ settings.",
                excerpt=safe_traceiq,
                severity="INFO",
            )
        )

    for idx, issue in enumerate(issues, start=1):
        evidence.append(
            EvidenceItem(
                evidence_id=f"ev-cfg-issue-{idx}",
                source_type="config",
                source_ref=f"config://{issue['scope']}/{issue['key']}",
                summary=issue["issue"],
                excerpt=issue,
                severity=issue["severity"],  # type: ignore[arg-type]
            )
        )
    if issues:
        observations.append({"issues": issues})

    summary = (
        f"Configuration inspection ({scope}) completed with {len(issues)} issue(s) flagged."
    )
    return ToolResult(
        tool_name="config_inspector",
        execution_status="ok",
        summary=summary,
        observations=observations,
        evidence=evidence,
    )
