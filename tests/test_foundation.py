"""Foundation tests verifying project environment, paths, and safe configuration."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from config import PROJECT_ROOT, Settings, load_settings, redact_mapping


def test_python_version_is_3_12() -> None:
    """Ensure tests run inside the dedicated Python 3.12 virtual environment."""
    assert sys.version_info.major == 3
    assert sys.version_info.minor == 12


def test_project_structure_exists() -> None:
    """Confirm core Milestone 2 directories and hygiene files exist."""
    expected_paths = [
        "config.py",
        "requirements.txt",
        ".gitignore",
        ".env.example",
        "LICENSE",
        "agent/__init__.py",
        "tools/__init__.py",
        "database/__init__.py",
        "sample_app/__init__.py",
        "sample_app/sample_data/.gitkeep",
        "evaluations/.gitkeep",
        "tests/__init__.py",
        "reports/.gitkeep",
    ]
    for rel_path in expected_paths:
        assert (PROJECT_ROOT / rel_path).exists(), f"Missing expected path: {rel_path}"


def test_default_settings_are_valid_and_local() -> None:
    """Default settings must pass validation and stay scoped to localhost."""
    settings = load_settings()
    assert settings.ollama_base_url.startswith(("http://127.0.0.1", "http://localhost"))
    assert settings.ollama_model == "llama3.1"
    assert settings.sample_app_host in {"127.0.0.1", "localhost"}
    assert settings.max_investigation_iterations >= 1
    assert settings.resolve_path(Path("reports")) == (PROJECT_ROOT / "reports").resolve()


def test_settings_reject_non_local_ollama_url() -> None:
    """Prevent accidental routing to external or paid API endpoints."""
    with pytest.raises(ValidationError):
        Settings(ollama_base_url="https://api.example.com")


def test_settings_reject_non_local_sample_app_host() -> None:
    """Ensure the sample app remains bound locally."""
    with pytest.raises(ValidationError):
        Settings(sample_app_host="0.0.0.0")


def test_redact_mapping_masks_sensitive_keys() -> None:
    """Verify secret-like keys are always redacted."""
    sample = {
        "api_key": "super-secret-value",
        "auth_token": "tok_123",
        "db_password": "pw",
        "ollama_model": "llama3.1",
        "max_retries": 3,
    }
    redacted = redact_mapping(sample)
    assert redacted["api_key"] == "[REDACTED]"
    assert redacted["auth_token"] == "[REDACTED]"
    assert redacted["db_password"] == "[REDACTED]"
    assert redacted["ollama_model"] == "llama3.1"
    assert redacted["max_retries"] == 3
