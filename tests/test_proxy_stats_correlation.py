from __future__ import annotations

from dataclasses import fields

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from headroom.config import RequestMetrics  # noqa: E402
from headroom.proxy.models import RequestLog  # noqa: E402
from headroom.proxy.server import ProxyConfig, create_app  # noqa: E402
from headroom.storage.sqlite import SQLiteStorage  # noqa: E402

CORRELATION_ID = "hrc_0123456789abcdef0123456789abcdef"


def _entry(request_id: str, correlation_id: str | None = None) -> RequestLog:
    return RequestLog(
        request_id=request_id,
        correlation_id=correlation_id,
        timestamp="2026-08-25T12:00:00Z",
        provider="openai",
        model="subs-coding",
        input_tokens_original=100,
        input_tokens_optimized=40,
        output_tokens=10,
        tokens_saved=60,
        savings_percent=60.0,
        optimization_latency_ms=1.0,
        total_latency_ms=20.0,
        tags={},
        cache_hit=False,
        transforms_applied=["test"],
    )


def _client() -> TestClient:
    return TestClient(
        create_app(
            ProxyConfig(
                cache_enabled=False,
                rate_limit_enabled=False,
                cost_tracking_enabled=False,
            )
        ),
        base_url="http://127.0.0.1",
        client=("127.0.0.1", 12345),
    )


def test_stats_recent_requests_conditionally_serializes_correlation_only() -> None:
    with _client() as client:
        logger = client.app.state.proxy.logger
        logger.log(_entry("uncorrelated"))
        logger.log(_entry("correlated", CORRELATION_ID))

        rows = {row["request_id"]: row for row in client.get("/stats").json()["recent_requests"]}

    correlated = rows["correlated"]
    uncorrelated = rows["uncorrelated"]
    assert correlated["correlation_id"] == CORRELATION_ID
    assert "correlation_id" not in uncorrelated
    unchanged_correlated = {
        key: value for key, value in correlated.items() if key != "correlation_id"
    }
    assert unchanged_correlated == uncorrelated | {"request_id": "correlated"}


def test_stats_correlation_stays_joined_to_request_id_across_interleaved_append(
    monkeypatch,
) -> None:
    """An append landing between telemetry reads must not shift the correlation join."""

    with _client() as client:
        logger = client.app.state.proxy.logger
        for index in range(100):
            logger.log(_entry(f"request-{index}", f"hrc_{index:032x}"))

        appended = False

        def interleave(method):
            def wrapper(limit: int):
                nonlocal appended
                rows = method(limit)
                if not appended:
                    appended = True
                    logger.log(_entry("interleaved", f"hrc_{999:032x}"))
                return rows

            return wrapper

        monkeypatch.setattr(logger, "get_recent", interleave(logger.get_recent))
        rows = client.get("/stats").json()["recent_requests"]

    assert len(rows) == 25
    for row in rows:
        index = (
            999
            if row["request_id"] == "interleaved"
            else int(row["request_id"].removeprefix("request-"))
        )
        assert row["correlation_id"] == f"hrc_{index:032x}"


def test_correlation_does_not_change_savings_aggregates() -> None:
    with _client() as client:
        before = client.get("/stats").json()["persistent_savings"]
        client.app.state.proxy.logger.log(_entry("correlated", CORRELATION_ID))
        after = client.get("/stats").json()["persistent_savings"]

    assert after == before


def test_correlation_does_not_change_sdk_storage_schema(tmp_path) -> None:
    assert "correlation_id" not in {field.name for field in fields(RequestMetrics)}

    storage = SQLiteStorage(tmp_path / "metrics.db")
    try:
        columns = {
            row[1] for row in storage._get_conn().execute("PRAGMA table_info(requests)").fetchall()
        }
    finally:
        storage.close()

    assert "correlation_id" not in columns
