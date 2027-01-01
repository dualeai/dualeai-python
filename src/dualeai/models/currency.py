"""Auto-generated Pydantic models. Do not edit manually."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field, StrictStr
from typing_extensions import TypeAliasType

__all__: list[str] = ["Currency"]
Currency = TypeAliasType(
    "Currency",
    Annotated[
        Annotated[StrictStr, Field(min_length=3, max_length=3, pattern="^[A-Z]{3}$")],
        Field(
            title="Currency",
            description="Three-letter uppercase currency code, such as USD, EUR or GBP.",
            examples=["USD", "EUR", "GBP", "JPY"],
        ),
    ],
)
