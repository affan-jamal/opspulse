"""The live page and the agent, against the same real database and shop as the sync's tests."""

import asyncio
import os

import pytest
from fastapi.testclient import TestClient
from mcp.client import Client
from psycopg.conninfo import make_conninfo

from opspulse import agent, desk
from opspulse.sync import sync
from test_sync import client, conn, database, needs_database, quiet, server  # noqa: F401

pytestmark = needs_database


@pytest.fixture
def page(conn, client):  # noqa: F811
    os.environ["PROVIDER_BASE_URL"] = str(client.base_url)
    desk.desk = desk.Desk()
    # Without `with`, so that nothing sells or copies in the background.
    return TestClient(desk.app, base_url="http://localhost", headers={"X-Desk": "1"})


def shown(page):
    return page.get("/api/state").raise_for_status().json()


def test_the_page_tells_what_is_new_from_what_is_wrong(page, client, conn):  # noqa: F811
    sync(conn, client, log=quiet)
    state = shown(page)
    assert (state["total"], state["first"], len(state["orders"])) == (57, 0, 57)
    assert not any(order["wrong"] for order in state["orders"])
    client.post("/v1/admin/clock", json={"orders": 5})
    assert [o["copy"] for o in shown(page)["orders"][57:]] == [None] * 5
    assert not any(order["wrong"] for order in shown(page)["orders"])
    pulled = [order["id"] for order in state["orders"][:3]]
    page.post("/api/pull", json={"orders": pulled}).raise_for_status()
    assert [o["id"] for o in shown(page)["orders"] if o["wrong"]] == pulled
    sync(conn, client, log=quiet)
    assert not any(order["wrong"] for order in shown(page)["orders"])


def test_a_broken_order_that_is_still_to_come(page, client, conn):  # noqa: F811
    sync(conn, client, log=quiet)
    page.post("/api/do/break").raise_for_status()
    client.post("/v1/admin/clock", json={"orders": 3})
    sync(conn, client, log=quiet)
    assert [order["aside"] for order in shown(page)["orders"][57:]] == [True, False, False]


def test_only_our_own_page_can_do_harm(page):
    del page.headers["X-Desk"]
    assert page.post("/api/do/kill").status_code == 403
    assert page.post("/api/pull", json={"orders": ["o001"]}).status_code == 403
    assert page.get("/api/state", headers={"Host": "elsewhere.example"}).status_code == 400
    assert "live = true" in page.get("/mode.js").text


def ask_agent(tool, **arguments):
    async def ask():
        async with Client(agent.server) as asking:
            return await asking.call_tool(tool, arguments)

    return asyncio.run(ask())


def test_an_agent_gets_fresh_orders_or_a_clear_no(page, client, conn, monkeypatch):  # noqa: F811
    assert "never complete" in str(ask_agent("summary").content)
    assert page.get("/health").status_code == 503
    sync(conn, client, log=quiet)
    assert page.get("/health").status_code == 200
    answer = ask_agent("next_to_ship", limit=3)
    assert not answer.is_error and len(answer.structured_content["answer"]) == 3
    assert ask_agent("summary").structured_content["answer"]["orders"] == 57
    conn.execute("UPDATE ops.sync_runs SET started_at = started_at - interval '10 minutes'")
    refusal = ask_agent("next_to_ship")
    assert refusal.is_error and "seconds old and 120 are allowed" in str(refusal.content)
    assert page.get("/health").json()["fresh"] is False
    monkeypatch.setenv("DATABASE_URL", make_conninfo(os.environ["DATABASE_URL"], dbname="nowhere"))
    assert "cannot be reached" in str(ask_agent("summary").content)
