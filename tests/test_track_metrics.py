"""AC1 to AC4 tests for the behavioural metrics endpoints."""

from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select, text

from app.db import SCHEMA, new_session
from app.models import TrackEventDaily
from tests.helpers import (
    add_daily,
    auth_header,
    count_statements,
    create_company,
    event_time,
    make_token,
    summary_sums,
)


def _window_start(as_of: date, window: int) -> date:
    return as_of - timedelta(days=window - 1)


def _seed_scene(session, org_id, site_id, as_of):
    company_id = create_company(session, org_id, site_id)
    for offset in range(17):
        day = as_of - timedelta(days=offset)
        add_daily(
            session,
            org_id,
            site_id,
            company_id,
            day,
            checkins=2,
            views=3,
            posts=1,
            connects=1,
            faq_asks=1 if offset % 2 == 0 else 0,
            last_event_at=event_time(day),
        )
    for offset in range(35, 40):
        day = as_of - timedelta(days=offset)
        add_daily(
            session,
            org_id,
            site_id,
            company_id,
            day,
            checkins=1,
            views=2,
            last_event_at=event_time(day),
        )
    return company_id


@pytest.fixture()
def scene():
    as_of = date.today() - timedelta(days=2)
    org_id = uuid.uuid4()
    site_id = uuid.uuid4()
    session = new_session()
    try:
        company_id = _seed_scene(session, org_id, site_id, as_of)
        session.commit()
    finally:
        session.close()
    return SimpleNamespace(
        as_of=as_of,
        org_id=org_id,
        site_id=site_id,
        company_id=company_id,
        token=make_token(org_id, "internal_service", site_id),
        last_active_at=event_time(as_of),
    )


def _get_single(client, scene, window=None, token=None):
    url = "/api/track/metrics/company/" + str(scene.company_id)
    if window is not None:
        url += "?window=" + str(window)
    return client.get(url, headers=auth_header(token or scene.token))


def _post_batch(client, ids, token, window=30):
    return client.post(
        "/api/track/metrics/companies",
        json={"company_ids": [str(item) for item in ids], "window": window},
        headers=auth_header(token),
    )


# ---------------------------------------------------------------- AC1


def test_values_match_daily_summary(client, scene):
    response = _get_single(client, scene, 30)
    assert response.status_code == 200
    body = response.json()
    session = new_session()
    try:
        sums = summary_sums(
            session, SCHEMA, scene.org_id, scene.company_id, _window_start(scene.as_of, 30), scene.as_of
        )
    finally:
        session.close()
    assert body["event_checkins"] == sums["checkins"] == 34
    assert body["resource_actions"] == sums["views"] + sums["posts"] + sums["connects"]
    assert body["resource_actions"] == 51 + 17 + 17
    assert body["faq_asks"] == sums["faq_asks"] == 9
    assert body["active_days"] == 17
    assert body["window_days"] == 30


def test_last_active_at_matches_max_event_timestamp(client, scene):
    body = _get_single(client, scene, 30).json()
    measured = datetime.fromisoformat(body["last_active_at"])
    assert measured == scene.last_active_at
    assert measured.microsecond == 123456


def test_resource_hall_raw_has_four_inputs(client, scene):
    body = _get_single(client, scene, 30).json()
    raw = body["resource_hall_raw"]
    assert set(raw.keys()) == {"views", "posts", "connects", "active_days"}
    assert len(raw) == 4
    assert body["resource_hall_weight"] == 0.2
    assert raw["views"] == 51 and raw["posts"] == 17 and raw["connects"] == 17


def test_window_90_uses_ninety_days_of_daily_rows(client, scene):
    body = _get_single(client, scene, 90).json()
    session = new_session()
    try:
        sums = summary_sums(
            session, SCHEMA, scene.org_id, scene.company_id, _window_start(scene.as_of, 90), scene.as_of
        )
    finally:
        session.close()
    assert body["window_days"] == 90
    assert body["event_checkins"] == sums["checkins"] == 39
    assert body["resource_actions"] == 61 + 17 + 17
    assert body["active_days"] == 22


def test_default_window_is_30(client, scene):
    body = _get_single(client, scene).json()
    assert body["window_days"] == 30
    assert body["active_days"] == 17


def test_window_60_is_rejected_with_stable_code(client, scene):
    response = _get_single(client, scene, 60)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "TRACK_WINDOW_INVALID"


