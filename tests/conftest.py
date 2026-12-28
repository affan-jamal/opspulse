"""What the tests share. Those of the sync, the page and the agent need TEST_DATABASE_URL, a server
where databases named opspulse_test_... may be created and dropped."""

import os
import shutil
import socket
import threading
import time
from pathlib import Path

import httpx
import pandas as pd
import psycopg
import pytest
import uvicorn
from psycopg.conninfo import make_conninfo

from opspulse.db import EVERYTHING_OURS, create_tables
from opspulse.etl.config import Paths
from opspulse.provider.load import load

FIXTURES = Path(__file__).parent / "fixtures" / "olist"


def hex_id(prefix: str) -> str:
    """The fixture ids: readable prefixes padded to Olist's 32-char hex format."""
    return prefix + "0" * (32 - len(prefix))


@pytest.fixture
def fixture_project(tmp_path) -> Paths:
    """A throwaway project root whose raw directory holds the fixture CSVs."""
    paths = Paths(tmp_path)
    shutil.copytree(FIXTURES, paths.raw)
    return paths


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
    with httpx.Client(base_url=server, headers={"X-API-Key": "right"}, timeout=10) as client:
        yield client
        client.put("/v1/admin/faults", json={"rate": 0})


@pytest.fixture
def conn(database):
    with psycopg.connect(database, autocommit=True) as conn:
        conn.execute(f"TRUNCATE {EVERYTHING_OURS}, provider.trouble CASCADE")
        conn.execute("UPDATE provider.clock SET now_at = '2017-01-08'")
        yield conn
