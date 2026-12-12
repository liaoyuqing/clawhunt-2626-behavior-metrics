"""FastAPI application entry point."""

from __future__ import annotations

import logging

from fastapi import FastAPI

from .api.track.metrics import router as track_metrics_router
from .config import load_settings


def create_app() -> FastAPI:
    settings = load_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(levelname)s %(name)s %(message)s",
    )
    # Statement-level SQL logging costs more than the query itself on a latency
    # sensitive batch route, so the engine loggers stay quiet unless someone
    # deliberately turns them up.
    for noisy in ("sqlalchemy.engine", "sqlalchemy.pool", "sqlalchemy.orm"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    app = FastAPI(
        title="Member space track metrics",
        version="1.0.0",
        description="Behavioural metrics for the health score: single company and batch.",
    )
    app.include_router(track_metrics_router)

    @app.get("/healthz")
    def healthz() -> dict:
        return {"status": "ok"}

    return app


app = create_app()

