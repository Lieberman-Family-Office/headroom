from __future__ import annotations

import logging
import re

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from headroom.proxy.server import ProxyConfig, create_app  # noqa: E402
from headroom.proxy.wire_debug_redaction_policy import (  # noqa: E402
    WIRE_DEBUG_REDACTED,
    redact_for_wire_debug,
    should_redact_key,
)


def test_wire_debug_redacts_direct_secret_keys() -> None:
    redacted = redact_for_wire_debug(
        {
            "Authorization": "Bearer test-token",
            "x-api-key": "sk-test",
            "safe": "visible",
        }
    )

    assert redacted == {
        "Authorization": WIRE_DEBUG_REDACTED,
        "x-api-key": WIRE_DEBUG_REDACTED,
        "safe": "visible",
    }


def test_wire_debug_redacts_nested_secret_suffixes() -> None:
    redacted = redact_for_wire_debug(
        {
            "messages": [
                {"content": "visible", "service_access_token": "secret-token"},
                {"metadata": {"database_password": "secret-password", "trace_id": "abc"}},
            ]
        }
    )

    assert redacted["messages"][0]["content"] == "visible"
    assert redacted["messages"][0]["service_access_token"] == WIRE_DEBUG_REDACTED
    assert redacted["messages"][1]["metadata"]["database_password"] == WIRE_DEBUG_REDACTED
    assert redacted["messages"][1]["metadata"]["trace_id"] == "abc"


def test_wire_debug_key_matching_normalizes_dashes_and_case() -> None:
    assert should_redact_key("Anthropic-API-Key")
    assert should_redact_key("custom-refresh-token")
    assert not should_redact_key("token_count")


def test_wire_debug_redacts_exact_correlation_header_only() -> None:
    correlation_id = "hrc_0123456789abcdef0123456789abcdef"

    redacted = redact_for_wire_debug(
        {
            "x-9router-correlation-id": correlation_id,
            "X-9Router-Correlation-ID": correlation_id,
            "x-9router-correlation-id-extra": correlation_id,
            "prefix-x-9router-correlation-id": correlation_id,
            "x-9router-correlation": correlation_id,
            "x-safe-header": "visible",
        }
    )

    assert redacted == {
        "x-9router-correlation-id": WIRE_DEBUG_REDACTED,
        "X-9Router-Correlation-ID": WIRE_DEBUG_REDACTED,
        "x-9router-correlation-id-extra": correlation_id,
        "prefix-x-9router-correlation-id": correlation_id,
        "x-9router-correlation": correlation_id,
        "x-safe-header": "visible",
    }


def test_proxy_inbound_request_log_redacts_correlation_header_value() -> None:
    correlation_id = "hrc_0123456789abcdef0123456789abcdef"
    target = logging.getLogger("headroom.proxy")
    captured: list[logging.LogRecord] = []

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured.append(record)

    handler = Capture(level=logging.INFO)
    prior_level = target.level
    target.addHandler(handler)
    target.setLevel(logging.INFO)
    app = create_app(
        ProxyConfig(
            optimize=False,
            cache_enabled=False,
            rate_limit_enabled=False,
            cost_tracking_enabled=False,
        )
    )

    async def no_lifespan_work() -> None:
        return None

    app.state.proxy.startup = no_lifespan_work
    app.state.proxy.shutdown = no_lifespan_work
    try:
        with TestClient(
            app,
            base_url="http://127.0.0.1",
            client=("127.0.0.1", 12345),
        ) as client:
            response = client.post(
                "/v1/compress",
                json={"messages": [], "model": "gpt-4"},
                headers={"X-9Router-Correlation-ID": correlation_id},
            )
    finally:
        target.removeHandler(handler)
        target.setLevel(prior_level)

    assert response.status_code == 200
    inbound = next(
        record.getMessage()
        for record in captured
        if "event=proxy_inbound_request " in record.getMessage()
    )
    assert correlation_id not in inbound
    assert re.search(r"hrc_[0-9a-f]{32}", inbound) is None
    assert '"x-9router-correlation-id": "[REDACTED]"' in inbound
