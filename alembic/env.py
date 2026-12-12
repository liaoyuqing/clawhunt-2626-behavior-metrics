"""Alembic environment: connection string and schema come from the environment."""

from __future__ import annotations

import os

from alembic import context
from sqlalchemy import engine_from_config, pool, text

from app import models  # noqa: F401  (register tables on the metadata)
from app.db import Base, SCHEMA

config = context.config

url = os.environ.get("TRACK_DATABASE_URL", "").strip()
if not url:
    raise RuntimeError("TRACK_DATABASE_URL is required to run migrations (see README)")
config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        include_schemas=True,
        version_table_schema=SCHEMA,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        future=True,
    )
    with connectable.connect() as connection:
        connection.execute(text('CREATE SCHEMA IF NOT EXISTS "' + SCHEMA + '"'))
        connection.commit()
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_schemas=True,
            version_table_schema=SCHEMA,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

