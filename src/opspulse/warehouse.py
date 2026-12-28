"""What the copy is for: the questions a warehouse asks it. And the rule that an old copy gives no
answers, because shipping from an old list is worse than waiting."""

import os

import psycopg
from psycopg.rows import dict_row

TO_SHIP = "status IN ('approved', 'invoiced', 'processing')"
# The shop's present time, as far as we know it.
NOW = "(SELECT max(updated_at) FROM ops.orders)"


class TooOld(Exception):
    pass


def age(conn: psycopg.Connection) -> float | None:
    """Seconds since the copy was last complete. It was when the last finished run began."""
    return conn.execute(
        "SELECT extract(epoch FROM now() - max(started_at))::float FROM ops.sync_runs WHERE status = 'done'"
    ).fetchone()[0]


def require_fresh(conn: psycopg.Connection) -> float:
    limit = float(os.environ.get("MAX_AGE_SECONDS", "120"))
    seconds = age(conn)
    if seconds is None:
        raise TooOld("The copy was never complete. Do not use it yet")
    if seconds > limit:
        raise TooOld(
            f"The copy is {seconds:.0f} seconds old and {limit:.0f} are allowed. Orders may have changed since. Do not act on it"
        )
    return seconds


def next_to_ship(conn: psycopg.Connection, limit: int = 10) -> list[dict]:
    """Paid orders that are still here, the one with the earliest promise first."""
    return (
        conn.cursor(row_factory=dict_row)
        .execute(
            f"""SELECT order_id, status, estimated_delivery_at::date AS promised_for,
                       (SELECT count(*) FROM ops.order_items WHERE order_id = o.order_id) AS items,
                       (SELECT sum(price) FROM ops.order_items WHERE order_id = o.order_id) AS value
                FROM ops.orders o WHERE {TO_SHIP} AND estimated_delivery_at >= {NOW}
                ORDER BY estimated_delivery_at, order_id LIMIT %s""",
            [limit],
        )
        .fetchall()
    )


def counts(conn: psycopg.Connection) -> dict[str, int]:
    return (
        conn.cursor(row_factory=dict_row)
        .execute(
            f"""SELECT count(*) AS orders,
                       count(*) FILTER (WHERE {TO_SHIP}) AS to_ship,
                       count(*) FILTER (WHERE {TO_SHIP} AND estimated_delivery_at < {NOW}) AS late,
                       (SELECT count(*) FROM ops.set_aside) AS set_aside
                FROM ops.orders"""
        )
        .fetchone()
    )


def find(conn: psycopg.Connection, order_id: str) -> dict | None:
    return (
        conn.cursor(row_factory=dict_row)
        .execute(
            """SELECT order_id, status, purchase_at, delivered_to_carrier_at, delivered_to_customer_at,
                      estimated_delivery_at::date AS promised_for, updated_at,
                      (SELECT json_agg(json_build_object('product_id', product_id, 'price', price::text) ORDER BY item_no)
                       FROM ops.order_items WHERE order_id = o.order_id) AS items
               FROM ops.orders o WHERE order_id = %s""",
            [order_id],
        )
        .fetchone()
    )
