"""Runtime configuration for the TraceIQ sample application.

Secrets are read from environment variables with local-only demo placeholders
and are always masked when exposed via safe inspection views.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

from config import redact_mapping


@dataclass
class SampleAppConfig:
    """Configuration values governing the simulated support target app."""

    service_name: str = "traceiq-sample-commerce-api"
    environment: str = "local-sandbox"
    db_foreign_keys_enabled: bool = True
    currency_code: str = "USD"
    tax_rate_percent: float = 8.5
    # Intentionally misconfigured (empty string) to support INC-005.
    billing_webhook_url: str = ""
    billing_retry_attempts: int = 3
    slow_sync_default_delay_seconds: float = 6.5
    max_simulated_delay_seconds: float = 10.0
    # Local-only placeholder credential; never returned in logs or safe views.
    auth_bearer_token: str = field(
        default_factory=lambda: os.getenv(
            "SAMPLE_APP_AUTH_TOKEN", "local-demo-service-token"
        )
    )

    def to_safe_dict(self) -> dict[str, Any]:
        """Return safe configuration with credential fields redacted."""
        raw = {
            "service_name": self.service_name,
            "environment": self.environment,
            "db_foreign_keys_enabled": self.db_foreign_keys_enabled,
            "currency_code": self.currency_code,
            "tax_rate_percent": self.tax_rate_percent,
            "billing_webhook_url": self.billing_webhook_url,
            "billing_retry_attempts": self.billing_retry_attempts,
            "slow_sync_default_delay_seconds": self.slow_sync_default_delay_seconds,
            "max_simulated_delay_seconds": self.max_simulated_delay_seconds,
            "auth_bearer_token": self.auth_bearer_token,
        }
        return redact_mapping(raw)
