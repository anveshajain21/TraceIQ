"""Tests for the TraceIQ Milestone 3 sample incident environment."""

from __future__ import annotations

import ast
import json
import sqlite3
import threading
from pathlib import Path
from typing import Iterator

import pytest
import requests

from config import PROJECT_ROOT
from sample_app.app import SampleAppServer
from sample_app.database import check_db_health, get_connection, init_database
from sample_app.generate_logs import PUBLIC_INCIDENTS, generate_sample_environment
from sample_app.runtime_config import SampleAppConfig


@pytest.fixture()
def sample_env(tmp_path: Path) -> Iterator[dict[str, object]]:
    """Run an isolated sample app instance on an ephemeral localhost port."""
    db_path = tmp_path / "sample_app.db"
    log_path = tmp_path / "logs" / "sample_app.log"
    runtime_cfg = SampleAppConfig()
    server = SampleAppServer(("127.0.0.1", 0), db_path, log_path, runtime_cfg)
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield {
            "base_url": base_url,
            "db_path": db_path,
            "log_path": log_path,
            "config": runtime_cfg,
            "server": server,
        }
    finally:
        server.shutdown()
        server.server_close()


def _read_logs(log_path: Path) -> list[dict[str, object]]:
    if not log_path.exists():
        return []
    return [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line]


def test_database_schema_and_constraints(tmp_path: Path) -> None:
    """Verify Customers, Products, and Orders enforce PK/FK/UNIQUE/CHECK/NOT NULL."""
    db_path = tmp_path / "constraints.db"
    init_database(db_path, reset=True)
    health = check_db_health(db_path)
    assert health == {"status": "ok", "customers": 5, "products": 5, "orders": 4}

    conn = get_connection(db_path)
    try:
        # UNIQUE constraint on email
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            conn.execute(
                """
                INSERT INTO customers (external_ref, full_name, email, tier, is_active, created_at)
                VALUES ('CUST-DUP', 'Dup', 'aarav.mehta@example.com', 'standard', 1, '2026-12-01T00:00:00Z')
                """
            )
        # CHECK constraint on tier
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            conn.execute(
                """
                INSERT INTO customers (external_ref, full_name, email, tier, is_active, created_at)
                VALUES ('CUST-BAD', 'Bad Tier', 'bad.tier@example.com', 'vip', 1, '2026-12-01T00:00:00Z')
                """
            )
        # FOREIGN KEY constraint on orders.customer_id
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            conn.execute(
                """
                INSERT INTO orders (order_ref, customer_id, product_id, quantity, total_cents, status, created_at)
                VALUES ('ORD-BADFK', 9999, 1, 1, 1000, 'pending', '2026-12-01T00:00:00Z')
                """
            )
        # NOT NULL constraint on orders.customer_id
        with pytest.raises(sqlite3.IntegrityError, match="NOT NULL"):
            conn.execute(
                """
                INSERT INTO orders (order_ref, customer_id, product_id, quantity, total_cents, status, created_at)
                VALUES ('ORD-NULL', NULL, 1, 1, 1000, 'pending', '2026-12-01T00:00:00Z')
                """
            )
        # CHECK constraint on orders.quantity > 0
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            conn.execute(
                """
                INSERT INTO orders (order_ref, customer_id, product_id, quantity, total_cents, status, created_at)
                VALUES ('ORD-ZERO', 1, 1, 0, 0, 'pending', '2026-12-01T00:00:00Z')
                """
            )
    finally:
        conn.close()


