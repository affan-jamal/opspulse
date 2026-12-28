"""The sync against a real database and a real server. Needs TEST_DATABASE_URL, a server where
databases named opspulse_test_... may be created and dropped."""

import os
import socket
import threading
import time

import httpx
import pandas as pd
import psycopg
import pytest
import uvicorn
from psycopg.conninfo import make_conninfo

from opspulse import sync as syncing
from opspulse.db import EVERYTHING_OURS, create_tables, differences, wrong_orders
from opspulse.etl.config import Paths
from opspulse.provider.api import unpack
from opspulse.provider.load import load, order_versions
from opspulse.sync import SyncFailed, ask, save_page, sync, wait_before

SERVER = os.environ.get("TEST_DATABASE_URL")
needs_database = pytest.mark.skipif(not SERVER, reason="TEST_DATABASE_URL is not set")
COUNT = 120
DATABASE = f"opspulse_test_{os.getpid()}"


def quiet(event, **details):
    pass


def make_orders() -> pd.DataFrame:
    """One order every three hours. They ship, arrive or get cancelled over the following days."""
    bought = (
        pd.date_range("2017-01-01", periods=COUNT, freq="3h")
        .as_unit("us")
        .to_series(index=range(COUNT))
    )
    number = bought.index.to_series()
    shipped = (bought + pd.Timedelta(days=2)).where(number % 5 != 0)
    return pd.DataFrame(
        {
            "order_id": [f"o{n:03}" for n in number],
            "customer_id": [f"c{n:03}" for n in number],
            "order_status": ["canceled" if n % 5 == 0 else "delivered" for n in number],
            "purchase_at": bought,
            "approved_at": bought + pd.Timedelta(hours=1),
            "delivered_to_carrier_at": shipped,
            "delivered_to_customer_at": shipped + pd.Timedelta(days=4),
            "estimated_delivery_at": bought + pd.Timedelta(days=9),
        }
    )


@pytest.fixture(scope="session")
def database(tmp_path_factory):
    with psycopg.connect(SERVER, autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {DATABASE} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {DATABASE}")
        # Killed processes are tested here, not power cuts: no need to wait for the disk.
        admin.execute(f"ALTER DATABASE {DATABASE} SET synchronous_commit = off")
        url = make_conninfo(SERVER, dbname=DATABASE)
        paths = Paths(tmp_path_factory.mktemp("project"))
        paths.core.mkdir(parents=True)
        orders = make_orders()
        orders.to_parquet(paths.core / "orders.parquet")
        lines = pd.DataFrame(
            {"order_id": orders["order_id"].repeat(2), "order_item_id": [1, 2] * COUNT}
        )
        lines.assign(product_id="p", seller_id="s", price=19.99, freight_value=0.1).to_parquet(
            paths.core / "order_items.parquet"
        )
        paid = pd.DataFrame(
            {"order_id": orders["order_id"], "payment_sequence": 1, "payment_type": "credit_card"}
        )
        paid.assign(payment_installments=1, payment_value=40.18).to_parquet(
            paths.core / "payments.parquet"
        )
        with psycopg.connect(url) as conn:
            create_tables(conn)
            load(conn, paths)
        yield url
        admin.execute(f"DROP DATABASE {DATABASE} WITH (FORCE)")


@pytest.fixture(scope="session")
def server(database):
    os.environ.update(DATABASE_URL=database, PROVIDER_API_KEY="right")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config("opspulse.provider.api:app", port=port, log_level="critical")
    )
    thread = threading.Thread(target=server.run)
    thread.start()
    while not server.started:
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join()


@pytest.fixture
def client(server):
    with httpx.Client(base_url=server, headers={"X-API-Key": "right"}, timeout=0.5) as client:
        yield client
        client.put("/v1/admin/faults", json={"rate": 0})


@pytest.fixture
def conn(database):
    with psycopg.connect(database, autocommit=True) as conn:
        conn.execute(f"TRUNCATE {EVERYTHING_OURS}, provider.trouble CASCADE")
        conn.execute("UPDATE provider.clock SET now_at = '2017-01-08'")
        yield conn


