"""HTTP routes. Business logic goes in other modules.

Routes are plain `def` functions: FastAPI runs each one in a thread pool, so
blocking calls (database, model, payment provider) are safe to write normally.
"""

from contextlib import asynccontextmanager

import anyio
import psycopg
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import JSONResponse

from app import db
from app.pipeline import handle_event
from app.schemas import Event
from app.understanding import KeywordRules, Understander

# The default is 40 threads, fewer than the 50 messages we must handle at once.
THREADS = 100


@asynccontextmanager
async def lifespan(app: FastAPI):
    anyio.to_thread.current_default_thread_limiter().total_tokens = THREADS
    db.open_pool()
    yield
    db.close_pool()


app = FastAPI(title="Failsafe support agent", lifespan=lifespan)


def get_understander() -> Understander:
    """Keyword rules until the models are connected. Tests swap in a scripted fake."""
    return KeywordRules()


@app.get("/health")
def health():
    """Is the process up? Deliberately does not query the database."""
    return {"status": "ok"}


@app.get("/ready")
def ready():
    """Can the service reach its database?"""
    status = db.database_status()
    if status != "ok":
        raise HTTPException(503, detail={"database": status})
    return {"database": status}


@app.post("/webhook")
def webhook(event: Event, understander: Understander = Depends(get_understander)):
    if db.customer_pool is None:
        raise HTTPException(503, detail="No database is configured. Nothing was done.")
    try:
        status, body = handle_event(event, understander)
    except psycopg.OperationalError:
        # Includes "no connection available". Sending the same event again is safe.
        raise HTTPException(503, detail="We could not process this yet. Please send it again.")
    return JSONResponse(body, status_code=status)
