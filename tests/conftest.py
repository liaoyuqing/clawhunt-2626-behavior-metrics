"""Shared fixtures: environment, migrations, schema reset, TestClient."""

from __future__ import annotations

import os

os.environ.setdefault("TRACK_TOKEN_SECRET", "local-development-token-secret")
os.environ.setdefault("TRACK_DB_SCHEMA", "track_metrics")
os.environ.setdefault("TRACK_LOG_LEVEL", "WARNING")

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.db import SCHEMA, get_engine
from app.main import app

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def require_database() -> None:
    if not os.environ.get("TRACK_DATABASE_URL", "").strip():
        raise RuntimeError(
            "TRACK_DATABASE_URL must point at a PostgreSQL 16 database; "
            "start one with docker compose and export the connection string (see README)"
        )


@pytest.fixture(scope="session", autouse=True)
def migrated_schema():
    require_database()
    command.upgrade(Config(os.path.join(ROOT, "alembic.ini")), "head")
    yield


@pytest.fixture(autouse=True)
def clean_tables(migrated_schema):
    with get_engine().begin() as connection:
        connection.execute(
            text(
                'TRUNCATE TABLE "' + SCHEMA + '".track_event_daily, "' + SCHEMA + '".companies'
            )
        )
    yield


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        yield test_client

