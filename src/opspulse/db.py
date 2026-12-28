"""The database: how to reach it, its tables, and the comparisons between the two sides."""

import os
from importlib.resources import files

import psycopg

EVERYTHING_OURS = (
    "ops.orders, ops.set_aside, ops.sync_state, ops.sync_runs, ops.repairs, ops.audits"
)

COPIED = {
    "orders": "TABLE provider.current_orders",
    "order_items": "SELECT i.* FROM provider.current_items i JOIN provider.current_orders USING (order_id)",
    "payments": "SELECT p.* FROM provider.payments p JOIN provider.current_orders USING (order_id)",
}

# One line per order with everything that matters about it. The partner's API promises this format.
# shortcut: a silent change to a date or a product's id alone does not show in it. Add the field
# here, on both sides, if a partner makes such changes.
LINES = """
    SELECT o.order_id, o.purchase_at::date AS day,
           concat_ws('|', o.order_id, o.status, to_char(o.updated_at, 'YYYY-MM-DD"T"HH24:MI:SS'),
               (SELECT coalesce(sum(price + freight_value), 0) FROM {items} WHERE order_id = o.order_id),
               (SELECT coalesce(sum(payment_value), 0) FROM {payments} WHERE order_id = o.order_id)) AS line
    FROM {orders} o"""
THEIR_LINES = LINES.format(
    orders="provider.current_orders", items="provider.current_items", payments="provider.payments"
)
OUR_LINES = LINES.format(orders="ops.orders", items="ops.order_items", payments="ops.payments")

# The order of the lines must not depend on the language settings of either database.
FINGERPRINTS = """
    SELECT day::text, count(*) AS orders, md5(string_agg(line, ',' ORDER BY order_id COLLATE "C")) AS fingerprint
    FROM ({lines}) AS lines GROUP BY day"""


def connect(**options) -> psycopg.Connection:
    # Compiling these queries (PostgreSQL's JIT) takes longer than running them.
    return psycopg.connect(os.environ["DATABASE_URL"], options="-c jit=off", **options)


def create_tables(conn: psycopg.Connection) -> None:
    # Only once: replacing the views under a running API could make both wait for each other.
    if conn.execute("SELECT to_regclass('ops.audits')").fetchone()[0] is None:
        conn.execute(files("opspulse").joinpath("schema.sql").read_text(encoding="utf-8"))


def differences(conn: psycopg.Connection) -> dict[str, int]:
    """Rows that are missing, extra or not equal, per table. All zero means an exact copy.
    Orders that were set aside are known to be missing and are not counted.

    An auditor's view: it looks into both systems, which the sync itself never does.
    """
    known = "WHERE order_id NOT IN (SELECT order_id FROM ops.set_aside)"
    return {
        table: conn.execute(f"""
            WITH theirs AS (SELECT * FROM ({source}) AS s {known}),
                 ours AS (SELECT * FROM ops.{table} {known})
            SELECT count(*) FROM ((TABLE theirs EXCEPT ALL TABLE ours)
                        UNION ALL (TABLE ours EXCEPT ALL TABLE theirs)) AS d""").fetchone()[0]
        for table, source in COPIED.items()
    }


def wrong_orders(conn: psycopg.Connection) -> list[tuple[str, int]]:
    """How many orders are missing, left over or not equal, per day of purchase."""
    return conn.execute(f"""
        SELECT coalesce(theirs.day, ours.day)::text, count(*)
        FROM ({THEIR_LINES}) AS theirs FULL JOIN ({OUR_LINES}) AS ours USING (order_id)
        WHERE theirs.line IS DISTINCT FROM ours.line GROUP BY 1 ORDER BY 1""").fetchall()
