"""Independent unit tests for tools/log_analyzer.py."""

from __future__ import annotations

import json
from pathlib import Path

from config import PROJECT_ROOT
from tools.log_analyzer import analyze_logs


def test_analyze_real_sample_log_and_filters() -> None:
    result = analyze_logs(severities=["ERROR"])
    assert result.tool_name == "log_analyzer"
    assert result.execution_status == "ok"
    assert len(result.evidence) >= 4
    for ev in result.evidence:
        assert ev.source_type == "log"
        assert "sample_app.log:" in ev.source_ref
        line_no = int(ev.source_ref.rsplit(":", 1)[1])
        assert line_no >= 1

    # Incident filter matches INC-001 -> req-inc001-demo with traceback excerpt
    inc1 = analyze_logs(incident_id="INC-001")
    assert inc1.execution_status == "ok"
    assert len(inc1.evidence) == 1
    assert inc1.evidence[0].excerpt["error_type"] == "ValueError"
    assert inc1.observations[0]["has_traceback"] is True


def test_analyze_log_missing_file(tmp_path: Path) -> None:
    result = analyze_logs(tmp_path / "does_not_exist.log")
    assert result.execution_status == "missing_input"
    assert result.errors


def test_analyze_log_malformed_lines(tmp_path: Path) -> None:
    bad_log = tmp_path / "mixed.log"
    valid_entry = json.dumps(
        {
            "timestamp": "2026-12-26T10:00:00+00:00",
            "level": "ERROR",
            "component": "orders_api",
            "event": "order_failed",
            "request_id": "req-1",
            "message": "Simulated failure",
        }
    )
    bad_log.write_text(f"{valid_entry}\n{{not valid json\n[1, 2, 3]\n", encoding="utf-8")

    result = analyze_logs(bad_log)
    assert result.execution_status == "partial"
    assert len(result.evidence) == 1
    assert result.evidence[0].source_ref.endswith(":1")
    assert len(result.errors) == 2


def test_analyze_log_invalid_filters_and_time_range(tmp_path: Path) -> None:
    log_file = tmp_path / "time.log"
    entries = [
        {
            "timestamp": "2026-12-26T09:00:00Z",
            "level": "INFO",
            "event": "early",
            "message": "early",
        },
        {
            "timestamp": "2026-12-26T11:00:00Z",
            "level": "WARNING",
            "event": "late",
            "message": "late",
        },
    ]
    log_file.write_text("\n".join(json.dumps(e) for e in entries), encoding="utf-8")

    r_range = analyze_logs(
        log_file,
        start_time="2026-12-26T10:00:00Z",
        end_time="2026-12-26T12:00:00Z",
    )
    assert r_range.execution_status == "ok"
    assert len(r_range.evidence) == 1
    assert r_range.evidence[0].excerpt["event"] == "late"

    assert analyze_logs(log_file, severities=["NO_SUCH_LEVEL"]).execution_status == "error"
    assert analyze_logs(log_file, start_time="not-a-timestamp").execution_status == "error"
    assert (
        analyze_logs(
            log_file,
            start_time="2026-12-26T12:00:00Z",
            end_time="2026-12-26T10:00:00Z",
        ).execution_status
        == "error"
    )


def test_analyze_log_blocks_ground_truth_directory() -> None:
    gt_file = PROJECT_ROOT / "evaluations" / "ground_truth" / "incidents_ground_truth.json"
    result = analyze_logs(gt_file)
    assert result.execution_status == "blocked"