def test_company_without_events_returns_zeros_not_nulls(client, scene):
    session = new_session()
    try:
        silent_id = create_company(session, scene.org_id, scene.site_id, "Silent Fictional Ltd")
        session.commit()
    finally:
        session.close()
    silent = SimpleNamespace(company_id=silent_id)
    response = _get_single(client, silent, 30, scene.token)
    assert response.status_code == 200
    body = response.json()
    assert body["event_checkins"] == 0
    assert body["resource_actions"] == 0
    assert body["faq_asks"] == 0
    assert body["active_days"] == 0
    assert body["last_active_at"] is None
    assert body["data_as_of"] == scene.as_of.isoformat()


def test_unknown_company_is_404(client, scene):
    response = client.get(
        "/api/track/metrics/company/" + str(uuid.uuid4()),
        headers=auth_header(scene.token),
    )
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "TRACK_COMPANY_NOT_FOUND"


# ---------------------------------------------------------------- AC3


def test_member_token_is_403(client, scene):
    member_token = make_token(scene.org_id, "member", scene.site_id)
    response = _get_single(client, scene, 30, member_token)
    assert response.status_code == 403


def test_internal_and_staff_tokens_are_allowed(client, scene):
    codes = [
        _get_single(client, scene, 30, make_token(scene.org_id, "internal_service")).status_code,
        _get_single(client, scene, 30, make_token(scene.org_id, "staff")).status_code,
    ]
    assert codes == [200, 200]
    assert codes.count(200) == 2


def test_anonymous_is_401(client, scene):
    response = client.get("/api/track/metrics/company/" + str(scene.company_id))
    assert response.status_code == 401


def test_expired_token_is_401(client, scene):
    expired = make_token(scene.org_id, "internal_service", scene.site_id, ttl_seconds=-30)
    response = _get_single(client, scene, 30, expired)
    assert response.status_code == 401


def test_403_body_carries_no_metrics(client, scene):
    member_token = make_token(scene.org_id, "member", scene.site_id)
    response = _get_single(client, scene, 30, member_token)
    assert response.status_code == 403
    body = response.json()
    assert set(body.keys()) == {"detail"}
    assert isinstance(body["detail"], str)
    for leaked in ("85", "34", "51", "17"):
        assert leaked not in response.text


def test_guard_runs_before_window_validation(client, scene):
    member_token = make_token(scene.org_id, "member", scene.site_id)
    response = _get_single(client, scene, 60, member_token)
    assert response.status_code == 403
    assert response.json()["detail"].startswith("behavioural metrics")


def test_batch_route_rejects_member_token(client, scene):
    member_token = make_token(scene.org_id, "member", scene.site_id)
    response = _post_batch(client, [scene.company_id], member_token)
    assert response.status_code == 403


def test_403_is_logged_with_caller_class_and_no_values(client, scene, caplog):
    caplog.set_level(logging.WARNING, logger="track.metrics")
    member_token = make_token(scene.org_id, "member", scene.site_id, subject="member-42")
    _get_single(client, scene, 30, member_token)
    messages = [record.getMessage() for record in caplog.records]
    assert any("caller_class=member" in item for item in messages)
    joined = " ".join(messages)
    for leaked in ("85", "34", "51"):
        assert leaked not in joined


# ---------------------------------------------------------------- AC4


def test_as_of_header_is_newest_summary_day_not_today(client, scene):
    response = _get_single(client, scene, 30)
    assert response.headers["X-Data-As-Of"] == scene.as_of.isoformat()
    assert response.headers["X-Data-As-Of"] != date.today().isoformat()
    assert response.json()["data_as_of"] == scene.as_of.isoformat()


def test_batch_response_carries_as_of_header_and_body(client, scene):
    response = _post_batch(client, [scene.company_id], scene.token)
    assert response.status_code == 200
    assert response.headers["X-Data-As-Of"] == scene.as_of.isoformat()
    assert response.json()["data_as_of"] == scene.as_of.isoformat()


def test_header_uses_org_max_when_company_has_no_rows(client, scene):
    session = new_session()
    try:
        silent_id = create_company(session, scene.org_id, scene.site_id, "Silent Two")
        session.commit()
    finally:
        session.close()
    response = _get_single(client, SimpleNamespace(company_id=silent_id), 30, scene.token)
    assert response.status_code == 200
    assert response.headers["X-Data-As-Of"] == scene.as_of.isoformat()


def test_empty_summary_returns_null_as_of_and_zeros(client):
    org_id = uuid.uuid4()
    site_id = uuid.uuid4()
    token = make_token(org_id)
    session = new_session()
    try:
        company_id = create_company(session, org_id, site_id, "Empty Org Company")
        session.commit()
    finally:
        session.close()
    response = client.get(
        "/api/track/metrics/company/" + str(company_id), headers=auth_header(token)
    )
    assert response.status_code == 200
    body = response.json()
    assert body["data_as_of"] is None
    assert "X-Data-As-Of" not in response.headers
    assert body["event_checkins"] == 0
    assert body["resource_actions"] == 0


