"""HTTP routes. Business logic goes in other modules.

Routes are plain `def` functions: FastAPI runs each one in a thread pool, so
blocking calls (database, model, payment provider) are safe to write normally.
"""

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException

from app import db
from app.schemas import Event


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.open_pool()
    yield
    db.close_pool()


app = FastAPI(title="Failsafe support agent", lifespan=lifespan)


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
def webhook(event: Event):
    raise HTTPException(501, detail="Message handling is not built yet.")
