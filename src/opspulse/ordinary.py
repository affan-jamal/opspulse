"""The same sync without its safety nets, to measure what they are worth.

Used by `opspulse prove --way ...` and by the switch on the page, never by the real sync. It asks
the partner just as patiently. But every statement is saved by itself, as in most first versions,
and nothing is compared afterwards.
"""

import argparse
import sys
import time

import httpx
import psycopg

from opspulse.db import connect, create_tables
from opspulse.sync import SyncFailed, partner, save_bookmark, sync, write

slow = 0.0


def place_first(conn: psycopg.Connection, page: dict) -> list[str]:
    save_bookmark(conn, page)
    time.sleep(slow)
    write(conn, page["orders"])
    return []


def place_last(conn: psycopg.Connection, page: dict) -> list[str]:
    write(conn, page["orders"])
    save_bookmark(conn, page)
    return []


WAYS = {"place-first": place_first, "place-last": place_last}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("way", choices=WAYS)
    parser.add_argument("--limit", type=int, default=500)
    parser.add_argument("--every", type=float, help="keep going, with this pause")
    parser.add_argument("--slow", type=float, default=0, help="a pause between the two steps")
    args = parser.parse_args()
    global slow
    slow = args.slow
    try:
        with connect(autocommit=True) as conn, partner() as client:
            create_tables(conn)
            while True:
                sync(conn, client, limit=args.limit, audit_every=None, save=WAYS[args.way])
                if not args.every:
                    break
                time.sleep(args.every)
    except (SyncFailed, psycopg.Error, httpx.HTTPError) as problem:
        print(problem, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
