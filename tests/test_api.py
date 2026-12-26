"""Independent unit tests for tools/api_inspector.py."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Iterator

import pytest

from sample_app.app import SampleAppServer
from tools.api_inspector import inspect_api


@pytest.fixture()
def local_server(tmp_path: Path) -> Iterator[str]:
    server = SampleAppServer(
        ("127.0.0.1", 0),
        tmp_path / "api_test.db",
        tmp_path / "api_test.log",
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def test_api_inspector_valid_calls_and_evidence(local_server: str) -> None:
    r_health = inspect_api("health", base_url=local_server)
    assert r_health.execution_status == "ok"
    assert r_health.observations[0]["status_code"] == 200
    assert r_health.observations[0]["duration_ms"] >= 0
    assert r_health.evidence[0].source_ref == f"GET {local_server}/health"

    r_cust = inspect_api("customer_detail", path_params={"id": 1}, base_url=local_server)
    assert r_cust.execution_status == "ok"
    assert r_cust.observations[0]["response_body"]["customer"]["id"] == 1

    r_billing = inspect_api("billing_preview", base_url=local_server)
    assert r_billing.execution_status == "ok"
    assert r_billing.observations[0]["status_code"] == 503
    assert r_billing.evidence[0].severity == "ERROR"


def test_api_inspector_redacts_auth_header(local_server: str) -> None:
    result = inspect_api(
        "admin_audit_logs",
        headers={"Authorization": "Bearer secret-do-not-log"},
        base_url=local_server,
    )
    assert result.execution_status == "ok"
    assert result.observations[0]["status_code"] == 401
    assert "secret-do-not-log" not in result.model_dump_json()


def test_api_inspector_timeout_and_connection_error(local_server: str) -> None:
    r_timeout = inspect_api(
        "slow_sync",
        query_params={"delay": 1.2},
        base_url=local_server,
        timeout_seconds=0.3,
    )
    assert r_timeout.execution_status == "timeout"
    assert r_timeout.evidence[0].source_type == "api"

    r_conn = inspect_api("health", base_url="http://127.0.0.1:59999", timeout_seconds=3.5)
    assert r_conn.execution_status == "error"
    assert r_conn.errors


def test_api_inspector_security_blocks_external_and_unapproved(local_server: str) -> None:
    assert inspect_api("health", base_url="https://example.com").execution_status == "blocked"
    assert inspect_api("health", base_url="http://8.8.8.8:8000").execution_status == "blocked"
    assert inspect_api("not_allowed", base_url=local_server).execution_status == "blocked"
    assert (
        inspect_api(method="DELETE", path="/api/customers/1", base_url=local_server).execution_status
        == "blocked"
    )
    assert (
        inspect_api(
            "slow_sync",
            query_params={"evil": "1"},
            base_url=local_server,
        ).execution_status
        == "blocked"
    )
    assert (
        inspect_api(
            "customer_detail",
            path_params={"id": "abc"},
            base_url=local_server,
        ).execution_status
        == "error"
    )
