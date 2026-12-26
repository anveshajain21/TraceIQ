"""Independent unit tests for tools/sql_inspector.py."""

from __future__ import annotations

from pathlib import Path

from config import PROJECT_ROOT
from sample_app.database import get_connection, init_database
from tools.sql_inspector import inspect_sql


def test_sql_inspector_against_real_sample_db() -> None:
    ping = inspect_sql("health_ping")
    assert ping.execution_status == "ok"
    assert ping.observations == [{"ok": 1}]
    assert ping.evidence[0].source_ref.startswith("sqlite://sample_app.db/")

    tables = inspect_sql("list_tables")
    names = {row["name"] for row in tables.observations}
    assert {"customers", "products", "orders"}.issubset(names)

    schema = inspect_sql("table_schema", params={"table_name": "orders"})
    assert schema.execution_status == "ok"
    assert len(schema.observations[0]["foreign_keys"]) == 2

    counts = inspect_sql("table_counts")
    assert counts.observations[0] == {"customers": 5, "orders": 4, "products": 5}

    fk = inspect_sql("foreign_key_check")
    assert fk.execution_status == "ok"
    assert fk.observations == []

    missing_cust = inspect_sql("customer_by_id", params={"customer_id": 9999})
    assert missing_cust.execution_status == "ok"
    assert missing_cust.observations == []
    assert missing_cust.evidence[0].severity == "WARNING"

    orders = inspect_sql("recent_orders", params={"limit": 2})
    assert orders.execution_status == "ok"
    assert len(orders.observations) == 2

    assert inspect_sql("orders_with_missing_refs").observations == []
    assert inspect_sql("duplicate_customer_emails").observations == []


def test_sql_inspector_detects_fk_violation(tmp_path: Path) -> None:
    db_path = tmp_path / "broken_fk.db"
    init_database(db_path, reset=True)
    # Deliberately create an orphaned row with FK checks temporarily disabled
    conn = get_connection(db_path)
    try:
        conn.execute("PRAGMA foreign_keys = OFF;")
        conn.execute(
            """
            INSERT INTO orders (order_ref, customer_id, product_id, quantity, total_cents, status, created_at)
            VALUES ('ORD-ORPHAN', 9999, 1, 1, 4900, 'pending', '2026-12-06T00:00:00Z')
            """
        )
        conn.commit()
    finally:
        conn.close()

    fk = inspect_sql("foreign_key_check", db_path=db_path)
    assert fk.execution_status == "ok"
    assert len(fk.observations) == 1
    assert fk.evidence[0].severity == "ERROR"

    orphans = inspect_sql("orders_with_missing_refs", db_path=db_path)
    assert len(orphans.observations) == 1
    assert orphans.observations[0]["order_ref"] == "ORD-ORPHAN"


def test_sql_inspector_blocks_arbitrary_and_destructive_sql(tmp_path: Path) -> None:
    assert inspect_sql("DROP TABLE customers").execution_status == "blocked"
    assert inspect_sql("DELETE FROM orders").execution_status == "blocked"
    assert inspect_sql("SELECT * FROM customers").execution_status == "blocked"
    assert inspect_sql("table_schema", params={"table_name": "sqlite_master"}).execution_status == "blocked"
    assert inspect_sql("customer_by_id", params={"customer_id": "1; DROP TABLE orders"}).execution_status == "error"
    assert inspect_sql("health_ping", db_path=tmp_path / "missing.db").execution_status == "missing_input"

    gt_path = PROJECT_ROOT / "evaluations" / "ground_truth" / "incidents_ground_truth.json"
    assert inspect_sql("health_ping", db_path=gt_path).execution_status == "blocked"


def test_sql_inspector_handles_corrupt_database(tmp_path: Path) -> None:
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"not a real sqlite database file")
    result = inspect_sql("list_tables", db_path=corrupt)
    assert result.execution_status == "error"
    assert result.errors
