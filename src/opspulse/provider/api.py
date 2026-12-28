"""The partner's API, as a shop could offer it, and the switches that make it misbehave.

GET    /v1/orders?bookmark=&limit=   the orders that changed after the bookmark, oldest change first
GET    /v1/count                     how many orders there are
GET    /v1/days?after=2017-11-01     a fingerprint of all orders bought on a day, for a month
GET    /v1/days/2017-11-24           all orders bought on that day

POST   /v1/admin/clock               moves the partner's time forward, so that orders progress
PUT    /v1/admin/faults              how often an answer goes wrong, and in which ways
POST   /v1/admin/trouble             deletes, silently corrects or breaks some orders
DELETE /v1/admin/trouble/{kind}      takes that back
"""

import asyncio
import base64
import binascii
import logging
import os
import random
import secrets
from datetime import date, datetime, timedelta
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

from opspulse.db import FINGERPRINTS, THEIR_LINES, connect

Kind = Literal["deleted", "corrected", "broken"]
Fault = Literal["busy", "error", "down", "slow", "cut"]
STATUS = {"busy": 429, "error": 500, "down": 503}


class Faults(BaseModel):
    rate: float = Field(0, ge=0, le=1)
    kinds: list[Fault] = Field(["busy", "error", "down", "slow", "cut"], min_length=1)
    slow_seconds: float = Field(3, ge=0, le=30)


class Advance(BaseModel):
    """Forward by some days, or until so many more orders were bought."""

    days: float = Field(0, ge=0, le=3650)
    orders: int = Field(0, ge=0, le=1000)


class Trouble(BaseModel):
    kind: Kind
    count: int = Field(1, ge=1, le=1000)
    among_newest: int = Field(1_000_000, ge=1)
    coming: bool = False  # the next ones to be bought, instead of any that are there


def check_key(x_api_key: Annotated[str, Header()] = "") -> None:
    if not secrets.compare_digest(x_api_key.encode(), os.environ["PROVIDER_API_KEY"].encode()):
        raise HTTPException(401, "Wrong or missing X-API-Key")


app = FastAPI(title="Partner API (simulated)", dependencies=[Depends(check_key)])
app.state.faults = Faults()
# The answers that are cut off on purpose are no news.
logging.getLogger("uvicorn.error").addFilter(
    lambda line: "shorter than Content-Length" not in str(line.exc_info)
)


