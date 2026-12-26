"""HTTP routes. Business logic goes in other modules.

Routes are plain `def` functions: FastAPI runs each one in a thread pool, so
blocking calls (database, model, payment provider) are safe to write normally.
"""

import logging
import os
from contextlib import asynccontextmanager

import anyio
import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app import (
    approval_routes, audit_routes, dashboard_routes, db, llm, payments, photos, policy_routes, voice, worker,
)
from app.config import settings
from app.limits import BodyLimit
from app.pipeline import handle_event
from app.schemas import Event
from app.signature import HEADER, matches
from app.understanding import KeywordRules, Understander

# The default is 40 threads, fewer than the 50 messages we must handle at once.
THREADS = 100

# Never log a message's text, a phone number or a key.
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx2").setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(app: FastAPI):
    anyio.to_thread.current_default_thread_limiter().total_tokens = THREADS
    db.open_pool()
    stop_workers = worker.start() if db.ops_pool and settings.refund_workers else None
    yield
    if stop_workers:
        stop_workers.set()
    db.close_pool()


app = FastAPI(title="Failsafe support agent", lifespan=lifespan)
app.add_middleware(BodyLimit)
app.include_router(approval_routes.router)
app.include_router(policy_routes.router)
app.include_router(audit_routes.router)
app.include_router(dashboard_routes.router)


@app.exception_handler(psycopg.OperationalError)
def database_unreachable(request, error):
    # Includes "no connection available". Sending the same request again is safe.
    return JSONResponse({"detail": "We could not process this yet. Please send it again."}, status_code=503)


@app.exception_handler(RequestValidationError)
def refused_request(request, error):
    """Say which field is wrong without sending it back. FastAPI's own answer
    repeats the whole input, which for a refused photo is megabytes."""
    problems = [{key: problem[key] for key in ("loc", "msg", "type")} for problem in error.errors()]
    return JSONResponse({"detail": problems}, status_code=422)


def get_understander() -> Understander:
    """The models that have a key, made anew per message. With none, keyword rules."""
    models = llm.configured()
    return llm.ModelChain(models) if models else KeywordRules()


def get_transcriber() -> voice.Transcription:
    """For voice messages: the transcribers that have a key, made anew per message."""
    return voice.Transcription(voice.configured())


def get_photo_check() -> photos.PhotoCheck:
    """For photos of damaged items: the reading models, made anew per message."""
    return photos.PhotoCheck(photos.configured())


@app.get("/health")
def health():
    """Is the process up, and which commit is it? Deliberately does not query the database.

    The commit shows whether a release or a rollback really reached the live
    service. Render sets the variable; elsewhere it is empty.
    """
    return {"status": "ok", "commit": os.environ.get("RENDER_GIT_COMMIT", "")[:7]}


@app.get("/ready")
def ready():
    """Can the service reach its database? Also reports the payment provider and
    which models have a key (not whether they answer: that would cost money).

    A payment or model outage does not make the service unready: messages are
    still answered, and refunds wait in the database.
    """
    status = db.database_status()
    if status != "ok":
        raise HTTPException(503, detail={"database": status})
    return {
        "database": status,
        "payments": "ok" if payments.reachable() else "unreachable",
        "models": [model.model for model in llm.configured()],
        "voice": [ear.model for ear in voice.configured()],
    }


async def from_the_channel(request: Request) -> None:
    """With a secret set, refuse a request not signed with it (app/signature.py)."""
    secret = settings.webhook_secret
    if secret and not matches(secret, await request.body(), request.headers.get(HEADER, "")):
        raise HTTPException(401, "Missing or wrong signature.")


@app.post("/webhook", dependencies=[Depends(from_the_channel)])
def webhook(
    event: Event,
    understander: Understander = Depends(get_understander),
    transcriber: voice.Transcription = Depends(get_transcriber),
    photo_check: photos.PhotoCheck = Depends(get_photo_check),
):
    if db.customer_pool is None:
        raise HTTPException(503, detail="No database is configured. Nothing was done.")
    status, body = handle_event(event, understander, transcriber, photo_check)
    return JSONResponse(body, status_code=status)
