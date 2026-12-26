"""SQLite schema and deterministic seed data for the TraceIQ sample application."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    external_ref TEXT NOT NULL UNIQUE,
    full_name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    tier TEXT NOT NULL CHECK (tier IN ('free', 'standard', 'enterprise')),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sku TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    unit_price_cents INTEGER NOT NULL CHECK (unit_price_cents > 0),
    stock_qty INTEGER NOT NULL CHECK (stock_qty >= 0),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_ref TEXT NOT NULL UNIQUE,
    customer_id INTEGER NOT NULL,
    product_id INTEGER NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    total_cents INTEGER NOT NULL CHECK (total_cents >= 0),
    status TEXT NOT NULL CHECK (status IN ('pending', 'confirmed', 'cancelled')),
    created_at TEXT NOT NULL,
    FOREIGN KEY (customer_id) REFERENCES customers (id) ON DELETE RESTRICT,
    FOREIGN KEY (product_id) REFERENCES products (id) ON DELETE RESTRICT
);
"""

SEED_CUSTOMERS: list[tuple[Any, ...]] = [
    ("CUST-1001", "Aarav Mehta", "aarav.mehta@example.com", "enterprise", 1, "2026-11-01T09:00:00Z"),
    ("CUST-1002", "Priya Nair", "priya.nair@example.com", "standard", 1, "2026-11-03T10:15:00Z"),
    ("CUST-1003", "Rohan Kulkarni", "rohan.k@example.com", "free", 1, "2026-11-05T12:30:00Z"),
    ("CUST-1004", "Maya Verma", "maya.verma@example.com", "enterprise", 1, "2026-11-10T14:45:00Z"),
    ("CUST-1005", "Liam Chen", "liam.chen@example.com", "standard", 0, "2026-11-14T16:20:00Z"),
]

SEED_PRODUCTS: list[tuple[Any, ...]] = [
    ("SKU-API-01", "API Analytics Pack", 4900, 100, 1, "2026-10-15T08:00:00Z"),
    ("SKU-SSO-02", "SSO Identity Connector", 12900, 50, 1, "2026-10-16T08:30:00Z"),
    ("SKU-LOG-03", "Extended Log Retention", 7900, 80, 1, "2026-10-18T09:00:00Z"),
    ("SKU-BOT-04", "Support Triage Assistant", 19900, 25, 1, "2026-10-20T11:00:00Z"),
    ("SKU-WHK-05", "Webhook Reliability Tier", 5900, 60, 1, "2026-10-22T13:00:00Z"),
]

SEED_ORDERS: list[tuple[Any, ...]] = [
    ("ORD-5001", 1, 1, 2, 9800, "confirmed", "2026-12-01T10:00:00Z"),
    ("ORD-5002", 2, 3, 1, 7900, "confirmed", "2026-12-02T11:20:00Z"),
    ("ORD-5003", 1, 4, 1, 19900, "pending", "2026-12-04T15:10:00Z"),
    ("ORD-5004", 4, 2, 2, 25800, "confirmed", "2026-12-05T09:40:00Z"),
]


def get_connection(db_path: Path) -> sqlite3.Connection:
    """Open a SQLite connection with foreign-key enforcement enabled."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=5.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_database(db_path: Path, reset: bool = False) -> None:
    """Create schema and deterministically seed Customers, Products, and Orders."""
    if reset and db_path.exists():
        db_path.unlink()

    conn = get_connection(db_path)
    try:
        conn.executescript(SCHEMA_SQL)
        customer_count = conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
        if customer_count == 0:
            conn.executemany(
                """
                INSERT INTO customers (external_ref, full_name, email, tier, is_active, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                SEED_CUSTOMERS,
            )
        product_count = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        if product_count == 0:
            conn.executemany(
                """
                INSERT INTO products (sku, name, unit_price_cents, stock_qty, is_active, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                SEED_PRODUCTS,
            )
        order_count = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        if order_count == 0:
            conn.executemany(
                """
                INSERT INTO orders (
                    order_ref, customer_id, product_id, quantity, total_cents, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                SEED_ORDERS,
            )
        conn.commit()
    finally:
        conn.close()


def check_db_health(db_path: Path) -> dict[str, Any]:
    """Run a lightweight read-only connectivity check against SQLite."""
    conn = get_connection(db_path)
    try:
        customers = conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
        products = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        orders = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        return {
            "status": "ok",
            "customers": customers,
            "products": products,
            "orders": orders,
        }
    finally:
        conn.close()