def test_core_endpoints_happy_paths(sample_env: dict[str, object]) -> None:
    """Verify healthy CRUD endpoints, auth success, and safe config redaction."""
    base_url = str(sample_env["base_url"])
    cfg = sample_env["config"]
    assert isinstance(cfg, SampleAppConfig)

    r_health = requests.get(f"{base_url}/health", timeout=3)
    assert r_health.status_code == 200
    assert r_health.json()["database"]["status"] == "ok"

    r_cfg = requests.get(f"{base_url}/api/config/safe", timeout=3)
    assert r_cfg.status_code == 200
    safe_cfg = r_cfg.json()["config"]
    assert safe_cfg["auth_bearer_token"] == "[REDACTED]"
    assert cfg.auth_bearer_token not in r_cfg.text

    r_customers = requests.get(f"{base_url}/api/customers", timeout=3)
    assert r_customers.status_code == 200
    assert r_customers.json()["count"] == 5

    r_one = requests.get(f"{base_url}/api/customers/1", timeout=3)
    assert r_one.status_code == 200
    assert r_one.json()["customer"]["id"] == 1

    r_missing = requests.get(f"{base_url}/api/customers/999", timeout=3)
    assert r_missing.status_code == 404

    r_create_cust = requests.post(
        f"{base_url}/api/customers",
        json={"full_name": "Neha Kapoor", "email": "neha.kapoor@example.com", "tier": "standard"},
        timeout=3,
    )
    assert r_create_cust.status_code == 201
    new_customer_id = r_create_cust.json()["customer"]["id"]

    r_products = requests.get(f"{base_url}/api/products", timeout=3)
    assert r_products.status_code == 200
    assert r_products.json()["count"] == 5

    r_create_order = requests.post(
        f"{base_url}/api/orders",
        json={"customer_id": new_customer_id, "product_id": 1, "quantity": 2},
        timeout=3,
    )
    assert r_create_order.status_code == 201
    assert r_create_order.json()["order"]["total_cents"] == 9800

    r_orders = requests.get(f"{base_url}/api/orders", timeout=3)
    assert r_orders.status_code == 200
    assert r_orders.json()["count"] == 5

    r_auth_ok = requests.get(
        f"{base_url}/api/admin/audit-logs",
        headers={"Authorization": f"Bearer {cfg.auth_bearer_token}"},
        timeout=3,
    )
    assert r_auth_ok.status_code == 200
    assert len(r_auth_ok.json()["audit_entries"]) >= 1

    r_slow_fast = requests.get(f"{base_url}/api/reports/slow-sync?delay=0.05", timeout=2)
    assert r_slow_fast.status_code == 200
    assert r_slow_fast.json()["status"] == "synced"

    r_bad_json = requests.post(
        f"{base_url}/api/orders",
        data="{not-json",
        headers={"Content-Type": "application/json"},
        timeout=3,
    )
    assert r_bad_json.status_code == 400
    assert r_bad_json.json()["error"] == "INVALID_JSON"

    r_unknown = requests.get(f"{base_url}/api/does-not-exist", timeout=3)
    assert r_unknown.status_code == 404


def test_incident_inc_001_reproduces(sample_env: dict[str, object]) -> None:
    """INC-001: Malformed quantity triggers HTTP 500 with traceback logged."""
    base_url = str(sample_env["base_url"])
    log_path = Path(str(sample_env["log_path"]))

    resp = requests.post(
        f"{base_url}/api/orders",
        json={"customer_id": 1, "product_id": 1, "quantity": "two"},
        headers={"X-Request-ID": "req-test-001"},
        timeout=3,
    )
    assert resp.status_code == 500
    assert resp.json()["error"] == "INTERNAL_SERVER_ERROR"
    assert resp.json()["error_type"] == "ValueError"

    logs = _read_logs(log_path)
    match = [entry for entry in logs if entry["request_id"] == "req-test-001"]
    assert len(match) == 1
    assert match[0]["level"] == "ERROR"
    assert match[0]["traceback"] is not None
    assert "ValueError" in str(match[0]["traceback"])


def test_incident_inc_002_reproduces(sample_env: dict[str, object]) -> None:
    """INC-002: Invalid bearer token returns HTTP 401 and masks token in logs."""
    base_url = str(sample_env["base_url"])
    log_path = Path(str(sample_env["log_path"]))

    resp = requests.get(
        f"{base_url}/api/admin/audit-logs",
        headers={
            "Authorization": "Bearer wrong-secret-token-xyz",
            "X-Request-ID": "req-test-002",
        },
        timeout=3,
    )
    assert resp.status_code == 401
    assert resp.json()["error"] == "UNAUTHORIZED"

    log_text = log_path.read_text(encoding="utf-8")
    assert "wrong-secret-token-xyz" not in log_text
    logs = _read_logs(log_path)
    match = [entry for entry in logs if entry["request_id"] == "req-test-002"]
    assert len(match) == 1
    assert match[0]["status_code"] == 401
    assert match[0]["details"]["authorization_header_masked"] == "[REDACTED]"


def test_incident_inc_003_reproduces(sample_env: dict[str, object]) -> None:
    """INC-003: Foreign key and unique violations return HTTP 409."""
    base_url = str(sample_env["base_url"])

    r_fk = requests.post(
        f"{base_url}/api/orders",
        json={"customer_id": 9999, "product_id": 1, "quantity": 1},
        timeout=3,
    )
    assert r_fk.status_code == 409
    assert r_fk.json()["error"] == "SQL_CONSTRAINT_VIOLATION"
    assert "FOREIGN KEY" in r_fk.json()["message"]

    r_uq = requests.post(
        f"{base_url}/api/customers",
        json={"full_name": "Duplicate Email", "email": "aarav.mehta@example.com"},
        timeout=3,
    )
    assert r_uq.status_code == 409
    assert r_uq.json()["error"] == "SQL_CONSTRAINT_VIOLATION"
    assert "UNIQUE" in r_uq.json()["message"]


def test_incident_inc_004_reproduces(sample_env: dict[str, object]) -> None:
    """INC-004: Slow sync endpoint causes a real client ReadTimeout."""
    base_url = str(sample_env["base_url"])
    with pytest.raises(requests.exceptions.ReadTimeout):
        requests.get(f"{base_url}/api/reports/slow-sync?delay=1.2", timeout=0.3)


