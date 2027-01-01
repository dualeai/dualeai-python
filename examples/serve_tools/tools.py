"""The Tools of `host.py`, which `try.py` calls by hand.

A Tool uses only its arguments and your own systems: any host can run the next call.
"""

import os
from dataclasses import dataclass
from datetime import timedelta

from dualeai import DualeAISDK, ToolContext


@dataclass
class Order:
    state: str
    readers: tuple[str, ...]


# Stands for your database. The service account supplied with an Agent has the ID of this Agent.
orders = {
    "1042": Order("shipped on 18 December", ("user:ana", f"service_account:{os.environ.get('DUALEAI_AGENT_ID')}"))
}


def declare_tools(sdk: DualeAISDK) -> None:
    @sdk.tool(description="Read the state of one order by its number.", timeout=timedelta(seconds=30))
    def read_order(order_id: str, ctx: ToolContext) -> str:
        order = orders.get(order_id)
        if order is None or ctx.started_by.id not in order.readers:
            # The same answer for an order that does not exist, so that it says nothing of the orders of others.
            return "No such order for this account."
        return order.state
