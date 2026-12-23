"""Shapes of the data that comes in over HTTP."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

Tenant = Literal["aurora", "bytekart", "greenleaf"]


class Event(BaseModel):
    """One incoming customer message (one line of events.jsonl).

    `tenant` and `sender` are the customer's identity. They come from the
    message envelope, never from anything written in `text`.
    """

    event_id: str = Field(min_length=1, max_length=100)
    tenant: Tenant
    sender: str = Field(alias="from", min_length=1, max_length=20)
    seq: int = Field(ge=1)
    sent_at: datetime
    # Capped so one huge message cannot blow the model cost budget.
    text: str = Field(min_length=1, max_length=4000)
