"""Generate deterministic sample SQLite data, real HTTP logs, and public incident catalog.

Run with:
    E:\\TraceIQ\\.venv\\Scripts\\python.exe -m sample_app.generate_logs

IMPORTANT: This module contains NO ground-truth root causes or evaluation answers.
Ground-truth records are stored separately under evaluations/ground_truth/.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import requests

from config import load_settings
from sample_app.app import SampleAppServer
from sample_app.database import init_database

PUBLIC_INCIDENTS: list[dict[str, Any]] = [
    {
        "incident_id": "INC-001",
        "title": "Order creation returns HTTP 500 on malformed quantity",
        "description": (
            "A customer integration reports receiving HTTP 500 Internal Server Error "
            "when submitting an order request to POST /api/orders with quantity=\"two\"."
        ),
        "reproduction_steps": [
            "Start the sample app: python -m sample_app.app",
            "POST http://127.0.0.1:8000/api/orders with JSON {\"customer_id\": 1, \"product_id\": 1, \"quantity\": \"two\"}",
            "Observe HTTP 500 response and inspect sample_app/sample_data/logs/sample_app.log.",
        ],
        "expected_behavior": "API validates request payload types and returns HTTP 400 with a clear error message.",
        "actual_behavior": "API returns HTTP 500 Internal Server Error with an unhandled exception in application logs.",
        "validation_test": "tests/test_sample_app.py::test_incident_inc_001_reproduces",
    },
    {
        "incident_id": "INC-002",
        "title": "Admin audit logs endpoint rejects requests with HTTP 401",
        "description": (
            "An internal support script fails when querying GET /api/admin/audit-logs "
            "and receives HTTP 401 Unauthorized."
        ),
        "reproduction_steps": [
            "Start the sample app: python -m sample_app.app",
            "GET http://127.0.0.1:8000/api/admin/audit-logs with header Authorization: Bearer wrong-demo-token",
            "Observe HTTP 401 response and warning entry in logs.",
        ],
        "expected_behavior": "Authorized callers with valid bearer credentials receive HTTP 200 and audit summary.",
        "actual_behavior": "Request is rejected with HTTP 401 UNAUTHORIZED.",
        "validation_test": "tests/test_sample_app.py::test_incident_inc_002_reproduces",
    },
    {
        "incident_id": "INC-003",
        "title": "Order and customer writes fail with HTTP 409 conflict",
        "description": (
            "Submitting an order for customer_id=9999 or creating a customer with an existing "
            "email address fails with HTTP 409."
        ),
        "reproduction_steps": [
            "Start the sample app: python -m sample_app.app",
            "POST http://127.0.0.1:8000/api/orders with JSON {\"customer_id\": 9999, \"product_id\": 1, \"quantity\": 1}",
            "Optionally POST http://127.0.0.1:8000/api/customers with duplicate email aarav.mehta@example.com.",
        ],
        "expected_behavior": "Requests reference existing entities and unique emails, succeeding with HTTP 201.",
        "actual_behavior": "Database rejects the writes and the API returns HTTP 409 SQL_CONSTRAINT_VIOLATION.",
        "validation_test": "tests/test_sample_app.py::test_incident_inc_003_reproduces",
    },
    {
        "incident_id": "INC-004",
        "title": "Report sync API request times out for clients",
        "description": (
            "Support tooling calling GET /api/reports/slow-sync repeatedly hits the "
            "client request timeout of 5 seconds."
        ),
        "reproduction_steps": [
            "Start the sample app: python -m sample_app.app",
            "GET http://127.0.0.1:8000/api/reports/slow-sync?delay=6.0 with a 5-second timeout.",
            "Observe ReadTimeout on the client side while server logs record long execution time.",
        ],
        "expected_behavior": "Endpoint completes well within the 5-second client timeout.",
        "actual_behavior": "Endpoint stalls beyond the client timeout window, causing ReadTimeout.",
        "validation_test": "tests/test_sample_app.py::test_incident_inc_004_reproduces",
    },
    {
        "incident_id": "INC-005",
        "title": "Billing preview returns HTTP 503 Service Unavailable",
        "description": (
            "Calls to GET /api/billing/preview fail immediately with HTTP 503 "
            "even though the main service health check reports ok."
        ),
        "reproduction_steps": [
            "Start the sample app: python -m sample_app.app",
            "GET http://127.0.0.1:8000/api/billing/preview",
            "Compare against GET http://127.0.0.1:8000/health and GET http://127.0.0.1:8000/api/config/safe.",
        ],
        "expected_behavior": "Endpoint returns HTTP 200 with currency and tax preview details.",
        "actual_behavior": "Endpoint returns HTTP 503 CONFIGURATION_ERROR.",
        "validation_test": "tests/test_sample_app.py::test_incident_inc_005_reproduces",
    },
    {
        "incident_id": "INC-006",
        "title": "Order creation fails with database persistence error message",
        "description": (
            "A customer reports intermittent 'Database write failed: unable to persist order. "
            "Verify database service availability.' errors when calling POST /api/orders."
        ),
        "reproduction_steps": [
            "Start the sample app: python -m sample_app.app",
            "POST http://127.0.0.1:8000/api/orders with JSON {\"product_id\": 2, \"quantity\": 1}",
            "Check GET /health, database records, and application logs for the failing request.",
        ],
        "expected_behavior": "Order creation succeeds or rejects invalid client input cleanly with HTTP 400.",
        "actual_behavior": "API returns HTTP 500 DB_PERSISTENCE_ERROR claiming a database write failure.",
        "validation_test": "tests/test_sample_app.py::test_incident_inc_006_reproduces",
    },
    {
        "incident_id": "INC-007",
        "title": "Intermittent slowdown reported on dashboard summary view",
        "description": (
            "One user reported that a dashboard summary view felt slow earlier this week. "
            "No request ID, failing endpoint, HTTP status code, or reproduction steps were provided."
        ),
        "reproduction_steps": [
            "Review existing logs in sample_app/sample_data/logs/sample_app.log.",
            "Check GET http://127.0.0.1:8000/health and GET http://127.0.0.1:8000/api/config/safe.",
        ],
        "expected_behavior": "Dashboard summary view responds consistently without noticeable delay.",
        "actual_behavior": "Single unconfirmed user report; no reproducible failure observed locally.",
        "validation_test": "tests/test_sample_app.py::test_incident_inc_007_reproduces",
    },
]


def generate_sample_environment(
    db_path: Path | None = None,
    log_path: Path | None = None,
    catalog_path: Path | None = None,
) -> dict[str, Any]:
    """Reset sample DB, execute real requests to capture logs, and write public catalog."""
    settings = load_settings()
    resolved_db = db_path or settings.resolve_path(settings.sample_app_db_path)
    resolved_log = log_path or (settings.resolve_path(settings.sample_app_log_dir) / "sample_app.log")
    resolved_catalog = catalog_path or (resolved_db.parent / "incidents_public.json")

    resolved_log.parent.mkdir(parents=True, exist_ok=True)
    if resolved_log.exists():
        resolved_log.unlink()

    init_database(resolved_db, reset=True)
    server = SampleAppServer(("127.0.0.1", 0), resolved_db, resolved_log)
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    results: dict[str, Any] = {}
    try:
        # Baseline healthy calls
        results["health"] = requests.get(f"{base_url}/health", timeout=3).status_code
        results["customers"] = requests.get(f"{base_url}/api/customers", timeout=3).status_code
        results["products"] = requests.get(f"{base_url}/api/products", timeout=3).status_code

        # INC-001: HTTP 500 due to invalid request data
        results["INC-001"] = requests.post(
            f"{base_url}/api/orders",
            json={"customer_id": 1, "product_id": 1, "quantity": "two"},
            headers={"X-Request-ID": "req-inc001-demo"},
            timeout=3,
        ).status_code

        # INC-002: Auth failure (token value never logged raw)
        results["INC-002"] = requests.get(
            f"{base_url}/api/admin/audit-logs",
            headers={
                "Authorization": "Bearer wrong-demo-token",
                "X-Request-ID": "req-inc002-demo",
            },
            timeout=3,
        ).status_code

        # INC-003: SQL constraint violations (foreign key + unique email)
        results["INC-003_fk"] = requests.post(
            f"{base_url}/api/orders",
            json={"customer_id": 9999, "product_id": 1, "quantity": 1},
            headers={"X-Request-ID": "req-inc003-fk-demo"},
            timeout=3,
        ).status_code
        results["INC-003_unique"] = requests.post(
            f"{base_url}/api/customers",
            json={"full_name": "Duplicate User", "email": "aarav.mehta@example.com"},
            headers={"X-Request-ID": "req-inc003-uq-demo"},
            timeout=3,
        ).status_code

        # INC-004: Slow upstream call triggering real client timeout (fast delay for log gen)
        try:
            requests.get(
                f"{base_url}/api/reports/slow-sync?delay=1.2",
                headers={"X-Request-ID": "req-inc004-demo"},
                timeout=0.35,
            )
            results["INC-004"] = "unexpected_200"
        except requests.exceptions.ReadTimeout:
            results["INC-004"] = "read_timeout"

        # INC-005: Billing configuration error
        results["INC-005"] = requests.get(
            f"{base_url}/api/billing/preview",
            headers={"X-Request-ID": "req-inc005-demo"},
            timeout=3,
        ).status_code

        # INC-006: Misleading DB persistence error caused by omitted customer_id
        results["INC-006"] = requests.post(
            f"{base_url}/api/orders",
            json={"product_id": 2, "quantity": 1},
            headers={"X-Request-ID": "req-inc006-demo"},
            timeout=3,
        ).status_code

        # Sparse neutral entry representing the vague INC-007 report context
        server.app_logger.log(
            level="INFO",
            component="dashboard_ui",
            event="summary_view_loaded",
            message="Dashboard summary view request completed; client did not report an error code.",
            request_id="req-inc007-sparse",
            method="GET",
            path="/health",
            status_code=200,
            duration_ms=18.4,
        )
        results["INC-007"] = "sparse_context_only"

        # Ensure the background slow-sync thread finishes logging before shutdown.
        threading.Event().wait(1.0)
    finally:
        server.shutdown()
        server.server_close()

    resolved_catalog.parent.mkdir(parents=True, exist_ok=True)
    resolved_catalog.write_text(
        json.dumps({"incidents": PUBLIC_INCIDENTS}, indent=2),
        encoding="utf-8",
    )

    line_count = len(resolved_log.read_text(encoding="utf-8").splitlines())
    return {
        "db_path": str(resolved_db),
        "log_path": str(resolved_log),
        "catalog_path": str(resolved_catalog),
        "log_lines": line_count,
        "results": results,
    }


def main() -> None:
    summary = generate_sample_environment()
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
