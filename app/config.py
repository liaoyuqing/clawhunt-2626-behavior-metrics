"""Runtime configuration, environment variables only (no secrets in code)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from urllib.parse import quote


@dataclass(frozen=True)
class Settings:
    database_url: str
    token_secret: str
    db_schema: str
    log_level: str


def build_database_url(env: dict) -> str:
    """Either a ready DSN or its parts; parts keep credentials out of committed files."""
    dsn = env.get("TRACK_DATABASE_URL", "").strip()
    if dsn:
        return dsn
    host = env.get("TRACK_DB_HOST", "").strip()
    if not host:
        return ""
    user = quote(env.get("TRACK_DB_USER", "").strip(), safe="")
    password = quote(env.get("TRACK_DB_PASSWORD", ""), safe="")
    database = env.get("TRACK_DB_NAME", "track_metrics").strip() or "track_metrics"
    port = env.get("TRACK_DB_PORT", "5432").strip() or "5432"
    credentials = user + (":" + password if password else "") + "@" if user else ""
    return "postgresql+psycopg://" + credentials + host + ":" + port + "/" + database


def load_settings() -> Settings:
    url = build_database_url(os.environ)
    secret = os.environ.get("TRACK_TOKEN_SECRET", "").strip()
    if not url:
        raise RuntimeError(
            "set TRACK_DATABASE_URL, or TRACK_DB_HOST/TRACK_DB_NAME/TRACK_DB_USER/"
            "TRACK_DB_PASSWORD, to reach a PostgreSQL 16 database (see README)"
        )
    if not secret:
        raise RuntimeError("TRACK_TOKEN_SECRET is required (token signing secret, see README)")
    return Settings(
        database_url=url,
        token_secret=secret,
        db_schema=(os.environ.get("TRACK_DB_SCHEMA", "track_metrics").strip() or "track_metrics"),
        log_level=(os.environ.get("TRACK_LOG_LEVEL", "INFO").strip() or "INFO"),
    )

