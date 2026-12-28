"""Keeps our copy of the partner's orders equal to the partner's, whatever goes wrong on the way.

1. Pages. A page of orders and the bookmark behind it are saved in one transaction. However this
   process dies, the copy is always exactly as far as the bookmark says.
2. The audit. Some changes carry no new date: an order is deleted, or corrected by hand. No bookmark
   can notice them. So both sides are compared, one fingerprint per day, and days that differ are
   fetched again.
"""

import json
import os
import random
import time
from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import psycopg

from opspulse.db import FINGERPRINTS, OUR_LINES

ATTEMPTS = 8
LONGEST_WAIT = 20.0
MOST_THAT_CAN_VANISH = 0.1  # of all orders, in one audit
ONE_AT_A_TIME = 7_265_001  # any number, as long as every sync uses the same one

Log = Callable[..., None]


class SyncFailed(Exception):
    pass


def print_log(event: str, **details) -> None:
    now = datetime.now(UTC).isoformat(timespec="milliseconds")
    print(json.dumps({"at": now, "event": event, **details}, default=str), flush=True)


def wait_before(attempt: int, retry_after: str | None, first_wait: float) -> float:
    """What the partner asks for. Otherwise a random time below a limit that doubles every time,
    so that many clients do not all come back at the same moment."""
    if retry_after and retry_after.isdecimal():
        return min(float(retry_after), LONGEST_WAIT)
    return random.uniform(0, min(LONGEST_WAIT, first_wait * 2**attempt))


def ask(client: httpx.Client, path: str, log: Log, first_wait: float, **params) -> tuple[dict, int]:
    """The partner's answer, and how many times it had to be asked again."""
    for attempt in range(ATTEMPTS):
        retry_after = None
        try:
            answer = client.get(path, params=params)
            if answer.is_success:
                return answer.json(), attempt
            problem, retry_after = str(answer.status_code), answer.headers.get("Retry-After")
            if answer.status_code != 429 and answer.status_code < 500:
                # Our own mistake, such as a wrong key. Asking again cannot help.
                raise SyncFailed(f"The partner refused the request: {problem} {answer.text[:200]}")
        except httpx.TimeoutException:
            problem = "timeout"
        except (httpx.TransportError, json.JSONDecodeError):
            problem = "connection lost"
        wait = wait_before(attempt, retry_after, first_wait)
        log("retry", problem=problem, attempt=attempt + 1, wait=round(wait, 2))
        time.sleep(wait)
    raise SyncFailed(f"Gave up after {ATTEMPTS} attempts, last problem: {problem}")


SAVE_ORDERS = """
    INSERT INTO ops.orders AS mine
    SELECT * FROM jsonb_populate_recordset(NULL::ops.orders, %s::jsonb)
    ON CONFLICT (order_id) DO UPDATE SET
        customer_id = excluded.customer_id,
        status = excluded.status,
        purchase_at = excluded.purchase_at,
        approved_at = excluded.approved_at,
        delivered_to_carrier_at = excluded.delivered_to_carrier_at,
        delivered_to_customer_at = excluded.delivered_to_customer_at,
        estimated_delivery_at = excluded.estimated_delivery_at,
        updated_at = excluded.updated_at
    WHERE %s OR excluded.updated_at >= mine.updated_at  -- old news never replaces newer news
    RETURNING order_id
"""


def write(conn: psycopg.Connection, orders: list[dict], whatever_date: bool = False) -> None:
    saved = [row[0] for row in conn.execute(SAVE_ORDERS, [json.dumps(orders), whatever_date])]
    kept = [order for order in orders if order["order_id"] in set(saved)]
    for table, field in (("order_items", "items"), ("payments", "payments")):
        rows = [row for order in kept for row in order[field]]
        conn.execute(f"DELETE FROM ops.{table} WHERE order_id = ANY(%s)", [saved])
        conn.execute(
            f"INSERT INTO ops.{table} SELECT * FROM jsonb_populate_recordset(NULL::ops.{table}, %s::jsonb)",
            [json.dumps(rows)],
        )
    conn.execute("DELETE FROM ops.set_aside WHERE order_id = ANY(%s)", [saved])


