from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.routes import router
from app.db import SessionLocal, init_db
from app.seed.access_risk import seed


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    db = SessionLocal()
    try:
        seed(db)
    finally:
        db.close()
    yield


app = FastAPI(
    title="Ontology Platform",
    version="0.1.0",
    description="Reference scaffold implementing the V3 ontology runtime core "
    "(ObjectSet / Edit / Action / Policy / Audit).",
    lifespan=lifespan,
)
app.include_router(router)
