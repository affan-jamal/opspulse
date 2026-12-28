"""Lets an AI agent ask about orders, through the Model Context Protocol (MCP).

An agent acts on what it reads, and it cannot see that a list is old. So every tool first checks
how old the copy is, and refuses rather than answer from an old one. The tools only read.
"""

from typing import Annotated, Any

import psycopg
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from opspulse import warehouse
from opspulse.db import connect

server = MCPServer(
    "opspulse",
    instructions="Orders of a shop, copied for its warehouse. If a tool says that the copy is too old, tell the user so. Never guess an order's state.",
)


def ask(question, *args) -> dict[str, Any]:
    try:
        with connect() as conn:
            conn.read_only = True
            seconds = warehouse.require_fresh(conn)
            return {"copy_age_seconds": round(seconds), "answer": question(conn, *args)}
    except warehouse.TooOld as problem:
        raise ToolError(str(problem)) from problem
    except psycopg.OperationalError as problem:
        raise ToolError("The copy cannot be reached, so nothing is known right now") from problem


@server.tool()
def summary() -> dict[str, Any]:
    """How many orders there are, how many wait to be shipped, and how many of those are late."""
    return ask(warehouse.counts)


@server.tool()
def next_to_ship(limit: Annotated[int, Field(ge=1, le=50)] = 10) -> dict[str, Any]:
    """Paid orders that are still in the warehouse, the earliest promised delivery date first."""
    return ask(warehouse.next_to_ship, limit)


@server.tool()
def find_order(order_id: Annotated[str, Field(min_length=32, max_length=32)]) -> dict[str, Any]:
    """State, dates and items of one order. The answer is null if there is no such order."""
    return ask(warehouse.find, order_id)
