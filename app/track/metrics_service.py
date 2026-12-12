"""Query layer shared by the single-company and batch metrics endpoints."""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import Dict, List, Sequence, Set

from sqlalchemy import case, func, or_, select, true
from sqlalchemy.orm import Session

from ..models import Company, TrackEventDaily

ALLOWED_WINDOWS: Sequence[int] = (30, 90)
MAX_BATCH_SIZE = 200
RESOURCE_HALL_WEIGHT = 0.2

WINDOW_INVALID = "TRACK_WINDOW_INVALID"
BATCH_TOO_LARGE = "TRACK_BATCH_TOO_LARGE"
BATCH_EMPTY = "TRACK_BATCH_EMPTY"
COMPANY_NOT_FOUND = "TRACK_COMPANY_NOT_FOUND"


class MetricsError(Exception):
    """Domain error carrying a stable machine-readable code."""

    def __init__(self, code: str, message: str, status_code: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def validate_window(window: int) -> int:
    if window not in ALLOWED_WINDOWS:
        raise MetricsError(
            WINDOW_INVALID,
            "window must be one of " + ", ".join(str(item) for item in ALLOWED_WINDOWS),
        )
    return window


def dedupe_company_ids(company_ids: Sequence[uuid.UUID]) -> List[uuid.UUID]:
    seen: Set[uuid.UUID] = set()
    ordered: List[uuid.UUID] = []
    for company_id in company_ids:
        if company_id not in seen:
            seen.add(company_id)
            ordered.append(company_id)
    return ordered


def check_batch_size(unique_ids: Sequence[uuid.UUID]) -> None:
    if not unique_ids:
        raise MetricsError(BATCH_EMPTY, "company_ids must contain at least one company")
    if len(unique_ids) > MAX_BATCH_SIZE:
        raise MetricsError(
            BATCH_TOO_LARGE,
            "at most " + str(MAX_BATCH_SIZE) + " companies per batch, got " + str(len(unique_ids)),
        )


def percentile_cont(values: Sequence[float], quantile: float) -> float | None:
    """Linear-interpolation percentile, the definition SQL percentile_cont uses."""
    if not values:
        return None
    ordered = sorted(float(item) for item in values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * quantile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    fraction = position - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


@dataclass(frozen=True)
class DailyTotals:
    company_id: uuid.UUID
    site_id: uuid.UUID
    active_days: int
    event_checkins: int
    views: int
    posts: int
    connects: int
    faq_asks: int
    last_active_at: datetime | None

    @property
    def resource_actions(self) -> int:
        return self.views + self.posts + self.connects


@dataclass(frozen=True)
class VenuePercentiles:
    """Resource-hall action percentiles for one site, same snapshot as the page."""

    p50: float | None
    p90: float | None
    sample_size: int


def _activity_condition():
    return or_(
        TrackEventDaily.event_checkins > 0,
        TrackEventDaily.resource_views > 0,
        TrackEventDaily.resource_posts > 0,
        TrackEventDaily.connects > 0,
        TrackEventDaily.faq_asks > 0,
    )


def _max_summary_day(org_id: uuid.UUID):
    """Newest summary day for the org as a scalar subquery; the request clock is never used."""
    return (
        select(func.max(TrackEventDaily.day))
        .where(
            TrackEventDaily.org_id == org_id,
            TrackEventDaily.deleted_at.is_(None),
        )
        .scalar_subquery()
    )


def fetch_page(
    session: Session,
    org_id: uuid.UUID,
    company_ids: Sequence[uuid.UUID],
    window: int,
) -> tuple[date | None, Dict[uuid.UUID, DailyTotals], Dict[uuid.UUID, VenuePercentiles]]:
    """One statement for the whole page, with fully materialised CTEs.

    The snapshot day is resolved once in a MATERIALIZED CTE and the window bounds are
    plain date comparisons, so the planner cannot re-evaluate the max(day) scan per row
    and every join is a hash join over bounded row counts.
    """
    ids = list(company_ids)
    if not ids:
        return None, {}, {}

    max_day = (
        select(func.max(TrackEventDaily.day).label("d"))
        .where(
            TrackEventDaily.org_id == org_id,
            TrackEventDaily.deleted_at.is_(None),
        )
        .cte("md")
        .prefix_with("MATERIALIZED")
    )
    activity = _activity_condition()
    aggregates = (
        select(
            TrackEventDaily.company_id.label("company_id"),
            func.count(func.distinct(case((activity, TrackEventDaily.day)))).label("active_days"),
            func.coalesce(func.sum(TrackEventDaily.event_checkins), 0).label("event_checkins"),
            func.coalesce(func.sum(TrackEventDaily.resource_views), 0).label("views"),
            func.coalesce(func.sum(TrackEventDaily.resource_posts), 0).label("posts"),
            func.coalesce(func.sum(TrackEventDaily.connects), 0).label("connects"),
            func.coalesce(func.sum(TrackEventDaily.faq_asks), 0).label("faq_asks"),
            func.max(TrackEventDaily.last_event_at).label("last_active_at"),
        )
        .select_from(TrackEventDaily)
        .join(max_day, true())
        .where(
            TrackEventDaily.org_id == org_id,
            TrackEventDaily.day >= max_day.c.d - (window - 1),
            TrackEventDaily.day <= max_day.c.d,
            TrackEventDaily.deleted_at.is_(None),
        )
        .group_by(TrackEventDaily.company_id)
        .cte("agg")
        .prefix_with("MATERIALIZED")
    )
    actions = (
        func.coalesce(aggregates.c.views, 0)
        + func.coalesce(aggregates.c.posts, 0)
        + func.coalesce(aggregates.c.connects, 0)
    )
    venue = (
        select(
            Company.site_id.label("site_id"),
            func.percentile_cont(0.5).within_group(actions).label("p50"),
            func.percentile_cont(0.9).within_group(actions).label("p90"),
            func.count().label("sample_size"),
        )
        .select_from(Company)
        .outerjoin(aggregates, aggregates.c.company_id == Company.id)
        .where(
            Company.org_id == org_id,
            Company.deleted_at.is_(None),
        )
        .group_by(Company.site_id)
        .cte("site")
        .prefix_with("MATERIALIZED")
    )
    stmt = (
        select(
            Company.id,
            Company.site_id,
            max_day.c.d.label("as_of"),
            func.coalesce(aggregates.c.active_days, 0).label("active_days"),
            func.coalesce(aggregates.c.event_checkins, 0).label("event_checkins"),
            func.coalesce(aggregates.c.views, 0).label("views"),
            func.coalesce(aggregates.c.posts, 0).label("posts"),
            func.coalesce(aggregates.c.connects, 0).label("connects"),
            func.coalesce(aggregates.c.faq_asks, 0).label("faq_asks"),
            aggregates.c.last_active_at.label("last_active_at"),
            venue.c.p50.label("venue_p50"),
            venue.c.p90.label("venue_p90"),
            venue.c.sample_size.label("venue_sample_size"),
        )
        .select_from(Company)
        .join(max_day, true())
        .outerjoin(aggregates, aggregates.c.company_id == Company.id)
        .outerjoin(venue, venue.c.site_id == Company.site_id)
        .where(
            Company.org_id == org_id,
            Company.id.in_(ids),
            Company.deleted_at.is_(None),
        )
    )
    rows = session.execute(stmt).all()
    as_of: date | None = None
    totals: Dict[uuid.UUID, DailyTotals] = {}
    venues: Dict[uuid.UUID, VenuePercentiles] = {}
    for row in rows:
        if as_of is None and row.as_of is not None:
            as_of = row.as_of
        totals[row.id] = DailyTotals(
            company_id=row.id,
            site_id=row.site_id,
            active_days=int(row.active_days),
            event_checkins=int(row.event_checkins),
            views=int(row.views),
            posts=int(row.posts),
            connects=int(row.connects),
            faq_asks=int(row.faq_asks),
            last_active_at=row.last_active_at,
        )
        if row.venue_sample_size is not None:
            venues[row.site_id] = VenuePercentiles(
                p50=float(row.venue_p50) if row.venue_p50 is not None else None,
                p90=float(row.venue_p90) if row.venue_p90 is not None else None,
                sample_size=int(row.venue_sample_size),
            )
    return as_of, totals, venues


def build_metrics(
    totals: DailyTotals,
    org_id: uuid.UUID,
    window: int,
    as_of: date | None,
    venue: VenuePercentiles | None,
) -> dict:
    resource_actions = totals.resource_actions
    empty_venue = venue is None or as_of is None
    return {
        "company_id": str(totals.company_id),
        "org_id": str(org_id),
        "site_id": str(totals.site_id),
        "window_days": window,
        "data_as_of": as_of.isoformat() if as_of else None,
        "active_days": totals.active_days,
        "event_checkins": totals.event_checkins,
        "resource_actions": resource_actions,
        "faq_asks": totals.faq_asks,
        "last_active_at": totals.last_active_at.isoformat() if totals.last_active_at else None,
        "resource_hall_raw": {
            "views": totals.views,
            "posts": totals.posts,
            "connects": totals.connects,
            "active_days": totals.active_days,
        },
        "resource_hall_weight": RESOURCE_HALL_WEIGHT,
        "venue_percentiles": {
            "sample_size": 0 if empty_venue else venue.sample_size,
            "resource_actions_p50": None if empty_venue else venue.p50,
            "resource_actions_p90": None if empty_venue else venue.p90,
        },
    }