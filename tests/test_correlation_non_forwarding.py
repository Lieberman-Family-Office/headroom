from __future__ import annotations

import inspect
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from headroom.proxy.server import ProxyConfig, create_app  # noqa: E402

CORRELATIONS = (
    "hrc_0123456789abcdef0123456789abcdef",
    "hrc_fedcba9876543210fedcba9876543210",
)
BODY = {
    "messages": [{"role": "user", "content": "message sentinel"}],
    "model": "gpt-4",
    "tools": [{"type": "function", "function": {"name": "tool_sentinel"}}],
}


def _client() -> TestClient:
    return TestClient(
        create_app(
            ProxyConfig(
                optimize=True,
                cache_enabled=False,
                rate_limit_enabled=False,
                cost_tracking_enabled=False,
            )
        ),
        base_url="http://127.0.0.1",
        client=("127.0.0.1", 12345),
    )


def _result(messages: list[dict[str, object]]) -> SimpleNamespace:
    return SimpleNamespace(
        messages=messages,
        tokens_before=4,
        tokens_after=4,
        transforms_applied=[],
        transforms_summary={},
        markers_inserted=[],
    )


def test_fake_transform_boundary_never_receives_correlation_or_tool_schema(monkeypatch) -> None:
    with _client() as client:
        proxy = client.app.state.proxy
        apply = Mock(return_value=_result(BODY["messages"]))

        async def run(function, *, timeout):
            assert timeout > 0
            closure = inspect.getclosurevars(function)
            boundary = json.dumps(
                {"nonlocals": closure.nonlocals, "globals": closure.globals},
                default=repr,
            )
            assert CORRELATIONS[0] not in boundary
            assert "X-9Router-Correlation-ID" not in boundary
            assert "tool_sentinel" not in boundary
            return function()

        record_outcome = AsyncMock()
        monkeypatch.setattr(proxy, "_run_compression_in_executor", run)
        monkeypatch.setattr(proxy.openai_pipeline, "apply", apply)
        monkeypatch.setattr(proxy, "_record_request_outcome", record_outcome)

        response = client.post(
            "/v1/compress",
            json=BODY,
            headers={"X-9Router-Correlation-ID": CORRELATIONS[0]},
        )

    assert response.status_code == 200
    assert CORRELATIONS[0] not in json.dumps(response.json())
    assert record_outcome.await_args.args[0].correlation_id == CORRELATIONS[0]


def test_distinct_correlations_keep_distinct_internal_request_ids(monkeypatch) -> None:
    with _client() as client:
        proxy = client.app.state.proxy
        monkeypatch.setattr(
            proxy,
            "_run_compression_in_executor",
            AsyncMock(side_effect=lambda fn, **kwargs: fn()),
        )
        record_outcome = AsyncMock()
        monkeypatch.setattr(proxy, "_record_request_outcome", record_outcome)

        for correlation in CORRELATIONS:
            response = client.post(
                "/v1/compress",
                json=BODY,
                headers={"X-9Router-Correlation-ID": correlation},
            )
            assert response.status_code == 200

    outcomes = [call.args[0] for call in record_outcome.await_args_list]
    assert [outcome.correlation_id for outcome in outcomes] == list(CORRELATIONS)
    assert len({outcome.request_id for outcome in outcomes}) == 2
    assert not {outcome.request_id for outcome in outcomes} & set(CORRELATIONS)


def test_absent_correlation_keeps_boundary_and_response_compatible(monkeypatch) -> None:
    with _client() as client:
        proxy = client.app.state.proxy
        result = _result(BODY["messages"])
        transform = AsyncMock(
            return_value=(result, result.messages, result.tokens_before, result.tokens_after, None)
        )
        record_outcome = AsyncMock()
        monkeypatch.setattr(proxy, "_run_compression_in_executor", transform)
        monkeypatch.setattr(proxy, "_record_request_outcome", record_outcome)

        response = client.post("/v1/compress", json=BODY)

    assert response.status_code == 200
    assert response.json() == {
        "messages": BODY["messages"],
        "tokens_before": 4,
        "tokens_after": 4,
        "tokens_saved": 0,
        "compression_ratio": 1.0,
        "transforms_applied": [],
        "transforms_summary": {},
        "ccr_hashes": [],
    }
    assert record_outcome.await_args.args[0].correlation_id is None
