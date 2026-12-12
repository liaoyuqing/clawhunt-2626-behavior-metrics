"""create the daily summary and company tables for behavioural metrics"""

from __future__ import annotations

import os

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_track_metrics"
down_revision = None
branch_labels = None
depends_on = None

SCHEMA = os.environ.get("TRACK_DB_SCHEMA", "track_metrics").strip() or "track_metrics"


def upgrade() -> None:
    op.execute(sa.text('CREATE SCHEMA IF NOT EXISTS "' + SCHEMA + '"'))
    op.create_table(
        "companies",
        sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_companies"),
        schema=SCHEMA,
    )
    op.create_index("ix_companies_org_site", "companies", ["org_id", "site_id"], schema=SCHEMA)
    op.create_table(
        "track_event_daily",
        sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("company_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("event_checkins", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("resource_views", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("resource_posts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("connects", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("faq_asks", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("last_event_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_track_event_daily"),
        sa.UniqueConstraint("org_id", "company_id", "day", name="uq_track_event_daily_org_company_day"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_track_event_daily_org_company_day",
        "track_event_daily",
        ["org_id", "company_id", "day"],
        schema=SCHEMA,
    )
    op.create_index(
        "ix_track_event_daily_org_site_day",
        "track_event_daily",
        ["org_id", "site_id", "day"],
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_table("track_event_daily", schema=SCHEMA)
    op.drop_table("companies", schema=SCHEMA)

