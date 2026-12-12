"""HTTP endpoints for behavioural metrics: one company, or a page of up to 200."""

from __future__ import annotations

import uuid
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...db import get_session
from ...track import metrics_service as service
from ...track.authz import CallerContext, require_internal_caller

router = APIRouter(prefix="/api/track/metrics", tags=["track-metrics"])


class BatchMetricsRequest(BaseModel):
    company_ids: List[uuid.UUID] = Field(default_factory=list)
    window: int = 30


def _fail(exc: service.MetricsError) -> None:
    raise HTTPException(
        status_code=exc.status_code,
        detail={"code": exc.code, "message": exc.message},
    )


@router.get("/company/{company_id}")
def get_company_metrics(
    company_id: uuid.UUID,
    response: Response,
    window: int = Query(default=30),
    session: Session = Depends(get_session),
    ctx: CallerContext = Depends(require_internal_caller),
) -> dict:
    try:
        service.validate_window(window)
    except service.MetricsError as exc:
        _fail(exc)
    as_of, totals, venues = service.fetch_page(
        session, ctx.org_id, [company_id], window
    )
    if company_id not in totals:
        raise HTTPException(
            status_code=404,
            detail={
                "code": service.COMPANY_NOT_FOUND,
                "message": "company not found in the caller org",
            },
        )
    if as_of is not None:
        response.headers["X-Data-As-Of"] = as_of.isoformat()
    row = totals[company_id]
    return service.build_metrics(
        row, ctx.org_id, window, as_of, venues.get(row.site_id)
    )


@router.post("/companies")
def post_companies_metrics(
    payload: BatchMetricsRequest,
    response: Response,
    session: Session = Depends(get_session),
    ctx: CallerContext = Depends(require_internal_caller),
) -> dict:
    unique_ids = service.dedupe_company_ids(payload.company_ids)
    try:
        service.check_batch_size(unique_ids)
        service.validate_window(payload.window)
    except service.MetricsError as exc:
        _fail(exc)
    window = payload.window
    as_of, totals, venues = service.fetch_page(
        session, ctx.org_id, unique_ids, window
    )
    if as_of is not None:
        response.headers["X-Data-As-Of"] = as_of.isoformat()
    results = [
        service.build_metrics(
            totals[company_id],
            ctx.org_id,
            window,
            as_of,
            venues.get(totals[company_id].site_id),
        )
        for company_id in unique_ids
        if company_id in totals
    ]
    missing = [str(company_id) for company_id in unique_ids if company_id not in totals]
    return {
        "data_as_of": as_of.isoformat() if as_of else None,
        "window_days": window,
        "requested_count": len(unique_ids),
        "unique_results": len(results),
        "count": len(results),
        "missing_ids": missing,
        "results": results,
    }

