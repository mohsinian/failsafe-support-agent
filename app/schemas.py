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
# About 1 MB of recording. Size does not say how long it is (a compressed file
# can hold hours), so app/voice.py checks the length as well.
MAX_AUDIO_BASE64 = 1_333_336
# How each kind of recording begins: (where, what). The declared type is only a claim.
_MP4 = [(4, b"ftyp")]
_MP3 = [(0, b"ID3")] + [(0, bytes([0xFF, second])) for second in (0xFB, 0xFA, 0xF3, 0xF2, 0xE3, 0xE2)]
AUDIO_STARTS = {
    "audio/ogg": [(0, b"OggS")], "audio/opus": [(0, b"OggS")],
    "audio/mpeg": _MP3, "audio/mp3": _MP3,
    "audio/mp4": _MP4, "audio/m4a": _MP4, "audio/x-m4a": _MP4,
    "audio/aac": [(0, b"\xff\xf1"), (0, b"\xff\xf9"), *_MP4],
    "audio/wav": [(0, b"RIFF")], "audio/webm": [(0, b"\x1a\x45\xdf\xa3")], "audio/flac": [(0, b"fLaC")],
}
ImageType = Literal["image/jpeg", "image/png", "image/webp"]
MAX_PHOTO_BASE64 = 4_000_000  # about 3 MB of picture


class Attachment(BaseModel):
    """A file inside the request.

    Never a link: the server would then fetch whatever address a stranger chose.
    """

    data: str  # base64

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


class Audio(Attachment):
    """A voice message."""

    mime_type: AudioType
    data: str = Field(min_length=4, max_length=MAX_AUDIO_BASE64)

    @model_validator(mode="after")
    def is_what_it_says(self) -> "Audio":
        content = self.content()
        if not any(content[at:at + len(start)] == start for at, start in AUDIO_STARTS[self.mime_type]):
            raise ValueError("the file is not the kind of recording it says it is")
        return self


class Photo(Attachment):
    """A photo of an item, for a refund."""

    mime_type: ImageType
    data: str = Field(min_length=4, max_length=MAX_PHOTO_BASE64)


class Event(BaseModel):
    """One incoming customer message (one line of events.jsonl).

    `tenant` and `sender` are the customer's identity. They come from the
    message envelope, never from anything written in `text`.
    """

    event_id: str = Field(min_length=1, max_length=100)
    tenant: Tenant
    sender: str = Field(alias="from", min_length=1, max_length=20)
    seq: int = Field(ge=1, le=2_147_483_647)  # the largest the database column holds
    sent_at: datetime
    # A message is typed, spoken or a photo, and a photo may have a caption in
    # `text`. All are capped so that one huge message cannot blow the cost budget.
    text: str = Field(default="", max_length=4000)
    audio: Audio | None = None
    image: Photo | None = None

    @field_validator("event_id", "text")
    @classmethod
    def no_null_character(cls, value: str) -> str:
        if "\x00" in value:  # the database cannot store it
            raise ValueError("contains a null character")
        return value

    @model_validator(mode="after")
    def one_kind(self) -> "Event":
        if self.audio and (self.text or self.image):
            raise ValueError("send audio on its own")
        if not (self.text or self.audio or self.image):
            raise ValueError("send text, audio or an image")
        return self
