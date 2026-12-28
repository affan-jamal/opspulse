"""`opspulse <command>`: the partner's side (load, provider), ours (sync, check, agent, desk), and
the proof (prove)."""

import argparse
import sys
import time
from pathlib import Path

import httpx
import psycopg

from opspulse.db import EVERYTHING_OURS, connect, create_tables, differences
from opspulse.sync import SyncFailed, partner, print_log, sync


def load(args) -> int:
    from opspulse.provider.load import load  # needs pandas, which the sync does not

    with connect() as conn:
        create_tables(conn)
        for table, rows in load(conn, now_at=args.now).items():
            print(f"{table:<16} {rows:>9,} rows")
        conn.execute(f"TRUNCATE {EVERYTHING_OURS} CASCADE")
    print("Our copy is empty again.")
    return 0


def provider(args) -> int:
    import uvicorn

    uvicorn.run("opspulse.provider.api:app", host=args.host, port=args.port, log_level="warning")
    return 0


def desk(args) -> int:
    import uvicorn

    uvicorn.run("opspulse.desk:app", host=args.host, port=args.port, log_level="warning")
    return 0


def agent(args) -> int:
    from opspulse.agent import server

    server.run()
    return 0


def run_sync(args) -> int:
    while True:
        try:
            with connect(autocommit=True) as conn, partner() as client:
                create_tables(conn)
                sync(conn, client, limit=args.limit, audit_every=args.audit_every)
        except (SyncFailed, psycopg.OperationalError, httpx.HTTPError) as problem:
            # The bookmark is safe, so the next round simply continues.
            if not args.every:
                print(problem, file=sys.stderr)
                return 1
            print_log("next round", after=str(problem)[:200])
        if not args.every:
            return 0
        time.sleep(args.every)


def check(args) -> int:
    with connect() as conn:
        found = differences(conn)
        aside = conn.execute("SELECT order_id, reason FROM ops.set_aside").fetchall()
    for order_id, reason in aside:
        print(f"set aside: {order_id}: {reason}")
    for table, rows in found.items():
        print(f"{table:<16} {rows:>9,} different rows")
    return 1 if any(found.values()) else 0


def run_proof(args) -> int:
    from opspulse.prove import prove

    return prove(args.kills, args.record, args.way)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="opspulse", description=__doc__)
    commands = parser.add_subparsers(required=True)

    command = commands.add_parser("load", help="fill the partner's database from the ETL's files")
    command.add_argument("--now", default="2017-01-01", help="the partner's date to start from")
    command.set_defaults(run=load)

    command = commands.add_parser("provider", help="start the partner's API")
    command.add_argument("--host", default="127.0.0.1")
    command.add_argument("--port", type=int, default=8001)
    command.set_defaults(run=provider)

    command = commands.add_parser("desk", help="the live page, with a sync that you can break")
    command.add_argument("--host", default="127.0.0.1")
    command.add_argument("--port", type=int, default=8000)
    command.set_defaults(run=desk)

    command = commands.add_parser("agent", help="lets an AI agent ask about orders (MCP, stdio)")
    command.set_defaults(run=agent)

    command = commands.add_parser("sync", help="bring our copy up to date")
    command.add_argument(
        "--every", type=float, metavar="SECONDS", help="keep going, with this pause"
    )
    command.add_argument("--limit", type=int, default=500, help="orders per page")
    command.add_argument(
        "--audit-every",
        type=float,
        default=0,
        metavar="SECONDS",
        help="how old the last comparison may get (default: compare after every sync)",
    )
    command.set_defaults(run=run_sync)

    command = commands.add_parser("check", help="compare our copy with the partner, row by row")
    command.set_defaults(run=check)

    command = commands.add_parser(
        "prove", help="empty our copy, then kill the sync again and again while it refills it"
    )
    command.add_argument("--kills", type=int, default=100)
    command.add_argument(
        "--record", type=Path, metavar="FILE", help="write what happened, for the page"
    )
    command.add_argument(
        "--way",
        choices=["opspulse", "place-first", "place-last"],
        default="opspulse",
        help="measure an ordinary sync instead: it saves its place before, or after, the orders",
    )
    command.set_defaults(run=run_proof)

    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
