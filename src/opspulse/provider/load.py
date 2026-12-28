"""Fills the partner's database from the checked files of the ETL."""

import pandas as pd
import psycopg

from opspulse.etl.config import PATHS, Paths

STAGES = {
    "purchase_at": "created",
    "approved_at": "approved",
    "delivered_to_carrier_at": "shipped",
    "delivered_to_customer_at": "delivered",
}


def order_versions(orders: pd.DataFrame) -> pd.DataFrame:
    """Every state an order went through, from the dates in the source.

    The source has no date for a cancellation, so the final status counts from the last date
    that is known. Nothing is made up.
    """
    steps = pd.concat(
        orders[["order_id", column]].rename(columns={column: "at"}).assign(stage=stage)
        for stage, column in enumerate(STAGES)
    ).dropna(subset="at")
    steps = steps.sort_values(["order_id", "at", "stage"], ignore_index=True)
    # Some parcels left before the payment was approved: a later date never moves an order back.
    steps["stage"] = steps.groupby("order_id")["stage"].cummax()
    steps = steps.drop_duplicates(["order_id", "at"], keep="last")
    steps["next_at"] = steps.groupby("order_id")["at"].shift(-1)
    status = steps["stage"].map(dict(enumerate(STAGES.values())))
    final = steps["order_id"].map(orders.set_index("order_id")["order_status"])
    steps["status"] = status.where(steps["next_at"].notna(), final)
    return steps[["order_id", "at", "next_at", "status"]]


def _copy(conn: psycopg.Connection, table: str, df: pd.DataFrame) -> None:
    into = f"COPY provider.{table} ({', '.join(df.columns)}) FROM STDIN (FORMAT csv)"
    with conn.cursor().copy(into) as copy:
        copy.write(df.to_csv(index=False, header=False))


def load(conn: psycopg.Connection, paths: Paths = PATHS, now_at: str = "2017-01-01") -> dict:
    """Replaces everything the partner has, and sets its clock. All or nothing."""
    core = {
        name: pd.read_parquet(paths.core / f"{name}.parquet")
        for name in ("orders", "order_items", "payments")
    }
    items = core["order_items"].rename(columns={"order_item_id": "item_no"})
    payments = core["payments"].rename(
        columns={"payment_sequence": "payment_no", "payment_installments": "installments"}
    )
    tables = {
        "orders": core["orders"][["order_id", "customer_id", *STAGES, "estimated_delivery_at"]],
        "order_versions": order_versions(core["orders"]),
        "order_items": items[
            ["order_id", "item_no", "product_id", "seller_id", "price", "freight_value"]
        ],
        "payments": payments[
            ["order_id", "payment_no", "payment_type", "installments", "payment_value"]
        ],
    }
    with conn.transaction():
        conn.execute("TRUNCATE provider.orders, provider.clock CASCADE")
        conn.execute("INSERT INTO provider.clock (now_at) VALUES (%s)", [now_at])
        for table, df in tables.items():
            _copy(conn, table, df)
    return {table: len(df) for table, df in tables.items()}
