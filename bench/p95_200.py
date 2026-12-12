"""Batch benchmark: 200 companies, window=30, 30 measured runs, raw samples and P95.

Run from the repository root:
    python bench/p95_200.py [--runs 30]

The log is written to docs/bench/p95-200.log and printed to stdout.
"""

from __future__ import annotations

import argparse
import logging
import math
import os
import sys
import time
import uuid
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import event, insert, text

from app.db import SCHEMA, get_engine, new_session
from app.main import app
from app.models import Company, TrackEventDaily
from app.track.authz import encode_token

COMPANIES = 200
DAYS = 30
DEFAULT_RUNS = 30
DEFAULT_WARMUP = 10
LOG_PATH = ROOT / "docs" / "bench" / "p95-200.log"


def percentile_nearest_rank(values, quantile: float):
    ordered = sorted(values)
    rank = max(1, math.ceil(quantile * len(ordered)))
    return ordered[rank - 1]


def ensure_schema() -> None:
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")


def _token(org_id: uuid.UUID) -> str:
    secret = os.environ.get("TRACK_TOKEN_SECRET", "").strip()
    if not secret:
        raise RuntimeError("TRACK_TOKEN_SECRET is required")
    payload = {
        "sub": "bench-runner",
        "subject_type": "internal_service",
        "org_id": str(org_id),
        "site_id": None,
        "exp": int(time.time()) + 3600,
    }
    return encode_token(payload, secret)


def seed_data(org_id: uuid.UUID, site_id: uuid.UUID):
    as_of = date.today() - timedelta(days=1)
    engine = get_engine()
    with engine.begin() as connection:
        connection.execute(
            text(
                'TRUNCATE TABLE "' + SCHEMA + '".track_event_daily, "' + SCHEMA + '".companies'
            )
        )
    companies = [uuid.uuid4() for _ in range(COMPANIES)]
    session = new_session()
    try:
        session.execute(
            insert(Company),
            [
                {
                    "id": company_id,
                    "org_id": org_id,
                    "site_id": site_id,
                    "name": "Bench Company " + str(index + 1).zfill(3),
                }
                for index, company_id in enumerate(companies)
            ],
        )
        rows = []
        for index, company_id in enumerate(companies):
            for offset in range(DAYS):
                day = as_of - timedelta(days=offset)
                rows.append(
                    {
                        "org_id": org_id,
                        "site_id": site_id,
                        "company_id": company_id,
                        "day": day,
                        "event_checkins": (index + offset) % 4,
                        "resource_views": (index * 3 + offset) % 9 + 1,
                        "resource_posts": (index + offset) % 3,
                        "connects": (index + 2 * offset) % 2,
                        "faq_asks": 1 if (index + offset) % 5 == 0 else 0,
                        "last_event_at": None,
                    }
                )
        session.execute(insert(TrackEventDaily), rows)
        session.commit()
    finally:
        session.close()
    # Refresh planner statistics after the bulk load commits. Without this the
    # measured queries run on stale statistics and take ~330 ms instead of
    # ~50 ms; production gets the same effect from autovacuum after a bulk load.
    with engine.begin() as connection:
        connection.execute(text('ANALYZE "' + SCHEMA + '".companies'))
        connection.execute(text('ANALYZE "' + SCHEMA + '".track_event_daily'))
    return companies, as_of


def _instrument(engine):
    counter = {"count": 0}

    def _before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        counter["count"] += 1

    event.listen(engine, "before_cursor_execute", _before_cursor_execute)
    return counter, _before_cursor_execute


