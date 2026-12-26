"""Lightweight stdlib HTTP sample application exposing reproducible incidents.

Run locally with:
    E:\\TraceIQ\\.venv\\Scripts\\python.exe -m sample_app.app
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
import traceback
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from config import load_settings, redact_mapping
from sample_app.database import check_db_health, get_connection, init_database
from sample_app.runtime_config import SampleAppConfig

_CUSTOMER_BY_ID_RE = re.compile(r"^/api/customers/(\d+)$")


class JsonLineLogger:
    """Thread-safe structured JSON Lines logger that avoids exposing secrets."""

    def __init__(self, log_path: Path, service_name: str) -> None:
        self.log_path = log_path
        self.service_name = service_name
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._logger = logging.getLogger(f"traceiq.sample_app.{id(self)}")
        self._logger.setLevel(logging.INFO)
        self._logger.propagate = False

    def log(
        self,
        *,
        level: str,
        component: str,
        event: str,
        message: str,
        request_id: str | None = None,
        method: str | None = None,
        path: str | None = None,
        status_code: int | None = None,
        duration_ms: float | None = None,
        error_type: str | None = None,
        tb: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Append one structured JSON log entry to the log file."""
        record: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": level.upper(),
            "service": self.service_name,
            "component": component,
            "request_id": request_id,
            "method": method,
            "path": path,
            "status_code": status_code,
            "duration_ms": round(duration_ms, 2) if duration_ms is not None else None,
            "event": event,
            "message": message,
            "error_type": error_type,
            "traceback": tb,
            "details": redact_mapping(details) if details else {},
        }
        line = json.dumps(record, ensure_ascii=False)
        with self._lock:
            with self.log_path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        return record


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _mask_token_value(raw_header: str | None) -> str:
    """Return a safe masked summary of an Authorization header value."""
    if not raw_header:
        return "<missing>"
    parts = raw_header.strip().split(" ", 1)
    if len(parts) != 2:
        return "<malformed_header>"
    scheme, token = parts[0], parts[1].strip()
    if len(token) <= 4:
        return f"{scheme} ****"
    return f"{scheme} ****{token[-4:]}"


