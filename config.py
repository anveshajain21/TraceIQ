"""Typed, safe runtime configuration for TraceIQ."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator

PROJECT_ROOT = Path(__file__).resolve().parent

# Load local .env if present without overriding explicit process env vars.
load_dotenv(dotenv_path=PROJECT_ROOT / ".env", override=False)

_SENSITIVE_KEY_MARKERS = (
    "secret",
    "token",
    "password",
    "passwd",
    "api_key",
    "private_key",
    "access_key",
    "signing_key",
    "encryption_key",
    "auth",
    "credential",
)


class Settings(BaseModel):
    """Validated TraceIQ configuration with safe defaults for local execution."""

    ollama_base_url: str = Field(default="http://127.0.0.1:11434")
    ollama_model: str = Field(default="llama3.1")
    ollama_timeout_seconds: int = Field(default=120, ge=5, le=600)

    max_investigation_iterations: int = Field(default=6, ge=1, le=20)
    default_confidence_threshold: float = Field(default=0.7, ge=0.0, le=1.0)

    traceiq_db_path: Path = Field(default=Path("database/traceiq.db"))
    sample_app_db_path: Path = Field(default=Path("sample_app/sample_data/sample_app.db"))
    sample_app_log_dir: Path = Field(default=Path("sample_app/sample_data/logs"))
    reports_dir: Path = Field(default=Path("reports"))

    sample_app_host: str = Field(default="127.0.0.1")
    sample_app_port: int = Field(default=8000, ge=1024, le=65535)
    sample_app_request_timeout_seconds: int = Field(default=5, ge=1, le=60)

    @field_validator("ollama_base_url")
    @classmethod
    def _strip_trailing_slash(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        if not cleaned.startswith(("http://127.0.0.1", "http://localhost")):
            raise ValueError(
                "TraceIQ requires a local Ollama endpoint (127.0.0.1 or localhost)."
            )
        return cleaned

    @field_validator("sample_app_host")
    @classmethod
    def _require_local_host(cls, value: str) -> str:
        cleaned = value.strip()
        if cleaned not in {"127.0.0.1", "localhost"}:
            raise ValueError("Sample app host must be local (127.0.0.1 or localhost).")
        return cleaned

    @property
    def sample_app_base_url(self) -> str:
        return f"http://{self.sample_app_host}:{self.sample_app_port}"

    def resolve_path(self, relative_or_absolute: Path) -> Path:
        """Resolve a configured path relative to the project root."""
        return (
            relative_or_absolute
            if relative_or_absolute.is_absolute()
            else (PROJECT_ROOT / relative_or_absolute).resolve()
        )

    def to_safe_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable view of settings with sensitive keys redacted."""
        raw = self.model_dump(mode="json")
        return {
            key: ("[REDACTED]" if _is_sensitive_key(key) else value)
            for key, value in raw.items()
        }


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    if lowered == "key":
        return True
    return any(marker in lowered for marker in _SENSITIVE_KEY_MARKERS)


def load_settings() -> Settings:
    """Load and validate Settings from environment variables."""
    return Settings(
        ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434"),
        ollama_model=os.getenv("OLLAMA_MODEL", "llama3.1"),
        ollama_timeout_seconds=int(os.getenv("OLLAMA_TIMEOUT_SECONDS", "120")),
        max_investigation_iterations=int(os.getenv("MAX_INVESTIGATION_ITERATIONS", "6")),
        default_confidence_threshold=float(os.getenv("DEFAULT_CONFIDENCE_THRESHOLD", "0.7")),
        traceiq_db_path=Path(os.getenv("TRACEIQ_DB_PATH", "database/traceiq.db")),
        sample_app_db_path=Path(
            os.getenv("SAMPLE_APP_DB_PATH", "sample_app/sample_data/sample_app.db")
        ),
        sample_app_log_dir=Path(
            os.getenv("SAMPLE_APP_LOG_DIR", "sample_app/sample_data/logs")
        ),
        reports_dir=Path(os.getenv("REPORTS_DIR", "reports")),
        sample_app_host=os.getenv("SAMPLE_APP_HOST", "127.0.0.1"),
        sample_app_port=int(os.getenv("SAMPLE_APP_PORT", "8000")),
        sample_app_request_timeout_seconds=int(
            os.getenv("SAMPLE_APP_REQUEST_TIMEOUT_SECONDS", "5")
        ),
    )


def redact_mapping(values: dict[str, Any]) -> dict[str, Any]:
    """Redact any keys whose names indicate credentials or secrets."""
    return {
        key: ("[REDACTED]" if _is_sensitive_key(key) else value)
        for key, value in values.items()
    }
