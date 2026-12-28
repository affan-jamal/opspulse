"""The live page. It runs the real sync as a process of its own, and lets you do harm to it.

It also stands in for what is not there on a single computer: the shop's customers, who keep buying,
and the system that starts a dead process again. For the drawing it looks into both databases.
"""

import json
import os
import subprocess
import sys
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from importlib.resources import files
from typing import Literal

import httpx
import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException, Response
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from opspulse import warehouse
from opspulse.db import OUR_LINES, THEIR_LINES, connect, create_tables
from opspulse.sync import partner

SHOWN = 2200  # as many of the newest orders as the page can draw
ORDERS_A_SECOND = 6
CLOSING_DAY = "2018-08-31"  # the data ends soon after
REPAIRED_AFTER = 12  # seconds until the shop repairs a broken order

COMMANDS = {
    "opspulse": ["opspulse.cli", "sync", "--every", "0.7", "--audit-every", "5"],
    # Slowed down between its steps, so that a person can hit the moment in between.
    "ordinary": ["opspulse.ordinary", "place-first", "--every", "0.7", "--slow", "0.6"],
}
Action = Literal["kill", "fail", "recover", "delete", "correct", "break", "opspulse", "ordinary"]


class Desk:
    def __init__(self) -> None:
        self.way, self.failing, self.kills = "opspulse", False, 0
        self.process: subprocess.Popen | None = None
        self.events: deque[dict] = deque(maxlen=60)
        self.count = 0
        self.broken_since: float | None = None
        self.open = True
        self.lock = threading.Lock()

    def note(self, event: str, **details) -> None:
        with self.lock:
            self.count += 1
            self.events.append({"n": self.count, "event": event, **details})

    def keep_running(self) -> None:
        while self.open:
            self.process = subprocess.Popen(
                [sys.executable, "-m", *COMMANDS[self.way]],
                stdout=subprocess.PIPE,
                text=True,
                encoding="utf-8",
            )
            for line in self.process.stdout:
                said = json.loads(line)
                self.note(said.pop("event"), **said)
            self.process.wait()
            self.process = None
            for _ in range(25):  # what is dead is started again after a moment
                if self.open:
                    time.sleep(0.1)

    def keep_selling(self) -> None:
        with partner() as shop:
            while self.open:
                time.sleep(1)
                try:
                    with connect() as conn:
                        closed = conn.execute(
                            "SELECT now_at >= %s FROM provider.clock", [CLOSING_DAY]
                        ).fetchone()
                    if closed and not closed[0]:
                        shop.post("/v1/admin/clock", json={"orders": ORDERS_A_SECOND})
                    if self.broken_since and time.monotonic() - self.broken_since > REPAIRED_AFTER:
                        shop.delete("/v1/admin/trouble/broken").raise_for_status()
                        self.broken_since = None
                        self.note("shop", what="repaired")
                except (httpx.HTTPError, psycopg.OperationalError):
                    pass  # the shop or the database is starting: try again in a second

    def do(self, action: Action) -> None:
        if action in COMMANDS:
            self.way = action
            self.note("way", way=action)
        if action in COMMANDS or action == "kill":
            process = self.process
            if process:
                process.kill()
            if action == "kill" and process:
                self.kills += 1
                self.note("kill")
            return
        with partner() as shop:
            if action in ("fail", "recover"):
                self.failing = action == "fail"
                rate = 0.65 if self.failing else 0
                body = {"rate": rate, "kinds": ["busy", "error", "down", "cut"]}
                shop.put("/v1/admin/faults", json=body).raise_for_status()
                self.note("shop", what=action)
                return
            body = {
                "delete": {"kind": "deleted", "count": 8, "among_newest": SHOWN // 2},
                "correct": {"kind": "corrected", "count": 8, "among_newest": SHOWN // 2},
                "break": {"kind": "broken", "count": 1, "coming": True},
            }[action]
            made = shop.post("/v1/admin/trouble", json=body).raise_for_status().json()["orders"]
        if action == "break":
            self.broken_since = time.monotonic()
        self.note("shop", what=action, orders=len(made))


desk = Desk()


@asynccontextmanager
async def running(_: FastAPI):
    with connect() as conn:
        create_tables(conn)
    for work in (desk.keep_running, desk.keep_selling):
        threading.Thread(target=work, daemon=True).start()
    yield
    desk.open = False
    if desk.process:
        desk.process.kill()


def from_our_page(x_desk: str = Header("")) -> None:
    """Other websites can make a browser send requests here, but not with this header."""
    if not x_desk:
        raise HTTPException(403, "Only for the page itself")


app = FastAPI(title="OpsPulse", lifespan=running)
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=os.environ.get("DESK_HOSTS", "localhost,127.0.0.1").split(","),
)


@app.get("/api/state")
def state() -> dict:
    with connect() as conn:
        total, since, now_at = conn.execute(
            """SELECT (SELECT count(*) FROM provider.orders WHERE purchase_at <= now_at),
                      (SELECT min(purchase_at) FROM (SELECT purchase_at FROM provider.orders
                       WHERE purchase_at <= now_at ORDER BY purchase_at DESC LIMIT %s) AS newest), now_at
               FROM provider.clock""",
            [SHOWN],
        ).fetchone() or (0, None, None)
        bought = conn.execute(
            """SELECT order_id, purchase_at FROM provider.orders
               WHERE purchase_at BETWEEN %s AND %s ORDER BY purchase_at, order_id""",
            [since, now_at],
        ).fetchall()
        theirs, ours = (
            {
                row[0]: row[2].split("|")
                for row in conn.execute(f"{lines} WHERE o.purchase_at >= %s", [since])
            }
            for lines in (THEIR_LINES, OUR_LINES)
        )
        place = conn.execute("SELECT read_up_to FROM ops.sync_state").fetchone()
        place = place[0].isoformat() if place else ""
        aside = {row[0] for row in conn.execute("SELECT order_id FROM ops.set_aside")}
        result = {
            "total": total,
            "first": total - len(bought),
            "shop_time": now_at,
            "age": warehouse.age(conn),
            "shipping": warehouse.next_to_ship(conn, 6),
            **{f"count_{name}": count for name, count in warehouse.counts(conn).items()},
        }
    orders = []
    for order_id, at in bought:
        shop, copy = theirs.get(order_id), ours.get(order_id)
        # A change after our place is simply still to come. Anything else that differs is wrong.
        coming = shop is not None and shop[2] > place
        orders.append(
            {
                "id": order_id,
                "at": at,
                "shop": shop and shop[1],
                "copy": copy and copy[1],
                "wrong": shop != copy and not coming and order_id not in aside,
                "aside": order_id in aside,
            }
        )
    with desk.lock:
        events = list(desk.events)
    return {
        **result,
        "orders": orders,
        "events": events,
        "way": desk.way,
        "running": desk.process is not None,
        "failing": desk.failing,
        "kills": desk.kills,
        "closed": now_at is not None and str(now_at) >= CLOSING_DAY,
    }


class Pulled(BaseModel):
    orders: list[str] = Field(max_length=500)


@app.post("/api/pull", dependencies=[Depends(from_our_page)])
def pull(pulled: Pulled) -> None:
    """Rips orders out of our copy, behind the sync's back."""
    with connect() as conn:
        for table in ("order_items", "payments", "orders"):
            conn.execute(f"DELETE FROM ops.{table} WHERE order_id = ANY(%s)", [pulled.orders])
    desk.note("pull", orders=len(pulled.orders))


@app.post("/api/do/{action}", dependencies=[Depends(from_our_page)])
def do(action: Action) -> None:
    try:
        desk.do(action)
    except httpx.HTTPError as problem:
        raise HTTPException(502, "The shop's system is not reachable") from problem


@app.get("/health")
def health(response: Response) -> dict:
    """For a monitor: 200 while the copy is fresh, 503 when it is too old to be used."""
    try:
        with connect() as conn:
            return {"fresh": True, "age_seconds": round(warehouse.require_fresh(conn), 1)}
    except (warehouse.TooOld, psycopg.OperationalError) as problem:
        response.status_code = 503
        return {"fresh": False, "problem": str(problem)}


@app.get("/mode.js")
def mode() -> Response:
    return Response("export const live = true;\n", media_type="text/javascript")


app.mount("/", StaticFiles(directory=str(files("opspulse").joinpath("page")), html=True))
