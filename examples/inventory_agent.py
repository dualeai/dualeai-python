# /// script
# requires-python = ">=3.11"
# dependencies = ["dualeai~=0.6.0", "pydantic~=2.12"]
# ///
"""The Tools of a shop: one reads the stock, one reserves units once, one hides a secret from the model.

Needs DUALEAI_TOKEN and DUALEAI_AGENT_ID.
"""

import asyncio
from datetime import timedelta
from typing import Annotated

from pydantic import BaseModel, Field

from dualeai import create_sdk

Sku = Annotated[str, Field(min_length=1, description="Product code, such as sku-widget")]
MAX_PRICE_CENTS = 50_000


class Reservation(BaseModel):
    reserved: int
    left: int


# Stands for your database. It lives in memory, so a restart forgets it.
stock = {"sku-widget": 120, "sku-gadget": 4}
reservations: dict[tuple[str, str], Reservation] = {}

sdk = create_sdk()


@sdk.tool(description="Return the units in stock for one product.", timeout=timedelta(seconds=30))
def lookup_stock(sku: Sku) -> dict[str, str | int]:
    return {"sku": sku, "available": stock.get(sku, 0)}


# This `async def` waits for nothing, so no other call runs between its check and its change. In production, one
# transaction of your database writes the key and the new stock.
@sdk.tool(
    description="Reserve units of one product for an order. Takes them out of the stock.", timeout=timedelta(seconds=30)
)
async def reserve_units(
    order_id: Annotated[str, Field(min_length=1)], sku: Sku, units: Annotated[int, Field(ge=1, le=1_000)]
) -> Reservation | str:
    # A call can run twice, so the key names the reservation: one for each product of an order.
    key = (order_id, sku)
    if key not in reservations:
        available = stock.get(sku, 0)
        if units > available:
            # A refusal is an answer: return it. An error would show a failure in your log.
            return f"Refused: only {available} units of {sku} are left."
        stock[sku] = available - units
        reservations[key] = Reservation(reserved=units, left=stock[sku])
    return reservations[key]


@sdk.tool(description="Change the list price of one product, in cents.", timeout=timedelta(seconds=30))
def adjust_price(sku: Sku, price_cents: Annotated[int, Field(ge=1)]) -> str:
    try:
        write_price(price_cents)
    except ConnectionError as error:
        # The model reads the name and the message of an error: raise one that is safe to read. The log also keeps the
        # real one.
        raise ValueError(f"The price is refused: the highest one is {MAX_PRICE_CENTS} cents") from error
    return f"{sku} costs {price_cents} cents."


def write_price(price_cents: int) -> None:
    """Stands for your pricing service, whose error quotes a password."""
    if price_cents > MAX_PRICE_CENTS:
        raise ConnectionError("refused by postgresql://pricing:not-a-real-password@db.invalid")


async def main() -> None:
    for objective in (
        "How many units of sku-widget are in stock?",
        "Reserve 5 units of sku-widget for order 42, then say how many are left.",
        "Set the price of sku-gadget to 90000 cents.",
    ):
        task = await sdk.ask(objective, priority="fast")
        print(f"> {objective}\n{await task.result()}\n")


asyncio.run(main())