def test_versions_follow_the_dates_in_the_source():
    day = [pd.Timestamp("2017-01-01") + pd.Timedelta(days=n) for n in range(4)]
    orders = pd.DataFrame(
        [
            ("shipped before approval", "delivered", day[0], day[2], day[1], day[3]),
            ("approved at once", "shipped", day[0], day[0], day[1], None),
            ("cancelled", "canceled", day[0], day[1], None, None),
        ],
        columns=[
            "order_id",
            "order_status",
            "purchase_at",
            "approved_at",
            "delivered_to_carrier_at",
            "delivered_to_customer_at",
        ],
    )
    versions = order_versions(orders)
    seen = versions.groupby("order_id")["status"].agg(list).to_dict()
    assert seen == {
        "shipped before approval": ["created", "shipped", "shipped", "delivered"],
        "approved at once": ["approved", "shipped"],
        "cancelled": ["created", "canceled"],
    }
    last = versions.drop_duplicates("order_id", keep="last")
    assert last["next_at"].isna().all() and versions["next_at"].isna().sum() == len(last)


def test_waits_grow_but_never_past_the_limit_and_the_partner_decides_first():
    assert all(
        0 <= wait_before(n, None, 0.5) <= min(20, 0.5 * 2**n) for n in range(12) for _ in range(50)
    )
    assert wait_before(0, "7", 0.5) == 7
    assert wait_before(0, "9999", 0.5) == 20
    assert wait_before(0, "Wed, 21 Oct 2026 07:28:00 GMT", 0.5) <= 0.5