def store(conn: psycopg.Connection, orders: list[dict], whatever_date: bool = False) -> list[str]:
    """Saves every order that fits our tables and sets the others aside. Returns those others.

    One bad order fails the whole list, so the list is halved until the bad one is alone.
    """
    if not orders:
        return []
    try:
        with conn.transaction():
            write(conn, orders, whatever_date)
        return []
    except (psycopg.IntegrityError, psycopg.DataError) as problem:
        if len(orders) == 1:
            conn.execute(
                """INSERT INTO ops.set_aside (order_id, reason, payload) VALUES (%s, %s, %s)
                   ON CONFLICT (order_id) DO UPDATE SET reason = excluded.reason, payload = excluded.payload""",
                [orders[0]["order_id"], problem.diag.message_primary, json.dumps(orders[0])],
            )
            return [orders[0]["order_id"]]
    half = len(orders) // 2
    return store(conn, orders[:half], whatever_date) + store(conn, orders[half:], whatever_date)


def save_bookmark(conn: psycopg.Connection, page: dict) -> None:
    conn.execute(
        """INSERT INTO ops.sync_state AS mine (bookmark, read_up_to) VALUES (%s, %s)
           ON CONFLICT (only_row) DO UPDATE SET bookmark = excluded.bookmark,
               read_up_to = coalesce(excluded.read_up_to, mine.read_up_to)""",
        [page["bookmark"], page["orders"][-1]["updated_at"] if page["orders"] else None],
    )


def save_page(conn: psycopg.Connection, page: dict) -> list[str]:
    """The orders and the bookmark, both or neither. Returns the orders that were set aside."""
    with conn.transaction():
        aside = store(conn, page["orders"])
        save_bookmark(conn, page)
    return aside


def repair_day(conn: psycopg.Connection, day: str, orders: list[dict]) -> dict[str, int]:
    """Puts right what no page can bring any more. Returns how many orders that were."""
    ids = [order["order_id"] for order in orders]
    # What changed a moment ago is not wrong: the next page brings it.
    read_up_to = conn.execute("SELECT read_up_to FROM ops.sync_state").fetchone()[0]
    orders = [o for o in orders if read_up_to and o["updated_at"] <= read_up_to.isoformat()]
    that_day = "purchase_at >= %(day)s::date AND purchase_at < %(day)s::date + 1"
    lines = f"SELECT order_id, line FROM ({OUR_LINES} WHERE {that_day}) AS lines"
    with conn.transaction():
        before = dict(conn.execute(lines, {"day": day}).fetchall())
        gone = [order_id for order_id in before if order_id not in set(ids)]
        for table in ("order_items", "payments", "orders"):
            conn.execute(f"DELETE FROM ops.{table} WHERE order_id = ANY(%s)", [gone])
        conn.execute(
            "DELETE FROM ops.set_aside WHERE left(payload->>'purchase_at', 10) = %s AND order_id <> ALL(%s)",
            [day, ids],
        )
        store(conn, orders, whatever_date=True)
        after = dict(conn.execute(lines, {"day": day}).fetchall())
        done = {
            "removed": gone,
            "added": [order_id for order_id in after if order_id not in before],
            "corrected": [i for i in after if i in before and after[i] != before[i]],
        }
        for what, changed in done.items():
            conn.execute(
                "INSERT INTO ops.repairs (order_id, what) SELECT unnest(%s::text[]), %s",
                [changed, what],
            )
    return {what: len(changed) for what, changed in done.items() if changed}


def audit(conn: psycopg.Connection, client: httpx.Client, log: Log, first_wait: float) -> None:
    """Compares both sides month by month, in a circle.

    It starts where the last one was cut off, so that every month gets its turn however often we are
    killed. But it only counts as done once it is back there: what was compared before the cut can
    have changed since.
    """
    has = ask(client, "/v1/count", log, first_wait)[0]["orders"]
    have = conn.execute("SELECT count(*) FROM ops.orders").fetchone()[0]
    if has < have * (1 - MOST_THAT_CAN_VANISH):
        # More likely a fault on their side than a clear-out. Never follow it into an empty copy.
        raise SyncFailed(f"The partner has {has} orders and we have {have}. Nothing was removed")
    cut = conn.execute("SELECT compared_up_to::text FROM ops.sync_state").fetchone()[0]
    after, second_part = cut, cut is None
    compared, wrong = set(), 0
    while True:
        since = {"after": after} if after else {}
        month = ask(client, "/v1/days", log, first_wait, **since)[0]
        more = month["more"]
        theirs = {day["day"]: day["fingerprint"] for day in month["days"]}
        ours = {
            day: fingerprint
            for day, _, fingerprint in conn.execute(
                FINGERPRINTS.format(
                    lines=OUR_LINES
                    + " WHERE o.purchase_at >= %s::date + 1 AND o.purchase_at < %s::date + 1"
                ),
                [after or "-infinity", month["up_to"] if more else "infinity"],
            )
        }
        for day in sorted(theirs.keys() | ours.keys()):
            if theirs.get(day) == ours.get(day):
                continue
            answer = ask(client, f"/v1/days/{day}", log, first_wait)[0]
            repaired = repair_day(conn, day, answer["orders"])
            if repaired:
                wrong += 1
                log("repair", day=day, **repaired)
        compared |= theirs.keys()
        after = month["up_to"] if more else None  # after the last month comes the first
        conn.execute("UPDATE ops.sync_state SET compared_up_to = %s", [after])
        if second_part and (after is None or (cut and after >= cut)):
            break
        second_part = second_part or after is None
    conn.execute(
        "INSERT INTO ops.audits (days, days_different) VALUES (%s, %s)", [len(compared), wrong]
    )
    log("audit", days=len(compared), different=wrong)