class SampleAppServer(ThreadingHTTPServer):
    """ThreadingHTTPServer carrying explicit database, log, and runtime config state."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        db_path: Path,
        log_path: Path,
        runtime_config: SampleAppConfig | None = None,
    ) -> None:
        host = server_address[0]
        if host not in {"127.0.0.1", "localhost"}:
            raise ValueError("SampleAppServer must bind strictly to 127.0.0.1 or localhost.")
        self.db_path = db_path
        self.runtime_config = runtime_config or SampleAppConfig()
        self.app_logger = JsonLineLogger(log_path, self.runtime_config.service_name)
        init_database(self.db_path, reset=False)
        super().__init__(server_address, SampleAppRequestHandler)


class SampleAppRequestHandler(BaseHTTPRequestHandler):
    """HTTP handler implementing simulated support/commerce API endpoints."""

    server: SampleAppServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        """Suppress noisy stderr access logs; structured logs go to JsonLineLogger."""
        return

    def _begin_request(self) -> tuple[str, float]:
        request_id = self.headers.get("X-Request-ID") or f"req-{uuid.uuid4().hex[:10]}"
        return request_id, time.perf_counter()

    def _send_json(
        self,
        status_code: int,
        payload: dict[str, Any],
        request_id: str,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Request-ID", request_id)
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # Client closed the connection early (e.g. during timeout tests).
            return

    def _read_json_body(self) -> dict[str, Any]:
        content_length = int(self.headers.get("Content-Length", "0"))
        if content_length == 0:
            return {}
        raw = self.rfile.read(content_length)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Request body must be a JSON object.")
        return data

    def do_GET(self) -> None:  # noqa: N802
        request_id, start = self._begin_request()
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        try:
            if path == "/health":
                self._handle_health(request_id, start, path)
                return
            if path == "/api/config/safe":
                self._handle_safe_config(request_id, start, path)
                return
            if path == "/api/customers":
                self._handle_list_customers(request_id, start, path)
                return
            customer_match = _CUSTOMER_BY_ID_RE.match(path)
            if customer_match:
                self._handle_get_customer(int(customer_match.group(1)), request_id, start, path)
                return
            if path == "/api/products":
                self._handle_list_products(request_id, start, path)
                return
            if path == "/api/orders":
                self._handle_list_orders(request_id, start, path)
                return
            if path == "/api/admin/audit-logs":
                self._handle_admin_audit_logs(request_id, start, path)
                return
            if path == "/api/reports/slow-sync":
                self._handle_slow_sync(query, request_id, start, path)
                return
            if path == "/api/billing/preview":
                self._handle_billing_preview(request_id, start, path)
                return

            elapsed = (time.perf_counter() - start) * 1000
            self.server.app_logger.log(
                level="WARNING",
                component="router",
                event="route_not_found",
                message=f"No route registered for GET {path}",
                request_id=request_id,
                method="GET",
                path=path,
                status_code=404,
                duration_ms=elapsed,
            )
            self._send_json(404, {"error": "NOT_FOUND", "message": f"Unknown path: {path}"}, request_id)
        except Exception as exc:  # pragma: no cover - defensive fallback
            self._handle_unexpected_error("GET", path, exc, request_id, start)

    def do_POST(self) -> None:  # noqa: N802
        request_id, start = self._begin_request()
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            try:
                body = self._read_json_body()
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
                elapsed = (time.perf_counter() - start) * 1000
                self.server.app_logger.log(
                    level="WARNING",
                    component="http_parser",
                    event="invalid_json_body",
                    message=f"Failed to parse JSON body: {exc}",
                    request_id=request_id,
                    method="POST",
                    path=path,
                    status_code=400,
                    duration_ms=elapsed,
                    error_type=type(exc).__name__,
                )
                self._send_json(
                    400,
                    {"error": "INVALID_JSON", "message": str(exc)},
                    request_id,
                )
                return

            if path == "/api/customers":
                self._handle_create_customer(body, request_id, start, path)
                return
            if path == "/api/orders":
                self._handle_create_order(body, request_id, start, path)
                return

            elapsed = (time.perf_counter() - start) * 1000
            self._send_json(404, {"error": "NOT_FOUND", "message": f"Unknown path: {path}"}, request_id)
            self.server.app_logger.log(
                level="WARNING",
                component="router",
                event="route_not_found",
                message=f"No route registered for POST {path}",
                request_id=request_id,
                method="POST",
                path=path,
                status_code=404,
                duration_ms=elapsed,
            )
        except Exception as exc:
            self._handle_unexpected_error("POST", path, exc, request_id, start)

    def _handle_health(self, request_id: str, start: float, path: str) -> None:
        db_status = check_db_health(self.server.db_path)
        elapsed = (time.perf_counter() - start) * 1000
        payload = {
            "status": "ok",
            "service": self.server.runtime_config.service_name,
            "environment": self.server.runtime_config.environment,
            "database": db_status,
            "timestamp": _now_iso(),
        }
        self.server.app_logger.log(
            level="INFO",
            component="health",
            event="health_check_ok",
            message="Health check succeeded; SQLite database is operational.",
            request_id=request_id,
            method="GET",
            path=path,
            status_code=200,
            duration_ms=elapsed,
            details={"db_status": db_status["status"], "orders_count": db_status["orders"]},
        )
        self._send_json(200, payload, request_id)

    def _handle_safe_config(self, request_id: str, start: float, path: str) -> None:
        safe_cfg = self.server.runtime_config.to_safe_dict()
        elapsed = (time.perf_counter() - start) * 1000
        self.server.app_logger.log(
            level="INFO",
            component="config",
            event="safe_config_read",
            message="Returned redacted runtime configuration.",
            request_id=request_id,
            method="GET",
            path=path,
            status_code=200,
            duration_ms=elapsed,
        )
        self._send_json(200, {"config": safe_cfg}, request_id)

    def _handle_list_customers(self, request_id: str, start: float, path: str) -> None:
        conn = get_connection(self.server.db_path)
        try:
            rows = conn.execute(
                "SELECT id, external_ref, full_name, email, tier, is_active, created_at FROM customers ORDER BY id"
            ).fetchall()
            customers = [dict(row) for row in rows]
        finally:
            conn.close()
        elapsed = (time.perf_counter() - start) * 1000
        self.server.app_logger.log(
            level="INFO",
            component="customers_api",
            event="customers_listed",
            message=f"Returned {len(customers)} customer records.",
            request_id=request_id,
            method="GET",
            path=path,
            status_code=200,
            duration_ms=elapsed,
        )
        self._send_json(200, {"customers": customers, "count": len(customers)}, request_id)

    def _handle_get_customer(self, customer_id: int, request_id: str, start: float, path: str) -> None:
        conn = get_connection(self.server.db_path)
        try:
            row = conn.execute(
                "SELECT id, external_ref, full_name, email, tier, is_active, created_at FROM customers WHERE id = ?",
                (customer_id,),
            ).fetchone()
        finally:
            conn.close()
        elapsed = (time.perf_counter() - start) * 1000
        if row is None:
            self.server.app_logger.log(
                level="WARNING",
                component="customers_api",
                event="customer_not_found",
                message=f"Customer id={customer_id} not found.",
                request_id=request_id,
                method="GET",
                path=path,
                status_code=404,
                duration_ms=elapsed,
            )
            self._send_json(404, {"error": "CUSTOMER_NOT_FOUND", "customer_id": customer_id}, request_id)
            return
        self.server.app_logger.log(
            level="INFO",
            component="customers_api",
            event="customer_fetched",
            message=f"Fetched customer id={customer_id}.",
            request_id=request_id,
            method="GET",
            path=path,
            status_code=200,
            duration_ms=elapsed,
        )
        self._send_json(200, {"customer": dict(row)}, request_id)

    def _handle_create_customer(
        self, body: dict[str, Any], request_id: str, start: float, path: str
    ) -> None:
        full_name = body.get("full_name")
        email = body.get("email")
        tier = body.get("tier", "standard")
        external_ref = body.get("external_ref") or f"CUST-{uuid.uuid4().hex[:6].upper()}"

        if not full_name or not email:
            elapsed = (time.perf_counter() - start) * 1000
            self.server.app_logger.log(
                level="WARNING",
                component="customers_api",
                event="customer_validation_failed",
                message="Missing required customer fields (full_name or email).",
                request_id=request_id,
                method="POST",
                path=path,
                status_code=400,
                duration_ms=elapsed,
                details={"received_keys": sorted(body.keys())},
            )
            self._send_json(
                400,
                {"error": "VALIDATION_ERROR", "message": "full_name and email are required."},
                request_id,
            )
            return

        conn = get_connection(self.server.db_path)
        try:
            cursor = conn.execute(
                """
                INSERT INTO customers (external_ref, full_name, email, tier, is_active, created_at)
                VALUES (?, ?, ?, ?, 1, ?)
                """,
                (external_ref, full_name, email, tier, _now_iso()),
            )
            conn.commit()
            new_id = cursor.lastrowid
            row = conn.execute(
                "SELECT id, external_ref, full_name, email, tier, is_active, created_at FROM customers WHERE id = ?",
                (new_id,),
            ).fetchone()
        except sqlite3.IntegrityError as exc:
            elapsed = (time.perf_counter() - start) * 1000
            self.server.app_logger.log(
                level="ERROR",
                component="customers_api",
                event="sql_constraint_violation",
                message=f"Customer insert rejected by SQLite constraint: {exc}",
                request_id=request_id,
                method="POST",
                path=path,
                status_code=409,
                duration_ms=elapsed,
                error_type=type(exc).__name__,
                details={"email": email, "tier": tier, "external_ref": external_ref},
            )
            self._send_json(
                409,
                {
                    "error": "SQL_CONSTRAINT_VIOLATION",
                    "message": str(exc),
                },
                request_id,
            )
            return
        finally:
            conn.close()

        elapsed = (time.perf_counter() - start) * 1000
        self.server.app_logger.log(
            level="INFO",
            component="customers_api",
            event="customer_created",
            message=f"Created customer id={new_id}.",
            request_id=request_id,
            method="POST",
            path=path,
            status_code=201,
            duration_ms=elapsed,
        )
        self._send_json(201, {"customer": dict(row)}, request_id)

    def _handle_list_products(self, request_id: str, start: float, path: str) -> None:
        conn = get_connection(self.server.db_path)
        try:
            rows = conn.execute(
                "SELECT id, sku, name, unit_price_cents, stock_qty, is_active, created_at FROM products ORDER BY id"
            ).fetchall()
            products = [dict(row) for row in rows]
        finally:
            conn.close()
        elapsed = (time.perf_counter() - start) * 1000
        self.server.app_logger.log(
            level="INFO",
            component="products_api",
            event="products_listed",
            message=f"Returned {len(products)} product records.",
            request_id=request_id,
            method="GET",
            path=path,
            status_code=200,
            duration_ms=elapsed,
        )
        self._send_json(200, {"products": products, "count": len(products)}, request_id)

    def _handle_list_orders(self, request_id: str, start: float, path: str) -> None:
        conn = get_connection(self.server.db_path)
        try:
            rows = conn.execute(
                """
                SELECT
                    o.id, o.order_ref, o.customer_id, c.full_name AS customer_name,
                    o.product_id, p.sku AS product_sku, p.name AS product_name,
                    o.quantity, o.total_cents, o.status, o.created_at
                FROM orders o
                JOIN customers c ON c.id = o.customer_id
                JOIN products p ON p.id = o.product_id
                ORDER BY o.id
                """
            ).fetchall()
            orders = [dict(row) for row in rows]
        finally:
            conn.close()
        elapsed = (time.perf_counter() - start) * 1000
        self.server.app_logger.log(
            level="INFO",
            component="orders_api",
            event="orders_listed",
            message=f"Returned {len(orders)} order records.",
            request_id=request_id,
            method="GET",
            path=path,
            status_code=200,
            duration_ms=elapsed,
        )
        self._send_json(200, {"orders": orders, "count": len(orders)}, request_id)

    def _handle_create_order(
        self, body: dict[str, Any], request_id: str, start: float, path: str
    ) -> None:
        customer_id = body.get("customer_id")
        product_id = body.get("product_id")
        raw_quantity = body.get("quantity")
        order_ref = body.get("order_ref") or f"ORD-{uuid.uuid4().hex[:6].upper()}"

        # Intentional bug for INC-001: unguarded int() / arithmetic on invalid request data
        # lets TypeError or ValueError bubble up to the HTTP 500 handler with a real traceback.
        if raw_quantity is None:
            raise KeyError("Missing required numeric field 'quantity' during order pricing.")
        quantity = int(raw_quantity)

        conn = get_connection(self.server.db_path)
        try:
            product_row = conn.execute(
                "SELECT id, unit_price_cents, stock_qty FROM products WHERE id = ?",
                (product_id,),
            ).fetchone()
            unit_price_cents = product_row["unit_price_cents"] if product_row else 0
            total_cents = quantity * unit_price_cents if quantity > 0 else 0

            cursor = conn.execute(
                """
                INSERT INTO orders (
                    order_ref, customer_id, product_id, quantity, total_cents, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, 'pending', ?)
                """,
                (order_ref, customer_id, product_id, quantity, total_cents, _now_iso()),
            )
            conn.commit()
            order_id = cursor.lastrowid
            created = conn.execute(
                "SELECT * FROM orders WHERE id = ?", (order_id,)
            ).fetchone()
        except sqlite3.IntegrityError as exc:
            elapsed = (time.perf_counter() - start) * 1000
            err_msg = str(exc)
            # Intentional misleading error symptom when customer_id is NULL (INC-006):
            # the API returns a vague database-availability message while logging the
            # actual request payload and SQLite NOT NULL constraint error.
            if "NOT NULL constraint failed: orders.customer_id" in err_msg:
                self.server.app_logger.log(
                    level="ERROR",
                    component="orders_api",
                    event="order_persistence_failed",
                    message=(
                        "Database write failed while inserting order; check database availability. "
                        f"SQLite error: {err_msg}"
                    ),
                    request_id=request_id,
                    method="POST",
                    path=path,
                    status_code=500,
                    duration_ms=elapsed,
                    error_type=type(exc).__name__,
                    details={
                        "payload": body,
                        "sqlite_error": err_msg,
                        "customer_id_received": customer_id,
                    },
                )
                self._send_json(
                    500,
                    {
                        "error": "DB_PERSISTENCE_ERROR",
                        "message": "Database write failed: unable to persist order. Verify database service availability.",
                        "request_id": request_id,
                    },
                    request_id,
                )
                return

            self.server.app_logger.log(
                level="ERROR",
                component="orders_api",
                event="sql_constraint_violation",
                message=f"Order insert rejected by SQLite constraint: {err_msg}",
                request_id=request_id,
                method="POST",
                path=path,
                status_code=409,
                duration_ms=elapsed,
                error_type=type(exc).__name__,
                details={"payload": body, "sqlite_error": err_msg},
            )
            self._send_json(
                409,
                {
                    "error": "SQL_CONSTRAINT_VIOLATION",
                    "message": err_msg,
                    "request_id": request_id,
                },
                request_id,
            )
            return
        finally:
            conn.close()

        elapsed = (time.perf_counter() - start) * 1000
        self.server.app_logger.log(
            level="INFO",
            component="orders_api",
            event="order_created",
            message=f"Created order id={order_id} ref={order_ref}.",
            request_id=request_id,
            method="POST",
            path=path,
            status_code=201,
            duration_ms=elapsed,
            details={"order_id": order_id, "customer_id": customer_id, "product_id": product_id},
        )
        self._send_json(201, {"order": dict(created)}, request_id)

    def _handle_admin_audit_logs(self, request_id: str, start: float, path: str) -> None:
        auth_header = self.headers.get("Authorization")
        expected = f"Bearer {self.server.runtime_config.auth_bearer_token}"
        elapsed = (time.perf_counter() - start) * 1000

        if auth_header != expected:
            reason = "missing_authorization_header" if not auth_header else "invalid_bearer_token"
            self.server.app_logger.log(
                level="WARNING",
                component="auth",
                event="authentication_failed",
                message=f"Unauthorized request to {path}: {reason}.",
                request_id=request_id,
                method="GET",
                path=path,
                status_code=401,
                duration_ms=elapsed,
                error_type="AuthenticationError",
                details={
                    "reason": reason,
                    "authorization_header_masked": _mask_token_value(auth_header),
                },
            )
            self._send_json(
                401,
                {
                    "error": "UNAUTHORIZED",
                    "message": "Invalid or missing bearer authorization token.",
                    "reason": reason,
                    "request_id": request_id,
                },
                request_id,
                extra_headers={"WWW-Authenticate": "Bearer"},
            )
            return

        self.server.app_logger.log(
            level="INFO",
            component="admin_audit",
            event="audit_logs_accessed",
            message="Authorized read of admin audit summary.",
            request_id=request_id,
            method="GET",
            path=path,
            status_code=200,
            duration_ms=elapsed,
        )
        self._send_json(
            200,
            {
                "audit_entries": [
                    {"event": "db_initialized", "actor": "system", "status": "ok"},
                    {"event": "health_monitor_enabled", "actor": "system", "status": "ok"},
                ]
            },
            request_id,
        )

    def _handle_slow_sync(
        self, query: dict[str, list[str]], request_id: str, start: float, path: str
    ) -> None:
        raw_delay = query.get("delay", [str(self.server.runtime_config.slow_sync_default_delay_seconds)])[0]
        try:
            requested_delay = float(raw_delay)
        except ValueError:
            elapsed = (time.perf_counter() - start) * 1000
            self._send_json(
                400,
                {"error": "INVALID_DELAY", "message": "delay query parameter must be numeric."},
                request_id,
            )
            self.server.app_logger.log(
                level="WARNING",
                component="reports_sync",
                event="invalid_delay_param",
                message=f"Non-numeric delay parameter received: {raw_delay}",
                request_id=request_id,
                method="GET",
                path=path,
                status_code=400,
                duration_ms=elapsed,
            )
            return

        delay = max(0.0, min(requested_delay, self.server.runtime_config.max_simulated_delay_seconds))
        self.server.app_logger.log(
            level="WARNING" if delay >= 1.0 else "INFO",
            component="reports_sync",
            event="upstream_sync_started",
            message=f"Starting report sync job with simulated upstream latency of {delay:.2f}s.",
            request_id=request_id,
            method="GET",
            path=path,
            details={"simulated_delay_seconds": delay},
        )
        time.sleep(delay)
        elapsed = (time.perf_counter() - start) * 1000
        self.server.app_logger.log(
            level="WARNING" if delay >= 5.0 else "INFO",
            component="reports_sync",
            event="upstream_sync_completed",
            message=f"Report sync job finished in {elapsed:.1f}ms.",
            request_id=request_id,
            method="GET",
            path=path,
            status_code=200,
            duration_ms=elapsed,
            details={"simulated_delay_seconds": delay},
        )
        self._send_json(
            200,
            {"status": "synced", "simulated_delay_seconds": delay, "duration_ms": round(elapsed, 2)},
            request_id,
        )

    def _handle_billing_preview(self, request_id: str, start: float, path: str) -> None:
        webhook_url = self.server.runtime_config.billing_webhook_url.strip()
        elapsed = (time.perf_counter() - start) * 1000
        if not webhook_url or not webhook_url.startswith(("http://", "https://")):
            self.server.app_logger.log(
                level="ERROR",
                component="billing",
                event="configuration_error",
                message="Billing preview failed: required config key 'billing_webhook_url' is missing or invalid.",
                request_id=request_id,
                method="GET",
                path=path,
                status_code=503,
                duration_ms=elapsed,
                error_type="ConfigurationError",
                details={
                    "config_key": "billing_webhook_url",
                    "configured_value": webhook_url,
                },
            )
            self._send_json(
                503,
                {
                    "error": "CONFIGURATION_ERROR",
                    "message": "Billing integration is unavailable due to missing or invalid configuration.",
                    "config_key": "billing_webhook_url",
                    "request_id": request_id,
                },
                request_id,
            )
            return

        self.server.app_logger.log(
            level="INFO",
            component="billing",
            event="billing_preview_ok",
            message="Billing preview computed successfully.",
            request_id=request_id,
            method="GET",
            path=path,
            status_code=200,
            duration_ms=elapsed,
        )
        self._send_json(
            200,
            {
                "currency_code": self.server.runtime_config.currency_code,
                "tax_rate_percent": self.server.runtime_config.tax_rate_percent,
                "billing_webhook_configured": True,
            },
            request_id,
        )

    def _handle_unexpected_error(
        self, method: str, path: str, exc: Exception, request_id: str, start: float
    ) -> None:
        elapsed = (time.perf_counter() - start) * 1000
        tb_text = traceback.format_exc()
        self.server.app_logger.log(
            level="ERROR",
            component="orders_api" if path == "/api/orders" else "server",
            event="unhandled_exception",
            message=f"Unhandled {type(exc).__name__}: {exc}",
            request_id=request_id,
            method=method,
            path=path,
            status_code=500,
            duration_ms=elapsed,
            error_type=type(exc).__name__,
            tb=tb_text,
        )
        self._send_json(
            500,
            {
                "error": "INTERNAL_SERVER_ERROR",
                "message": "An unexpected error occurred while processing the request.",
                "error_type": type(exc).__name__,
                "request_id": request_id,
            },
            request_id,
        )


def create_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    db_path: Path | None = None,
    log_path: Path | None = None,
    runtime_config: SampleAppConfig | None = None,
) -> SampleAppServer:
    """Create a configured SampleAppServer instance without starting the loop."""
    settings = load_settings()
    resolved_db = db_path or settings.resolve_path(settings.sample_app_db_path)
    resolved_log = log_path or (settings.resolve_path(settings.sample_app_log_dir) / "sample_app.log")
    return SampleAppServer((host, port), resolved_db, resolved_log, runtime_config)


def main() -> None:
    """Start the local TraceIQ sample HTTP server."""
    settings = load_settings()
    server = create_server(host=settings.sample_app_host, port=settings.sample_app_port)
    print(f"TraceIQ Sample App listening on http://{server.server_address[0]}:{server.server_address[1]}")
    print(f"Database: {server.db_path}")
    print(f"Structured log: {server.app_logger.log_path}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down TraceIQ Sample App...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
