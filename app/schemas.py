"""Shapes of the data that comes in over HTTP."""

import base64
import binascii
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

Tenant = Literal["aurora", "bytekart", "greenleaf"]

AudioType = Literal[
    "audio/ogg", "audio/opus", "audio/mpeg", "audio/mp3", "audio/mp4", "audio/m4a",
    "audio/x-m4a", "audio/aac", "audio/wav", "audio/webm", "audio/flac",
]
# About 1 MB of recording: a minute from a phone's recorder, several of a chat voice note.
MAX_AUDIO_BASE64 = 1_333_336


class Audio(BaseModel):
    """A voice message, inside the request.

    Never a link: the server would then fetch whatever address a stranger chose.
    """

    mime_type: AudioType
    data: str = Field(min_length=4, max_length=MAX_AUDIO_BASE64)  # base64

    @field_validator("data")
    @classmethod
    def is_base64(cls, value: str) -> str:
        try:
            base64.b64decode(value, validate=True)
        except binascii.Error:
            raise ValueError("not base64") from None
        return value

    def content(self) -> bytes:
        return base64.b64decode(self.data)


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
    # A message is typed or spoken. Both are capped so that one huge message
    # cannot blow the model cost budget.
    text: str = Field(default="", max_length=4000)
    audio: Audio | None = None

    @model_validator(mode="after")
    def typed_or_spoken(self) -> "Event":
        if bool(self.text) == bool(self.audio):
            raise ValueError("send either text or audio")
        return self