@needs_database
def test_api_shows_every_order_once_and_nothing_from_the_future(client, conn):
    assert client.get("/v1/orders", headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.get("/v1/orders", params={"bookmark": "bm90IG91cnM="}).status_code == 400
    seen, bookmark, more = [], "", True
    while more:
        page = client.get("/v1/orders", params={"bookmark": bookmark, "limit": 7}).json()
        seen, bookmark, more = seen + page["orders"], page["bookmark"], page["more"]
    assert (
        len(seen) == len({order["order_id"] for order in seen}) == 57
    )  # one every 3 hours until the 8th
    dates = (
        "purchase_at",
        "approved_at",
        "delivered_to_carrier_at",
        "delivered_to_customer_at",
        "updated_at",
    )
    assert all((order[date] or "") <= "2017-01-08T00:00:00" for order in seen for date in dates)
    assert client.get("/v1/orders", params={"bookmark": bookmark}).json() == {
        "orders": [],
        "bookmark": bookmark,
        "more": False,
    }


@needs_database
def test_copy_is_exact_while_the_partner_fails_and_orders_keep_changing(client, conn, monkeypatch):
    monkeypatch.setattr(syncing, "ATTEMPTS", 100)  # giving up has a test of its own
    assert client.put(
        "/v1/admin/faults",
        json={"rate": 0.4, "slow_seconds": 0.7, "kinds": ["error", "down", "slow", "cut"]},
    ).is_success
    problems = []
    for _ in range(6):
        assert sync(
            conn,
            client,
            limit=9,
            first_wait=0.001,
            log=lambda event, **more: problems.append(more.get("problem")),
        )
        assert differences(conn) == {"orders": 0, "order_items": 0, "payments": 0}
        client.post("/v1/admin/clock", json={"days": 3})
    assert {"500", "503", "timeout", "connection lost"} <= set(problems)
    assert (
        conn.execute("SELECT count(*), sum(price) FROM ops.order_items").fetchone()[0] == 2 * COUNT
    )


def wait_for_the_lock(conn):
    """The database lets go of a dead process's lock a moment after the process is gone."""
    conn.execute("SELECT pg_advisory_lock(%s)", [syncing.ONE_AT_A_TIME])
    conn.execute("SELECT pg_advisory_unlock(%s)", [syncing.ONE_AT_A_TIME])


class DiesAt(psycopg.Connection):
    """A connection whose process dies in front of command number `at`."""

    at = 0

    def execute(self, *args, **kwargs):
        self.at -= 1
        if self.at == 0:
            self.close()
            raise KeyboardInterrupt
        return super().execute(*args, **kwargs)


@needs_database
def test_recovers_from_a_crash_at_every_command(client, conn, database):
    crashes = 0
    while True:
        conn.execute(f"TRUNCATE {EVERYTHING_OURS} CASCADE")
        victim = DiesAt.connect(database, autocommit=True)
        victim.at = crashes + 1
        try:
            sync(victim, client, limit=20, log=quiet)
            victim.close()
            break
        except KeyboardInterrupt:
            crashes += 1
        wait_for_the_lock(conn)
        copied = conn.execute("SELECT count(*) FROM ops.orders").fetchone()[0]
        lines = conn.execute("SELECT count(*) FROM ops.order_items").fetchone()[0]
        bookmark = conn.execute("SELECT bookmark FROM ops.sync_state").fetchone()
        behind_it = conn.execute(
            "SELECT count(*) FROM provider.current_orders WHERE (updated_at, order_id) <= (%s, %s)",
            unpack(bookmark[0]) if bookmark else ("-infinity", ""),
        ).fetchone()[0]
        assert copied == behind_it and lines == 2 * copied, "half a page was saved"
        sync(conn, client, limit=20, log=quiet)
        assert differences(conn) == {"orders": 0, "order_items": 0, "payments": 0}, (
            f"crash at command {crashes}"
        )
    assert crashes > 20
    assert conn.execute("SELECT status FROM ops.sync_runs ORDER BY run_id").fetchall() == [
        ("done",)
    ]


EXACT = {"orders": 0, "order_items": 0, "payments": 0}


@needs_database
def test_finds_the_changes_that_no_bookmark_can_notice(client, conn):
    sync(conn, client, log=quiet)
    for kind in ("deleted", "corrected"):
        client.post("/v1/admin/trouble", json={"kind": kind, "count": 3}).raise_for_status()
    sync(conn, client, log=quiet, audit_every=None)
    assert sum(count for _, count in wrong_orders(conn)) == 6
    sync(conn, client, log=quiet)
    assert differences(conn) == EXACT and wrong_orders(conn) == []
    client.delete("/v1/admin/trouble/deleted")  # three orders appear, with their old dates
    conn.execute("DELETE FROM ops.payments WHERE order_id = 'o007'")  # and one of ours is damaged
    sync(conn, client, log=quiet)
    assert differences(conn) == EXACT
    repairs = conn.execute("SELECT what, count(*) FROM ops.repairs GROUP BY 1 ORDER BY 1")
    assert repairs.fetchall() == [("added", 3), ("corrected", 4), ("removed", 3)]


@needs_database
def test_a_long_comparison_continues_after_a_crash_and_still_compares_everything(client, conn):
    conn.execute(
        "UPDATE provider.orders SET purchase_at = purchase_at + interval '70 days' WHERE order_id >= 'o040'"
    )
    conn.execute("UPDATE provider.clock SET now_at = '2017-04-01'")
    try:
        sync(conn, client, log=quiet)
        for table in ("order_items", "payments", "orders"):
            conn.execute(f"DELETE FROM ops.{table} WHERE order_id IN ('o001', 'o050')")
        asked = []
        get = client.get

        def dies_later(path, **more):
            asked.append((path, more["params"].get("after")))
            if len(asked) == 5:  # the second month
                raise KeyboardInterrupt
            return get(path, **more)

        client.get = dies_later
        with pytest.raises(KeyboardInterrupt):
            sync(conn, client, log=quiet)
        assert wrong_orders(conn) == [("2017-03-18", 1)]
        # Meanwhile a month goes wrong that was already compared.
        conn.execute("DELETE FROM ops.payments WHERE order_id = 'o002'")
        asked.clear()
        client.get = lambda path, **more: (
            asked.append((path, more["params"].get("after"))) or get(path, **more)
        )
        sync(conn, client, log=quiet)
        assert wrong_orders(conn) == []
        months = [after for path, after in asked if path == "/v1/days"]
        assert months[0] is not None and None in months
    finally:
        conn.execute(
            "UPDATE provider.orders SET purchase_at = purchase_at - interval '70 days' WHERE order_id >= 'o040'"
        )


@needs_database
def test_what_is_only_new_is_not_called_wrong(client, conn):
    def move_on(event, **_):
        if event == "page":  # just before the comparison
            client.post("/v1/admin/clock", json={"days": 2})

    sync(conn, client, log=move_on, limit=100)
    assert conn.execute("SELECT count(*) FROM ops.repairs").fetchone()[0] == 0
    sync(conn, client, log=quiet)
    assert differences(conn) == EXACT


@needs_database
def test_the_very_first_order_of_a_new_shop_may_arrive_during_the_comparison(client, conn):
    def open_the_shop(event, **_):
        if event == "page":
            client.post("/v1/admin/clock", json={"days": 2})

    conn.execute("UPDATE provider.clock SET now_at = '2016-12-31'")
    sync(conn, client, log=open_the_shop)
    assert conn.execute("SELECT count(*) FROM ops.orders").fetchone()[0] == 0
    sync(conn, client, log=quiet)
    assert differences(conn) == EXACT


@needs_database
def test_a_crash_during_a_repair_leaves_no_half_order(client, conn, database):
    sync(conn, client, log=quiet)
    crashes = 0
    while True:
        conn.execute("UPDATE ops.order_items SET price = price + 5 WHERE order_id < 'o003'")
        for table in ("order_items", "payments", "orders"):
            conn.execute(f"DELETE FROM ops.{table} WHERE order_id IN ('o020', 'o021')")
        victim = DiesAt.connect(database, autocommit=True)
        victim.at = crashes + 1
        try:
            sync(victim, client, log=quiet)
            victim.close()
            break
        except KeyboardInterrupt:
            crashes += 1
        wait_for_the_lock(conn)
        assert conn.execute("SELECT count(*) FROM ops.order_items").fetchone()[0] == (
            2 * conn.execute("SELECT count(*) FROM ops.orders").fetchone()[0]
        )
        sync(conn, client, log=quiet)
        assert differences(conn) == EXACT, f"crash at command {crashes}"
    assert crashes > 20


@needs_database
def test_a_broken_order_waits_aside_and_the_rest_goes_on(client, conn):
    broken = client.post("/v1/admin/trouble", json={"kind": "broken", "count": 2}).json()["orders"]
    sync(conn, client, log=quiet)
    aside = conn.execute("SELECT order_id, reason FROM ops.set_aside ORDER BY order_id").fetchall()
    assert [order_id for order_id, _ in aside] == sorted(broken)
    assert "order_items_price_check" in aside[0][1]
    assert conn.execute("SELECT count(*) FROM ops.orders").fetchone()[0] == 55
    assert differences(conn) == EXACT  # those two are known about
    client.delete("/v1/admin/trouble/broken")
    sync(conn, client, log=quiet)
    assert conn.execute("SELECT count(*) FROM ops.set_aside").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM ops.orders").fetchone()[0] == 57


@needs_database
def test_never_follows_the_partner_into_an_empty_copy(client, conn):
    sync(conn, client, log=quiet)
    client.post("/v1/admin/trouble", json={"kind": "deleted", "count": 30})
    with pytest.raises(SyncFailed, match="has 27 orders and we have 57"):
        sync(conn, client, log=quiet)
    assert conn.execute("SELECT count(*) FROM ops.orders").fetchone()[0] == 57


@needs_database
def test_a_killed_run_is_recorded_and_two_never_work_at_once(client, conn, database):
    conn.execute("INSERT INTO ops.sync_runs DEFAULT VALUES")  # what a killed run leaves behind
    with psycopg.connect(database, autocommit=True) as other:
        other.execute("SELECT pg_advisory_lock(%s)", [syncing.ONE_AT_A_TIME])
        assert sync(conn, client, log=quiet) is False
    wait_for_the_lock(conn)
    assert sync(conn, client, log=quiet) is True
    assert conn.execute("SELECT status FROM ops.sync_runs ORDER BY run_id").fetchall() == [
        ("killed",),
        ("done",),
    ]


@needs_database
def test_old_news_never_replaces_newer_news(client, conn):
    old = client.get("/v1/orders", params={"limit": 57}).json()
    client.post("/v1/admin/clock", json={"days": 30})
    sync(conn, client, log=quiet)
    save_page(conn, old)
    assert differences(conn) == {"orders": 0, "order_items": 0, "payments": 0}


@needs_database
def test_our_own_mistakes_are_not_retried_and_lasting_trouble_ends_the_run(
    client, conn, monkeypatch
):
    client.headers["X-API-Key"] = "wrong"
    with pytest.raises(SyncFailed, match="401"):
        ask(client, "/v1/orders", lambda *_, **__: pytest.fail("retried"), 0)
    client.headers["X-API-Key"] = "right"
    client.put("/v1/admin/faults", json={"rate": 1, "kinds": ["down"]})
    monkeypatch.setattr(syncing, "ATTEMPTS", 3)
    with pytest.raises(SyncFailed, match="Gave up after 3 attempts"):
        sync(conn, client, log=quiet, first_wait=0)
    assert conn.execute("SELECT status, error FROM ops.sync_runs").fetchone() == (
        "failed",
        "Gave up after 3 attempts, last problem: 503",
    )