def run_benchmark(runs: int = DEFAULT_RUNS, warmup: int = DEFAULT_WARMUP, write_log: bool = True, seed: bool = True) -> dict:
    ensure_schema()
    org_id = uuid.uuid4()
    site_id = uuid.uuid4()
    if seed:
        companies, as_of = seed_data(org_id, site_id)
    else:
        companies, as_of = [], date.today() - timedelta(days=1)
    engine = get_engine()
    counter, listener = _instrument(engine)
    client = TestClient(app)
    payload = {"company_ids": [str(company_id) for company_id in companies], "window": 30}
    headers = {"Authorization": "Bearer " + _token(org_id)}
    quieted = {}
    for logger_name in ("httpx", "httpcore", "sqlalchemy.engine", "sqlalchemy.pool"):
        quieted[logger_name] = logging.getLogger(logger_name).level
        logging.getLogger(logger_name).setLevel(logging.WARNING)
    try:
        for _ in range(warmup):
            response = client.post("/api/track/metrics/companies", json=payload, headers=headers)
            if response.status_code != 200:
                raise RuntimeError("warmup request failed with status " + str(response.status_code))
        samples = []
        statements = []
        result_counts = []
        for _ in range(runs):
            counter["count"] = 0
            started = time.perf_counter()
            response = client.post("/api/track/metrics/companies", json=payload, headers=headers)
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            if response.status_code != 200:
                raise RuntimeError("benchmark request failed with status " + str(response.status_code))
            body = response.json()
            samples.append(elapsed_ms)
            statements.append(counter["count"])
            result_counts.append(body["count"])
    finally:
        event.remove(engine, "before_cursor_execute", listener)
        for logger_name, level in quieted.items():
            logging.getLogger(logger_name).setLevel(level)
    p95 = percentile_nearest_rank(samples, 0.95)
    report = {
        "companies": len(companies),
        "runs": runs,
        "samples_ms": samples,
        "statements": statements,
        "result_counts": result_counts,
        "p95_ms": p95,
        "min_ms": min(samples),
        "max_ms": max(samples),
        "mean_ms": sum(samples) / len(samples),
        "as_of": as_of.isoformat(),
        "log_path": LOG_PATH,
    }
    if write_log:
        _write_log(report)
    return report


def _write_log(report: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Batch benchmark: POST /api/track/metrics/companies",
        "# companies=" + str(report["companies"])
        + " window=30 daily_rows_per_company=30 summary_day=" + report["as_of"],
        "# after seeding: TRUNCATE then ANALYZE both tables (planner stats fresh, autovacuum-equivalent)",
        "# transport=in-process ASGI (FastAPI TestClient) warmup=" + str(DEFAULT_WARMUP)
        + " runs=" + str(report["runs"]),
        "# durations are wall-clock milliseconds per full HTTP call",
    ]
    for index, (duration, statement_count, results) in enumerate(
        zip(report["samples_ms"], report["statements"], report["result_counts"]),
        1,
    ):
        lines.append(
            "run=" + str(index).zfill(2)
            + " duration_ms=" + format(duration, ".2f")
            + " statements=" + str(statement_count)
            + " results=" + str(results),
        )
    lines.append("# samples_ms=" + ", ".join(format(value, ".2f") for value in report["samples_ms"]))
    lines.append(
        "# p95_ms=" + format(report["p95_ms"], ".2f")
        + " (nearest-rank, n=" + str(report["runs"]) + ")"
    )
    lines.append(
        "# min_ms=" + format(report["min_ms"], ".2f")
        + " mean_ms=" + format(report["mean_ms"], ".2f")
        + " max_ms=" + format(report["max_ms"], ".2f")
    )
    lines.append(
        "# statements_per_batch: max=" + str(max(report["statements"]))
        + " limit=6 (one query per page, not per company)"
    )
    verdict = "PASS" if report["p95_ms"] < 300.0 else "FAIL"
    lines.append("# RESULT: " + verdict + " (p95 " + format(report["p95_ms"], ".2f") + " ms vs 300 ms budget)")
    LOG_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Batch metrics benchmark")
    parser.add_argument("--runs", type=int, default=DEFAULT_RUNS)
    args = parser.parse_args()
    report = run_benchmark(runs=args.runs)
    print("companies=200 window=30 runs=" + str(report["runs"]))
    print("samples_ms=" + ", ".join(format(value, ".2f") for value in report["samples_ms"]))
    print("p95_ms=" + format(report["p95_ms"], ".2f"))
    print("statements_per_batch_max=" + str(max(report["statements"])))
    print("log=" + str(LOG_PATH.relative_to(ROOT)).replace(os.sep, "/"))
    ok = report["p95_ms"] < 300.0 and max(report["statements"]) <= 6
    print("RESULT: " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
