"""Caps on what a request may weigh, applied before it is read into memory.

The caps on single fields (app/schemas.py) work only once the whole request has
been read and parsed. Without these, one huge request could use up the server's
memory, whoever sent it and whether or not they had signed in.
"""

import anyio
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse

from app.schemas import MAX_PHOTO_BASE64

MAX_BODY = MAX_PHOTO_BASE64 + 100_000  # /webhook: the largest photo and the rest of its message
MAX_OTHER_BODY = 100_000  # everything else is a few short fields

# A message with a file is held in memory several times over while it is handled
# (up to about 20 MB), and the free server has 512 MB. So only a few at once:
# the others wait, still unread. Typed messages are small and never wait.
LARGE = 100_000
LARGE_AT_ONCE = 6
WAIT_SECONDS = 20  # then "busy": sending a message again is always safe
READ_SECONDS = 30  # a file sent very slowly must not keep a place for long

TOO_LARGE = "The request is too large."


class BodyLimit:
    """ASGI middleware: it sits in front of every route."""

    def __init__(self, app):
        self.app = app
        self.places = anyio.Semaphore(LARGE_AT_ONCE)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        webhook = scope["path"] == "/webhook"
        limit = MAX_BODY if webhook else MAX_OTHER_BODY
        declared = dict(scope["headers"]).get(b"content-length")
        if declared is not None and int(declared) > limit:
            return await JSONResponse({"detail": TOO_LARGE}, status_code=413)(scope, receive, send)
        # With no declared length the size is unknown, so it counts as large.
        large = webhook and (declared is None or int(declared) > LARGE)

        arrived, complete, deadline = 0, False, None

        async def counted():
            # The declared length can be missing, so what arrives is counted too.
            nonlocal arrived, complete
            if complete or deadline is None:
                message = await receive()
            else:
                try:
                    with anyio.fail_after(max(0, deadline - anyio.current_time())):
                        message = await receive()
                except TimeoutError:
                    raise HTTPException(408, "The request took too long to arrive.") from None
            arrived += len(message.get("body", b""))
            complete = not message.get("more_body", False)
            if arrived > limit:
                raise HTTPException(413, TOO_LARGE)
            return message

        if not large:
            return await self.app(scope, counted, send)
        try:
            with anyio.fail_after(WAIT_SECONDS):
                await self.places.acquire()
        except TimeoutError:
            busy = {"detail": "Busy with other files. Please send it again."}
            return await JSONResponse(busy, status_code=503)(scope, receive, send)
        try:
            deadline = anyio.current_time() + READ_SECONDS
            await self.app(scope, counted, send)
        finally:
            self.places.release()
