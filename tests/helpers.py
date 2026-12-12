"""Seeding and token helpers shared by the test modules."""

from __future__ import annotations

import os
import uuid
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from typing import Dict, Iterator, List, Optional, Sequence

from sqlalchemy import event, text
from sqlalchemy.orm import Session

from app.db import get_engine, new_session
from app.models import Company, TrackEventDaily
from app.track.authz import encode_token

SECRET = os.environ.get("TRACK_TOKEN_SECRET", "local-development-token-secret")


def make_token(
    org_id: uuid.UUID,
    subject_type: str = "internal_service",
    site_id: Optional[uuid.UUID] = None,
    ttl_seconds: int = 3600,
    subject: str = "svc-metrics",
) -> str:
    payload = {
        "sub": subject,
        "subject_type": subject_type,
        "org_id": str(org_id),
        "site_id": str(site_id) if site_id else None,
        "exp": int(datetime.now(tz=timezone.utc).timestamp()) + ttl_seconds,
    }
    return encode_token(payload, SECRET)


def auth_header(token: str) -> Dict[str, str]:
    return {"Authorization": "Bearer " + token}


def create_company(
    session: Session,
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    name: str = "Fictional Trading Co",
) -> uuid.UUID:
    company = Company(org_id=org_id, site_id=site_id, name=name)
    session.add(company)
    session.flush()
    return company.id


def event_time(day: date, hour: int = 9, minute: int = 15, second: int = 22, micro: int = 123456) -> datetime:
    return datetime.combine(day, time(hour, minute, second, micro), tzinfo=timezone.utc)


def add_daily(
    session: Session,
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    company_id: uuid.UUID,
    day: date,
    checkins: int = 0,
    views: int = 0,
    posts: int = 0,
    connects: int = 0,
    faq_asks: int = 0,
    last_event_at: Optional[datetime] = None,
) -> None:
    session.add(
        TrackEventDaily(
            org_id=org_id,
            site_id=site_id,
            company_id=company_id,
            day=day,
            event_checkins=checkins,
            resource_views=views,
            resource_posts=posts,
            connects=connects,
            faq_asks=faq_asks,
            last_event_at=last_event_at or event_time(day),
        )
    )


def daily_rows(
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    company_id: uuid.UUID,
    start: date,
    count: int,
    checkins: int,
    views: int,
    posts: int,
    connects: int,
    faq_every_other: bool = False,
) -> List[dict]:
    """Build rows for the daily summary table without touching a session."""
    rows: List[dict] = []
    for offset in range(count):
        day = start + timedelta(days=offset)
        rows.append(
            {
                "org_id": org_id,
                "site_id": site_id,
                "company_id": company_id,
                "day": day,
                "event_checkins": checkins,
                "resource_views": views,
                "resource_posts": posts,
                "connects": connects,
                "faq_asks": (1 if offset % 2 == 0 else 0) if faq_every_other else 0,
                "last_event_at": event_time(day),
            }
        )
    return rows


@contextmanager
def count_statements() -> Iterator[dict]:
    engine = get_engine()
    counter = {"count": 0}

    def _before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        counter["count"] += 1

    event.listen(engine, "before_cursor_execute", _before_cursor_execute)
    try:
        yield counter
    finally:
        event.remove(engine, "before_cursor_execute", _before_cursor_execute)


def summary_sums(
    session: Session,
    schema: str,
    org_id: uuid.UUID,
    company_id: uuid.UUID,
    start: date,
    end: date,
) -> dict:
    row = session.execute(
        text(
            "SELECT COALESCE(SUM(event_checkins), 0) AS checkins, "
            "COALESCE(SUM(resource_views), 0) AS views, "
            "COALESCE(SUM(resource_posts), 0) AS posts, "
            "COALESCE(SUM(connects), 0) AS connects, "
            "COALESCE(SUM(faq_asks), 0) AS faq_asks, "
            "MAX(last_event_at) AS last_active_at "
            'FROM "' + schema + '".track_event_daily '
            "WHERE org_id = :org_id AND company_id = :company_id "
            "AND day BETWEEN :start AND :end AND deleted_at IS NULL"
        ),
        {"org_id": org_id, "company_id": company_id, "start": start, "end": end},
    ).one()
    return {
        "checkins": int(row.checkins),
        "views": int(row.views),
        "posts": int(row.posts),
        "connects": int(row.connects),
        "faq_asks": int(row.faq_asks),
        "last_active_at": row.last_active_at,
    }

