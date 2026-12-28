"""Controlled JSON Lines log analyzer returning exact file and line evidence."""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config import PROJECT_ROOT, load_settings, redact_mapping
from tools.base import EvidenceItem, SeverityLevel, ToolResult

_VALID_SEVERITIES = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
_GROUND_TRUTH_DIR = (PROJECT_ROOT / "evaluations" / "ground_truth").resolve()


def _parse_iso(value: str) -> datetime:
    cleaned = value.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _normalize_token(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _normalize_severity(level: str | None) -> SeverityLevel:
    upper = (level or "INFO").upper()
    if upper == "CRITICAL":
        return "CRITICAL"
    if upper == "ERROR":
        return "ERROR"
    if upper in {"WARNING", "WARN"}:
        return "WARNING"
    return "INFO"


def _is_path_allowed(resolved: Path) -> bool:
    try:
        resolved.relative_to(_GROUND_TRUTH_DIR)
        return False
    except ValueError:
        return True


def analyze_logs(
    log_path: Path | str | None = None,
    *,
    incident_id: str | None = None,
    request_id: str | None = None,
    severities: list[str] | None = None,
    start_time: str | None = None,
    end_time: str | None = None,
    keyword: str | None = None,
    max_entries: int = 50,
) -> ToolResult:
    """Parse structured logs, filter events, group related errors, and cite line numbers."""
    settings = load_settings()
    target_path = (
        Path(log_path)
        if log_path is not None
        else settings.resolve_path(settings.sample_app_log_dir) / "sample_app.log"
    )
    resolved = target_path.resolve()

    if not _is_path_allowed(resolved):
        return ToolResult(
            tool_name="log_analyzer",
            execution_status="blocked",
            summary="Access to isolated ground-truth directory is forbidden.",
            errors=[f"Blocked log path: {resolved}"],
        )

    if not resolved.exists() or not resolved.is_file():
        return ToolResult(
            tool_name="log_analyzer",
            execution_status="missing_input",
            summary=f"Log file not found: {resolved}",
            errors=[f"Missing or invalid log file path: {resolved}"],
        )

    severity_filter: set[str] | None = None
    if severities:
        severity_filter = {s.strip().upper() for s in severities if s.strip()}
        invalid = severity_filter - _VALID_SEVERITIES
        if invalid:
            return ToolResult(
                tool_name="log_analyzer",
                execution_status="error",
                summary="Invalid severity filter provided.",
                errors=[f"Unsupported severity levels: {sorted(invalid)}"],
            )

    try:
        start_dt = _parse_iso(start_time) if start_time else None
        end_dt = _parse_iso(end_time) if end_time else None
    except ValueError as exc:
        return ToolResult(
            tool_name="log_analyzer",
            execution_status="error",
            summary="Invalid ISO-8601 time range filter.",
            errors=[f"Invalid time filter: {exc}"],
        )

    if start_dt and end_dt and start_dt > end_dt:
        return ToolResult(
            tool_name="log_analyzer",
            execution_status="error",
            summary="start_time must be earlier than or equal to end_time.",
            errors=["Invalid time range: start_time > end_time"],
        )

    bounded_max = max(1, min(max_entries, 200))
    incident_norm = _normalize_token(incident_id) if incident_id else None
    req_filter = request_id.strip().lower() if request_id else None
    keyword_lower = keyword.strip().lower() if keyword else None

    observations: list[dict[str, Any]] = []
    evidence: list[EvidenceItem] = []
    errors: list[str] = []
    error_groups: Counter[tuple[str, str, str, str]] = Counter()
    total_lines = 0
    malformed_lines = 0

    try:
        display_path = resolved.relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        display_path = str(resolved)

    try:
        lines = resolved.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        return ToolResult(
            tool_name="log_analyzer",
            execution_status="error",
            summary=f"Failed to read log file: {resolved}",
            errors=[str(exc)],
        )

    for line_no, raw_line in enumerate(lines, start=1):
        if not raw_line.strip():
            continue
        total_lines += 1
        try:
            record = json.loads(raw_line)
            if not isinstance(record, dict):
                raise ValueError("Log line JSON must be an object.")
        except (json.JSONDecodeError, ValueError) as exc:
            malformed_lines += 1
            errors.append(f"Malformed JSON at line {line_no}: {exc}")
            continue

        level = str(record.get("level", "INFO")).upper()
        if severity_filter and level not in severity_filter:
            continue

        ts_raw = record.get("timestamp")
        if (start_dt or end_dt) and ts_raw:
            try:
                ts_dt = _parse_iso(str(ts_raw))
            except ValueError:
                malformed_lines += 1
                errors.append(f"Invalid timestamp at line {line_no}: {ts_raw}")
                continue
            if start_dt and ts_dt < start_dt:
                continue
            if end_dt and ts_dt > end_dt:
                continue
        elif (start_dt or end_dt) and not ts_raw:
            continue

        haystack_raw = json.dumps(record, ensure_ascii=False).lower()
        if req_filter and str(record.get("request_id") or "").lower() != req_filter:
            continue
        if incident_norm and incident_norm not in _normalize_token(haystack_raw):
            continue
        if keyword_lower and keyword_lower not in haystack_raw:
            continue

        safe_details = (
            redact_mapping(record["details"])
            if isinstance(record.get("details"), dict)
            else {}
        )
        tb_text = record.get("traceback")
        entry_summary = {
            "line_number": line_no,
            "timestamp": ts_raw,
            "level": level,
            "component": record.get("component"),
            "request_id": record.get("request_id"),
            "method": record.get("method"),
            "path": record.get("path"),
            "status_code": record.get("status_code"),
            "duration_ms": record.get("duration_ms"),
            "event": record.get("event"),
            "message": record.get("message"),
            "error_type": record.get("error_type"),
            "has_traceback": bool(tb_text),
            "details": safe_details,
        }

        if level in {"ERROR", "CRITICAL", "WARNING"}:
            group_key = (
                str(record.get("component") or "unknown"),
                str(record.get("event") or "unknown"),
                str(record.get("error_type") or "none"),
                str(record.get("path") or "none"),
            )
            error_groups[group_key] += 1

        if len(observations) < bounded_max:
            observations.append(entry_summary)
            evidence.append(
                EvidenceItem(
                    evidence_id=f"ev-log-{line_no}",
                    source_type="log",
                    source_ref=f"{display_path}:{line_no}",
                    summary=(
                        f"{level} {record.get('event') or 'event'} "
                        f"(status={record.get('status_code')}, request_id={record.get('request_id')}): "
                        f"{record.get('message')}"
                    ),
                    excerpt={
                       "timestamp": ts_raw,
                       "level": level,
                       "event": record.get("event"),
                       "method": record.get("method"),
                       "path": record.get("path"),
                       "error_type": record.get("error_type"),
                       "status_code": record.get("status_code"),
                       "message": record.get("message"),
                       "details": safe_details,
                       "traceback_excerpt": (
                       str(tb_text).splitlines()[-1] if tb_text else None
                      ),
                    },
                    severity=_normalize_severity(level),
                )
            )

    grouped_summary = [
        {
            "component": comp,
            "event": event,
            "error_type": err_type,
            "path": path,
            "count": count,
        }
        for (comp, event, err_type, path), count in error_groups.most_common()
    ]
    if grouped_summary:
        observations.append({"error_groups": grouped_summary})

    status = "partial" if malformed_lines > 0 else "ok"
    summary = (
        f"Scanned {total_lines} log lines in {display_path}; "
        f"matched {len(evidence)} entries and {len(grouped_summary)} warning/error groups"
        + (f" ({malformed_lines} malformed lines skipped)." if malformed_lines else ".")
    )
    return ToolResult(
        tool_name="log_analyzer",
        execution_status=status,
        summary=summary,
        observations=observations,
        evidence=evidence,
        errors=errors,
    )
