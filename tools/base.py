"""Shared Pydantic output models for all TraceIQ investigation tools."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

ExecutionStatus = Literal["ok", "partial", "blocked", "error", "timeout", "missing_input"]
SourceType = Literal["log", "api", "sql", "config", "validation"]
SeverityLevel = Literal["INFO", "WARNING", "ERROR", "CRITICAL"]


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


class EvidenceItem(BaseModel):
    """A single verifiable observation tied to an explicit source reference."""

    evidence_id: str = Field(..., min_length=1)
    source_type: SourceType
    source_ref: str = Field(..., min_length=1)
    summary: str = Field(..., min_length=1)
    excerpt: Any = None
    severity: SeverityLevel = "INFO"


class ToolResult(BaseModel):
    """Consistent structured envelope returned by every TraceIQ tool."""

    tool_name: str = Field(..., min_length=1)
    execution_status: ExecutionStatus
    summary: str = Field(..., min_length=1)
    observations: list[dict[str, Any]] = Field(default_factory=list)
    evidence: list[EvidenceItem] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    timestamp: str = Field(default_factory=utc_now_iso)
