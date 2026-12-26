"""Controlled read-only SQLite inspector executing only allowlisted queries."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from config import PROJECT_ROOT, load_settings
from tools.base import EvidenceItem, ToolResult

ALLOWED_TABLES = {"customers", "products", "orders"}
_GROUND_TRUTH_DIR = (PROJECT_ROOT / "evaluations" / "ground_truth").resolve()

ALLOWED_QUERY_NAMES = {
    "health_ping",
    "list_tables",
    "table_schema",
    "table_counts",
    "foreign_key_check",
    "recent_orders",
    "customer_by_id",
    "product_by_id",
    "orders_with_missing_refs",
    "duplicate_customer_emails",
    "inactive_customers_with_orders",
}


def _open_readonly(db_path: Path) -> sqlite3.Connection:
    uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA query_only = ON;")
    return conn


def _is_db_path_allowed(resolved: Path) -> bool:
    try:
        resolved.relative_to(_GROUND_TRUTH_DIR)
        return False
    except ValueError:
        return True


def inspect_sql(
    query_name: str,
    *,
    db_path: Path | str | None = None,
    params: dict[str, Any] | None = None,
) -> ToolResult:
    """Execute a predefined read-only SQLite investigation query."""
    if query_name not in ALLOWED_QUERY_NAMES:
        return ToolResult(
            tool_name="sql_inspector",
            execution_status="blocked",
            summary=f"Query '{query_name}' is not in the read-only allowlist.",
            errors=[
                f"Blocked unapproved SQL query identifier: {query_name!r}. "
                f"Allowed queries: {sorted(ALLOWED_QUERY_NAMES)}"
            ],
        )

    settings = load_settings()
    target_db = Path(db_path) if db_path is not None else settings.resolve_path(settings.sample_app_db_path)
    resolved_db = target_db.resolve()

    if not _is_db_path_allowed(resolved_db):
        return ToolResult(
            tool_name="sql_inspector",
            execution_status="blocked",
            summary="Access to isolated ground-truth directory is forbidden.",
            errors=[f"Blocked DB path: {resolved_db}"],
        )

    if not resolved_db.exists() or not resolved_db.is_file():
        return ToolResult(
            tool_name="sql_inspector",
            execution_status="missing_input",
            summary=f"SQLite database file not found: {resolved_db}",
            errors=[f"Missing database file: {resolved_db}"],
        )

    query_params = params or {}
    source_ref = f"sqlite://{resolved_db.name}/{query_name}"
    conn: sqlite3.Connection | None = None

    try:
        conn = _open_readonly(resolved_db)
        rows_data: list[dict[str, Any]] = []
        severity = "INFO"

        if query_name == "health_ping":
            row = conn.execute("SELECT 1 AS ok").fetchone()
            rows_data = [dict(row)]
            summary = "SQLite read-only connectivity check succeeded."

        elif query_name == "list_tables":
            rows = conn.execute(
                "SELECT name, type FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
            rows_data = [dict(r) for r in rows]
            summary = f"Found {len(rows_data)} tables in {resolved_db.name}."

        elif query_name == "table_schema":
            table = str(query_params.get("table_name", "")).strip().lower()
            if table not in ALLOWED_TABLES:
                return ToolResult(
                    tool_name="sql_inspector",
                    execution_status="blocked",
                    summary=f"Table '{table}' is not permitted for schema inspection.",
                    errors=[f"Allowed tables: {sorted(ALLOWED_TABLES)}"],
                )
            rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
            fk_rows = conn.execute(f"PRAGMA foreign_key_list({table})").fetchall()
            rows_data = [
                {
                    "table": table,
                    "columns": [dict(r) for r in rows],
                    "foreign_keys": [dict(fk) for fk in fk_rows],
                }
            ]
            source_ref = f"sqlite://{resolved_db.name}/{table}#schema"
            summary = f"Inspected schema for '{table}' ({len(rows)} columns, {len(fk_rows)} foreign keys)."

        elif query_name == "table_counts":
            counts: dict[str, int] = {}
            for table in sorted(ALLOWED_TABLES):
                counts[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            rows_data = [counts]
            summary = f"Row counts retrieved for {sorted(ALLOWED_TABLES)}."

        elif query_name == "foreign_key_check":
            rows = conn.execute("PRAGMA foreign_key_check").fetchall()
            rows_data = [dict(r) for r in rows]
            if rows_data:
                severity = "ERROR"
                summary = f"Detected {len(rows_data)} foreign-key constraint violation(s)."
            else:
                summary = "Zero foreign-key constraint violations detected."

        elif query_name == "recent_orders":
            limit = max(1, min(int(query_params.get("limit", 10)), 50))
            rows = conn.execute(
                """
                SELECT o.id, o.order_ref, o.customer_id, c.full_name AS customer_name,
                       o.product_id, p.name AS product_name, o.quantity, o.total_cents, o.status
                FROM orders o
                LEFT JOIN customers c ON c.id = o.customer_id
                LEFT JOIN products p ON p.id = o.product_id
                ORDER BY o.id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            rows_data = [dict(r) for r in rows]
            summary = f"Retrieved {len(rows_data)} recent order(s)."

        elif query_name == "customer_by_id":
            raw_id = query_params.get("customer_id")
            if raw_id is None or not str(raw_id).isdigit():
                return ToolResult(
                    tool_name="sql_inspector",
                    execution_status="error",
                    summary="customer_by_id requires numeric params['customer_id'].",
                    errors=["Missing or non-numeric customer_id."],
                )
            cid = int(raw_id)
            row = conn.execute(
                "SELECT id, external_ref, full_name, email, tier, is_active, created_at FROM customers WHERE id = ?",
                (cid,),
            ).fetchone()
            rows_data = [dict(row)] if row else []
            source_ref = f"sqlite://{resolved_db.name}/customers?id={cid}"
            if not rows_data:
                severity = "WARNING"
                summary = f"Customer id={cid} was not found in database."
            else:
                summary = f"Customer id={cid} exists and is readable."

        elif query_name == "product_by_id":
            raw_id = query_params.get("product_id")
            if raw_id is None or not str(raw_id).isdigit():
                return ToolResult(
                    tool_name="sql_inspector",
                    execution_status="error",
                    summary="product_by_id requires numeric params['product_id'].",
                    errors=["Missing or non-numeric product_id."],
                )
            pid = int(raw_id)
            row = conn.execute(
                "SELECT id, sku, name, unit_price_cents, stock_qty, is_active, created_at FROM products WHERE id = ?",
                (pid,),
            ).fetchone()
            rows_data = [dict(row)] if row else []
            source_ref = f"sqlite://{resolved_db.name}/products?id={pid}"
            if not rows_data:
                severity = "WARNING"
                summary = f"Product id={pid} was not found in database."
            else:
                summary = f"Product id={pid} exists and is readable."

        elif query_name == "orders_with_missing_refs":
            rows = conn.execute(
                """
                SELECT o.id, o.order_ref, o.customer_id, o.product_id
                FROM orders o
                LEFT JOIN customers c ON c.id = o.customer_id
                LEFT JOIN products p ON p.id = o.product_id
                WHERE c.id IS NULL OR p.id IS NULL
                """
            ).fetchall()
            rows_data = [dict(r) for r in rows]
            if rows_data:
                severity = "ERROR"
                summary = f"Found {len(rows_data)} order(s) with missing customer or product references."
            else:
                summary = "All orders reference valid customers and products."

        elif query_name == "duplicate_customer_emails":
            rows = conn.execute(
                """
                SELECT email, COUNT(*) AS count
                FROM customers
                GROUP BY email
                HAVING COUNT(*) > 1
                """
            ).fetchall()
            rows_data = [dict(r) for r in rows]
            if rows_data:
                severity = "WARNING"
                summary = f"Detected {len(rows_data)} duplicate customer email group(s)."
            else:
                summary = "No duplicate customer emails found."

        elif query_name == "inactive_customers_with_orders":
            rows = conn.execute(
                """
                SELECT c.id AS customer_id, c.email, COUNT(o.id) AS order_count
                FROM customers c
                JOIN orders o ON o.customer_id = c.id
                WHERE c.is_active = 0
                GROUP BY c.id, c.email
                """
            ).fetchall()
            rows_data = [dict(r) for r in rows]
            summary = f"Found {len(rows_data)} inactive customer(s) with existing orders."

        return ToolResult(
            tool_name="sql_inspector",
            execution_status="ok",
            summary=summary,
            observations=rows_data,
            evidence=[
                EvidenceItem(
                    evidence_id=f"ev-sql-{query_name}",
                    source_type="sql",
                    source_ref=source_ref,
                    summary=summary,
                    excerpt=rows_data[:10],
                    severity=severity,  # type: ignore[arg-type]
                )
            ],
        )
    except sqlite3.Error as exc:
        return ToolResult(
            tool_name="sql_inspector",
            execution_status="error",
            summary=f"SQLite error executing '{query_name}': {exc}",
            errors=[str(exc)],
        )
    finally:
        if conn is not None:
            conn.close()