def test_incident_inc_005_reproduces(sample_env: dict[str, object]) -> None:
    """INC-005: Missing billing_webhook_url triggers HTTP 503 CONFIGURATION_ERROR."""
    base_url = str(sample_env["base_url"])

    resp = requests.get(f"{base_url}/api/billing/preview", timeout=3)
    assert resp.status_code == 503
    assert resp.json()["error"] == "CONFIGURATION_ERROR"
    assert resp.json()["config_key"] == "billing_webhook_url"

    # Also verify /api/billing/preview succeeds once configured properly.
    server = sample_env["server"]
    assert isinstance(server, SampleAppServer)
    server.runtime_config.billing_webhook_url = "http://127.0.0.1:9999/webhook"
    ok_resp = requests.get(f"{base_url}/api/billing/preview", timeout=3)
    assert ok_resp.status_code == 200


def test_incident_inc_006_reproduces(sample_env: dict[str, object]) -> None:
    """INC-006: Omitted customer_id emits misleading DB error while DB stays healthy."""
    base_url = str(sample_env["base_url"])
    log_path = Path(str(sample_env["log_path"]))

    resp = requests.post(
        f"{base_url}/api/orders",
        json={"product_id": 2, "quantity": 1},
        headers={"X-Request-ID": "req-test-006"},
        timeout=3,
    )
    assert resp.status_code == 500
    assert resp.json()["error"] == "DB_PERSISTENCE_ERROR"

    # Contradicting evidence: DB health endpoint and SQLite queries remain healthy.
    health = requests.get(f"{base_url}/health", timeout=3)
    assert health.status_code == 200
    assert health.json()["database"]["status"] == "ok"

    logs = _read_logs(log_path)
    match = [entry for entry in logs if entry["request_id"] == "req-test-006"]
    assert len(match) == 1
    assert match[0]["details"]["customer_id_received"] is None
    assert "NOT NULL constraint failed: orders.customer_id" in match[0]["details"]["sqlite_error"]


def test_incident_inc_007_reproduces(sample_env: dict[str, object]) -> None:
    """INC-007: No failing signal exists locally for the vague report."""
    base_url = str(sample_env["base_url"])
    assert requests.get(f"{base_url}/health", timeout=3).status_code == 200
    assert requests.get(f"{base_url}/api/customers", timeout=3).status_code == 200
    assert requests.get(f"{base_url}/api/orders", timeout=3).status_code == 200


def test_log_generation_and_ground_truth_isolation(tmp_path: Path) -> None:
    """Verify real log generation works and ground truth is strictly isolated."""
    db_path = tmp_path / "gen.db"
    log_path = tmp_path / "logs" / "sample_app.log"
    catalog_path = tmp_path / "incidents_public.json"

    summary = generate_sample_environment(db_path, log_path, catalog_path)
    assert summary["log_lines"] >= 10
    assert summary["results"]["INC-001"] == 500
    assert summary["results"]["INC-002"] == 401
    assert summary["results"]["INC-003_fk"] == 409
    assert summary["results"]["INC-003_unique"] == 409
    assert summary["results"]["INC-004"] == "read_timeout"
    assert summary["results"]["INC-005"] == 503
    assert summary["results"]["INC-006"] == 500
    assert summary["results"]["INC-007"] == "sparse_context_only"

    # Public catalog must NOT leak ground-truth keys.
    forbidden_keys = {
        "ground_truth",
        "ground_truth_root_cause",
        "expected_status",
        "expected_diagnosis",
        "misleading_hypothesis",
        "expected_evidence_sources",
        "expected_contradicting_evidence",
    }
    catalog_data = json.loads(catalog_path.read_text(encoding="utf-8"))
    for incident in catalog_data["incidents"]:
        assert forbidden_keys.isdisjoint(incident.keys())
    assert len(PUBLIC_INCIDENTS) == 7

    # Logs must NOT contain raw demo tokens or ground-truth markers.
    raw_logs = log_path.read_text(encoding="utf-8")
    assert "wrong-demo-token" not in raw_logs
    assert "local-demo-service-token" not in raw_logs
    assert "ground_truth" not in raw_logs.lower()
    assert "misleading_hypothesis" not in raw_logs.lower()

    # No file under sample_app/ may import from evaluations/.
    for py_file in (PROJECT_ROOT / "sample_app").glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("evaluations"), py_file.name
            if isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("evaluations"), py_file.name

    # Ground-truth file lives separately under evaluations/ground_truth/.
    gt_path = PROJECT_ROOT / "evaluations" / "ground_truth" / "incidents_ground_truth.json"
    assert gt_path.exists()
    gt_data = json.loads(gt_path.read_text(encoding="utf-8"))
    gt_ids = {item["incident_id"] for item in gt_data["incidents"]}
    public_ids = {item["incident_id"] for item in catalog_data["incidents"]}
    assert gt_ids == public_ids
