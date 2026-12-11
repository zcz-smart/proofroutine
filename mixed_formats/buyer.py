"""Shared field checks and an optional buyer order reconciliation."""

import sqlite3

from field_checks.checker import Check, DIRECTORY, ID, check_fields


SITE_DIRECTORY = {
    **DIRECTORY,
    "A51": ("PL", DIRECTORY["A51"][1] | {"Lodz Cœur"}),
    "L72": ("FR", DIRECTORY["L72"][1] | {"Lyon Cœur"}),
}

BUYER_DDL = """
CREATE TABLE covered (case_id TEXT PRIMARY KEY);
CREATE TABLE orders (
    case_id TEXT REFERENCES covered(case_id), order_id TEXT, site TEXT, sku TEXT,
    quantity TEXT, unit_price TEXT, line_total TEXT, currency TEXT,
    PRIMARY KEY (case_id, order_id)
);
"""


def order_projection(rows):
    return tuple(sorted((row[0], row[1], row[4], row[5], row[6], row[7], row[8]) for row in rows))


def store_orders(path, entries):
    with sqlite3.connect(path) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.executescript(BUYER_DDL)
        connection.executemany("INSERT INTO covered VALUES (?)", [(case_id,) for case_id, _ in entries])
        connection.executemany("INSERT INTO orders VALUES (?,?,?,?,?,?,?,?)",
                               [(case_id, *row) for case_id, rows in entries for row in rows])


def orders_for(connection, case_id):
    if not connection.execute("SELECT 1 FROM covered WHERE case_id=?", (case_id,)).fetchone():
        return None
    return tuple(connection.execute("""
        SELECT order_id, site, sku, quantity, unit_price, line_total, currency
        FROM orders WHERE case_id=? ORDER BY order_id
    """, (case_id,)))


def inspect_rows(parsed, orders, *, order_id_pattern=ID):
    base = check_fields(parsed, SITE_DIRECTORY, order_id_pattern=order_id_pattern)
    if not base.ok or orders is None:
        return base
    observed = order_projection(parsed.rows)
    if tuple(row[0] for row in observed) != tuple(row[0] for row in orders):
        return Check(("buyer_order_set_mismatch",), base.registered)
    if observed != orders:
        return Check(("buyer_order_fields_mismatch",), base.registered)
    return base
