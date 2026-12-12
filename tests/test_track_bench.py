"""AC2 benchmark test: 200 companies, P95 under 300 ms, bounded statements."""

from __future__ import annotations

import pytest

from bench import p95_200


@pytest.mark.bench
def test_batch_of_200_stays_under_300ms_at_p95():
    report = p95_200.run_benchmark(runs=30, warmup=10, write_log=True)
    assert report["companies"] == 200
    assert report["result_counts"] == [200] * report["runs"]
    assert report["p95_ms"] < 300.0
    assert max(report["statements"]) <= 6
    assert report["log_path"].exists()