def test_venue_percentiles_come_from_same_snapshot(client):
    as_of = date.today() - timedelta(days=3)
    org_id = uuid.uuid4()
    site_id = uuid.uuid4()
    session = new_session()
    try:
        companies = []
        for value in (10, 20, 30, 40):
            company_id = create_company(session, org_id, site_id)
            add_daily(session, org_id, site_id, company_id, as_of, views=value, last_event_at=event_time(as_of))
            companies.append(company_id)
        session.commit()
    finally:
        session.close()
    token = make_token(org_id)
    response = client.get(
        "/api/track/metrics/company/" + str(companies[0]) + "?window=30",
        headers=auth_header(token),
    )
    assert response.status_code == 200
    percentiles = response.json()["venue_percentiles"]
    assert percentiles["sample_size"] == 4
    assert percentiles["resource_actions_p50"] == 25.0
    assert percentiles["resource_actions_p90"] == pytest.approx(37.0)
    session = new_session()
    try:
        row = session.execute(
            text(
                "SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY actions) AS p50, "
                "percentile_cont(0.9) WITHIN GROUP (ORDER BY actions) AS p90 "
                'FROM (SELECT company_id, SUM(resource_views + resource_posts + connects) AS actions '
                'FROM "' + SCHEMA + '".track_event_daily WHERE org_id = :org_id '
                "GROUP BY company_id) AS per_company"
            ),
            {"org_id": org_id},
        ).one()
    finally:
        session.close()
    assert percentiles["resource_actions_p50"] == pytest.approx(float(row.p50))
    assert percentiles["resource_actions_p90"] == pytest.approx(float(row.p90))


# ---------------------------------------------------------------- AC2


def _seed_batch(session, org_id, site_id, count, as_of):
    ids = []
    for _ in range(count):
        company_id = create_company(session, org_id, site_id)
        add_daily(
            session, org_id, site_id, company_id, as_of,
            checkins=1, views=4, posts=1, connects=1, faq_asks=0,
            last_event_at=event_time(as_of),
        )
        ids.append(company_id)
    return ids


def test_batch_returns_200_unique_results_for_duplicate_ids(client):
    as_of = date.today() - timedelta(days=1)
    org_id = uuid.uuid4()
    site_id = uuid.uuid4()
    session = new_session()
    try:
        ids = _seed_batch(session, org_id, site_id, 200, as_of)
        session.commit()
    finally:
        session.close()
    token = make_token(org_id)
    payload_ids = ids + ids[:20]
    response = _post_batch(client, payload_ids, token)
    assert response.status_code == 200
    body = response.json()
    assert body["requested_count"] == 200
    assert body["unique_results"] == 200
    assert body["count"] == 200
    assert len({item["company_id"] for item in body["results"]}) == 200


def test_batch_rejects_201_unique_ids_before_touching_database(client):
    org_id = uuid.uuid4()
    token = make_token(org_id)
    ids = [uuid.uuid4() for _ in range(201)]
    with count_statements() as counter:
        response = _post_batch(client, ids, token)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "TRACK_BATCH_TOO_LARGE"
    assert counter["count"] == 0


def test_batch_uses_at_most_six_statements(client, scene):
    session = new_session()
    try:
        ids = _seed_batch(session, scene.org_id, scene.site_id, 2, scene.as_of)
        session.commit()
    finally:
        session.close()
    with count_statements() as counter:
        response = _post_batch(client, ids, scene.token)
    assert response.status_code == 200
    assert response.json()["count"] == 2
    assert counter["count"] <= 6
    assert counter["count"] >= 1


def test_naive_per_company_loop_would_issue_200_statements(client):
    as_of = date.today() - timedelta(days=1)
    org_id = uuid.uuid4()
    site_id = uuid.uuid4()
    session = new_session()
    try:
        ids = _seed_batch(session, org_id, site_id, 200, as_of)
        session.commit()
        with count_statements() as counter:
            for company_id in ids:
                session.execute(
                    select(func.coalesce(func.sum(TrackEventDaily.event_checkins), 0)).where(
                        TrackEventDaily.company_id == company_id,
                        TrackEventDaily.day == as_of,
                    )
                )
    finally:
        session.close()
    assert counter["count"] == 200


def test_batch_reports_missing_ids(client, scene):
    missing_id = uuid.uuid4()
    response = _post_batch(client, [scene.company_id, missing_id], scene.token)
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 1
    assert body["missing_ids"] == [str(missing_id)]


def test_batch_window_validation_matches_single_route(client, scene):
    response = _post_batch(client, [scene.company_id], scene.token, window=45)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "TRACK_WINDOW_INVALID"