def partner() -> httpx.Client:
    return httpx.Client(
        base_url=os.environ["PROVIDER_BASE_URL"],
        headers={"X-API-Key": os.environ["PROVIDER_API_KEY"]},
        timeout=float(os.environ.get("PROVIDER_TIMEOUT_SECONDS", "10")),
    )


def sync(
    conn: psycopg.Connection,
    client: httpx.Client,
    limit: int = 500,
    log: Log = print_log,
    first_wait: float = 0.5,
    audit_every: float | None = 0,
    save: Callable[[psycopg.Connection, dict], list[str]] = save_page,
) -> bool:
    """Brings the copy up to date, from wherever the last run stopped. False if another one is at work.

    `conn` must be in autocommit mode, so that every page is a transaction of its own.
    The audit runs if the last one is `audit_every` seconds old, and never if that is None.
    """
    # The database drops this lock by itself when our connection ends, even if we are killed.
    if not conn.execute("SELECT pg_try_advisory_lock(%s)", [ONE_AT_A_TIME]).fetchone()[0]:
        log("busy", reason="another sync is running")
        return False
    try:
        # We hold the lock, so a run that still says "running" died.
        conn.execute(
            "UPDATE ops.sync_runs SET status = 'killed', finished_at = now() WHERE status = 'running'"
        )
        for table, column in (("sync_runs", "started_at"), ("audits", "finished_at")):
            conn.execute(f"DELETE FROM ops.{table} WHERE {column} < now() - interval '30 days'")
        run_id = conn.execute(
            "INSERT INTO ops.sync_runs DEFAULT VALUES RETURNING run_id"
        ).fetchone()[0]
        state = conn.execute("SELECT bookmark FROM ops.sync_state").fetchone()
        bookmark, more = state[0] if state else "", True
        log("start", run=run_id, resumed=bool(state))
        try:
            while more:
                page, retries = ask(
                    client, "/v1/orders", log, first_wait, bookmark=bookmark, limit=limit
                )
                aside = save(conn, page)
                bookmark, more = page["bookmark"], page["more"]
                conn.execute(
                    "UPDATE ops.sync_runs SET pages = pages + 1, orders = orders + %s, retries = retries + %s WHERE run_id = %s",
                    [len(page["orders"]), retries, run_id],
                )
                log(
                    "page",
                    orders=len(page["orders"]),
                    up_to=page["orders"][-1]["updated_at"] if page["orders"] else None,
                )
                if aside:
                    log("set aside", orders=aside)
            if (
                audit_every is not None
                and conn.execute(
                    "SELECT coalesce(max(finished_at) < now() - make_interval(secs => %s), true) FROM ops.audits",
                    [audit_every],
                ).fetchone()[0]
            ):
                audit(conn, client, log, first_wait)
        except Exception as problem:
            conn.execute(
                "UPDATE ops.sync_runs SET status = 'failed', finished_at = now(), error = %s WHERE run_id = %s",
                [str(problem)[:500], run_id],
            )
            log("failed", run=run_id, error=str(problem)[:500])
            raise
        conn.execute(
            "UPDATE ops.sync_runs SET status = 'done', finished_at = now() WHERE run_id = %s",
            [run_id],
        )
        log("done", run=run_id)
        return True
    finally:
        if not conn.closed:
            conn.execute("SELECT pg_advisory_unlock(%s)", [ONE_AT_A_TIME])