@app.middleware("http")
async def misbehave(request: Request, call_next):
    faults: Faults = app.state.faults
    if request.url.path.startswith("/v1/admin") or random.random() >= faults.rate:
        return await call_next(request)
    kind = random.choice(faults.kinds)
    if kind in STATUS:
        return Response(
            status_code=STATUS[kind], headers={"Retry-After": "1"} if kind == "busy" else None
        )
    if kind == "slow":
        await asyncio.sleep(faults.slow_seconds)
        return await call_next(request)
    # cut: promises a whole answer, sends half of it and hangs up
    answer = await call_next(request)
    body = b"".join([part async for part in answer.body_iterator])
    return Response(
        body[: len(body) // 2],
        answer.status_code,
        {"Content-Length": str(len(body)), "Content-Type": "application/json"},
    )


def pack(at: datetime, order_id: str) -> str:
    return base64.urlsafe_b64encode(f"{at.isoformat()}|{order_id}".encode()).decode()


def unpack(bookmark: str) -> tuple[datetime, str]:
    try:
        at, order_id = base64.urlsafe_b64decode(bookmark).decode().split("|")
        return datetime.fromisoformat(at), order_id
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(400, "This bookmark is not one of ours") from exc


ORDERS = """
    SELECT o.*,
           (SELECT coalesce(json_agg(json_build_object('order_id', order_id, 'item_no', item_no, 'product_id', product_id,
                'seller_id', seller_id, 'price', price::text, 'freight_value', freight_value::text) ORDER BY item_no), '[]')
            FROM provider.current_items WHERE order_id = o.order_id) AS items,
           (SELECT coalesce(json_agg(json_build_object('order_id', order_id, 'payment_no', payment_no, 'payment_type', payment_type,
                'installments', installments, 'payment_value', payment_value::text) ORDER BY payment_no), '[]')
            FROM provider.payments WHERE order_id = o.order_id) AS payments
    FROM provider.current_orders o
"""


@app.get("/v1/orders")
def orders(bookmark: str = "", limit: Annotated[int, Query(ge=1, le=1000)] = 500) -> dict:
    after = unpack(bookmark) if bookmark else (datetime.min, "")
    # Pages continue after the last row seen, not at a row number: rows that move while somebody
    # is reading can then never be skipped. An order that changes again simply comes up again later.
    here = "WHERE (updated_at, order_id) > (%s, %s) ORDER BY updated_at, order_id LIMIT %s"
    with connect(row_factory=dict_row) as conn:
        page = conn.execute(ORDERS + here, [*after, limit]).fetchall()
    last = pack(page[-1]["updated_at"], page[-1]["order_id"]) if page else bookmark
    return {"orders": page, "bookmark": last, "more": len(page) == limit}


@app.get("/v1/count")
def count() -> dict:
    with connect() as conn:
        return {
            "orders": conn.execute("SELECT count(*) FROM provider.current_orders").fetchone()[0]
        }


@app.get("/v1/days")
def days(after: date = date(1970, 1, 1)) -> dict:
    """The next month after a day: one fingerprint for all orders bought on each day.

    A month at a time, so that an answer takes no longer when there are more orders.
    """
    since = "FROM provider.orders WHERE purchase_at <= (SELECT now_at FROM provider.clock) AND purchase_at >= %s"
    with connect(row_factory=dict_row) as conn:
        start = conn.execute(
            f"SELECT min(purchase_at)::date AS day {since}", [after + timedelta(days=1)]
        ).fetchone()["day"]
        if start is None:
            return {"days": [], "up_to": after, "more": False}
        end = start + timedelta(days=31)
        found = conn.execute(
            FINGERPRINTS.format(
                lines=THEIR_LINES + " WHERE o.purchase_at >= %s AND o.purchase_at < %s"
            ),
            [start, end],
        ).fetchall()
        more = conn.execute(f"SELECT EXISTS (SELECT {since}) AS more", [end]).fetchone()["more"]
    return {"days": found, "up_to": end - timedelta(days=1), "more": more}


@app.get("/v1/days/{day}")
def orders_of(day: date) -> dict:
    with connect(row_factory=dict_row) as conn:
        found = conn.execute(
            ORDERS + "WHERE purchase_at >= %s AND purchase_at < %s", [day, day + timedelta(days=1)]
        ).fetchall()
    return {"orders": found}


@app.post("/v1/admin/clock")
def advance_clock(step: Advance) -> dict:
    with connect() as conn:
        now = conn.execute(
            """UPDATE provider.clock SET now_at = greatest(
                   now_at + make_interval(secs => %s),
                   (SELECT max(purchase_at) FROM (SELECT purchase_at FROM provider.orders
                    WHERE purchase_at > now_at ORDER BY purchase_at LIMIT %s) AS coming)
               ) RETURNING now_at""",
            [step.days * 86400, step.orders],
        ).fetchone()
    if now is None:
        raise HTTPException(409, "The partner has no data yet. Run `opspulse load` first")
    return {"now_at": now[0]}


@app.put("/v1/admin/faults")
def set_faults(faults: Faults) -> Faults:
    app.state.faults = faults
    return faults


# Orders that could get into trouble: they have lines, and no trouble yet.
FREE = """EXISTS (SELECT FROM provider.order_items WHERE order_id = o.order_id)
      AND NOT EXISTS (SELECT FROM provider.trouble WHERE order_id = o.order_id)"""


@app.post("/v1/admin/trouble")
def make_trouble(trouble: Trouble) -> dict:
    chosen = f"""SELECT order_id FROM (SELECT * FROM provider.current_orders
                 ORDER BY purchase_at DESC LIMIT {trouble.among_newest}) AS o
                 WHERE {FREE} ORDER BY random()"""
    if trouble.coming:
        chosen = f"""SELECT order_id FROM provider.orders o
                     WHERE purchase_at > (SELECT now_at FROM provider.clock) AND {FREE} ORDER BY purchase_at"""
    with connect() as conn:
        made = conn.execute(
            f"INSERT INTO provider.trouble SELECT order_id, %s FROM ({chosen} LIMIT %s) AS c RETURNING order_id",
            [trouble.kind, trouble.count],
        ).fetchall()
    return {"orders": [row[0] for row in made]}


@app.delete("/v1/admin/trouble/{kind}")
def end_trouble(kind: Kind, count: Annotated[int, Query(ge=1)] = 1_000_000) -> dict:
    """Deleted orders come back and broken ones are right again, all with their old dates."""
    with connect() as conn:
        ended = conn.execute(
            """DELETE FROM provider.trouble WHERE order_id IN
               (SELECT order_id FROM provider.trouble WHERE kind = %s ORDER BY random() LIMIT %s)
               RETURNING order_id""",
            [kind, count],
        ).fetchall()
    return {"orders": [row[0] for row in ended]}
