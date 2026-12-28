"""Kills the real sync process again and again while everything around it goes wrong, then compares.

After every kill the partner's time moves on, and some orders are deleted, corrected without a new
date, or broken. Later some deleted ones return and broken ones are repaired, again without a new
date. With `--record` the page can play what happened. `--way` measures an ordinary sync instead.
"""

import json
import os
import random
import secrets
import socket
import subprocess
import sys
import threading
import time
from datetime import date
from pathlib import Path

import httpx

from opspulse.db import EVERYTHING_OURS, connect, create_tables, differences, wrong_orders

FIRST_DAY, LAST_DAY = date(2017, 6, 1), date(2018, 10, 18)
FAULTS = {"rate": 0.2, "slow_seconds": 1.2}
TROUBLE = {"deleted": 3, "corrected": 3, "broken": 1}  # new ones after every kill
REPAIRS = ("added", "removed", "corrected")
LASTS = 10  # so many rounds later one broken order is repaired and one deleted order is back


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def start(module: str, *command: str, env: dict) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-m", f"opspulse.{module}", *command],
        env=env,
        stdout=subprocess.PIPE,
        text=True,
    )


HALF_ORDERS = """
    SELECT count(*) FROM ops.orders o
    WHERE EXISTS (SELECT FROM provider.order_items WHERE order_id = o.order_id)
      AND NOT EXISTS (SELECT FROM ops.order_items WHERE order_id = o.order_id)"""


def prove(kills: int, record: Path | None, way: str = "opspulse") -> int:
    port = free_port()
    env = {
        **os.environ,
        "PROVIDER_API_KEY": secrets.token_urlsafe(),
        "PROVIDER_BASE_URL": f"http://127.0.0.1:{port}",
        "PROVIDER_TIMEOUT_SECONDS": "1",
    }
    with connect(autocommit=True) as conn:
        create_tables(conn)
        conn.execute(f"TRUNCATE {EVERYTHING_OURS}, provider.trouble CASCADE")
        conn.execute("UPDATE provider.clock SET now_at = %s", [FIRST_DAY])

    api = start("cli", "provider", "--port", str(port), env=env)
    client = httpx.Client(
        base_url=env["PROVIDER_BASE_URL"],
        headers={"X-API-Key": env["PROVIDER_API_KEY"]},
        timeout=10,
    )
    began, events, rounds, killed, half_saved = time.monotonic(), [], 0, 0, 0
    command = ("cli", "sync") if way == "opspulse" else ("ordinary", way)

    def note(kind: str, value=None) -> None:
        events.append([round(time.monotonic() - began, 2), kind, value])

    def listen(process: subprocess.Popen, started: threading.Event) -> None:
        for line in process.stdout:
            said = json.loads(line)
            if said["event"] == "start":
                started.set()
            if said["event"] in ("start", "retry", "page", "audit", "done", "failed", "busy"):
                note(said["event"], said.get("problem") or said.get("up_to"))
            if said["event"] == "repair":
                note("repair", [said["day"], *(said.get(w, 0) for w in REPAIRS)])
            if said["event"] == "set aside":
                note("aside", len(said["orders"]))
        started.set()

    try:
        for _ in range(100):
            try:
                client.put("/v1/admin/faults", json=FAULTS).raise_for_status()
                break
            except httpx.TransportError:
                time.sleep(0.1)
        while True:
            # An ordinary sync can also die by itself, on a broken order. It gets no extra rounds.
            last = killed >= kills or (way != "opspulse" and rounds >= kills)
            if last:  # this one may finish
                client.delete("/v1/admin/trouble/broken").raise_for_status()
            process, started = start(*command, env=env), threading.Event()
            ear = threading.Thread(target=listen, args=(process, started))
            ear.start()
            if not last:
                rounds += 1
                started.wait()
                time.sleep(random.uniform(0, 2.5))
                died = process.poll() is None
                process.kill()
                process.wait()
                ear.join()
                if died:
                    killed += 1
                    note("kill")
                    with connect() as conn:
                        half_saved += conn.execute(HALF_ORDERS).fetchone()[0] > 0
                now = client.post(
                    "/v1/admin/clock", json={"days": (LAST_DAY - FIRST_DAY).days / kills}
                ).json()["now_at"]
                note("clock", now)
                for kind, count in TROUBLE.items():
                    client.post(
                        "/v1/admin/trouble", json={"kind": kind, "count": count}
                    ).raise_for_status()
                if rounds > LASTS:
                    for kind in ("broken", "deleted"):
                        client.delete(f"/v1/admin/trouble/{kind}", params={"count": 1})
            else:
                process.wait()
                ear.join()
                if process.returncode == 0:
                    break
        seconds = time.monotonic() - began
    finally:
        api.kill()
        client.close()

    with connect() as conn:
        found, wrong = differences(conn), wrong_orders(conn)
        copied = {
            table: conn.execute(f"SELECT count(*) FROM ops.{table}").fetchone()[0]
            for table in found
        }
        repaired = dict(
            conn.execute("SELECT what, count(*) FROM ops.repairs GROUP BY 1").fetchall()
        )
        # Changes per day, up to the partner's last date.
        days = conn.execute(
            "SELECT at::date, count(*) FROM provider.order_versions GROUP BY 1 ORDER BY 1"
        ).fetchall()
    retries = [value for _, kind, value in events if kind == "retry"]
    result = {
        "ran_on": date.today().isoformat(),
        "seconds": round(seconds),
        "kills": killed,
        "problems": {problem: retries.count(problem) for problem in sorted(set(retries))},
        "copied": copied,
        "different": found,
        "repaired": repaired,
        "wrong_orders": sum(count for _, count in wrong),
        "kills_that_left_half_orders": half_saved,
    }
    print(json.dumps(result, indent=2))
    if record:
        old = json.loads(record.read_text(encoding="utf-8")) if record.exists() else {}
        ordinary = old.get("ordinary", {})
        if way == "opspulse":
            old = {
                **result,
                "first_day": FIRST_DAY,
                "days": [[str(day), count] for day, count in days],
                "events": events,
            }
        else:
            ordinary[way] = {**result, "wrong_days": wrong}
        record.write_text(
            json.dumps({**old, "ordinary": ordinary}, separators=(",", ":"), default=str) + "\n",
            encoding="utf-8",
        )
    return 1 if any(found.values()) else 0
