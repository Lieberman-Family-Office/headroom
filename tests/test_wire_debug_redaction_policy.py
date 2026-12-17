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
    assert "x-9router-correlation-id" not in inbound.lower()
    assert '"dropped_headers"' in inbound


def test_wire_debug_redacts_proxy_authorization() -> None:
    redacted = redact_for_wire_debug(
        {"Proxy-Authorization": "Basic dXNlcjpwYXNz", "user-agent": "codex/1.0"}
    )

    assert redacted["Proxy-Authorization"] == WIRE_DEBUG_REDACTED
    assert redacted["user-agent"] == "codex/1.0"


def test_wire_debug_redacts_any_token_suffix() -> None:
    for key in (
        "auth_token",
        "session_token",
        "api_token",
        "github_token",
        "x-amz-security-token",
        "google_id_token",
    ):
        assert should_redact_key(key), key


def test_wire_debug_redacts_credentials_and_secret_key() -> None:
    for key in ("credentials", "aws_credentials", "secret_key", "aws_secret_key"):
        assert should_redact_key(key), key


def test_wire_debug_keeps_token_usage_counters_visible() -> None:
    for key in (
        "max_tokens",
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "cache_read_input_tokens",
        "token_count",
    ):
        assert not should_redact_key(key), key


def test_wire_debug_redacts_codex_attestation_header() -> None:
    # The inbound request log line runs every header through this policy, so
    # without it each Codex request wrote the ~4 KB signed attestation to proxy.log.
    redacted = redact_for_wire_debug(
        {"x-oai-attestation": '{"v":1,"s":1,"t":"signed"}', "x-codex-window-id": "w:1"}
    )

    assert redacted == {"x-oai-attestation": WIRE_DEBUG_REDACTED, "x-codex-window-id": "w:1"}


def test_wire_debug_redacts_any_name_with_a_secret_word() -> None:
    for key in (
        "x-internal-ops-key",
        "x-functions-key",
        "Ocp-Apim-Subscription-Key",
        "apikey",
        "x-apikey",
        "X-Auth-Token-Id",
        "x-amz-signature",
        "x-claude-code-session-id",
        "client_secret_value",
        "xauthtoken",
        "x-ms-client-principal",
        "X-Forwarded-Client-Cert",
    ):
        assert should_redact_key(key), key


def test_wire_debug_keeps_routing_and_identity_headers_readable() -> None:
    for key in (
        "anthropic-version",
        "anthropic-beta",
        "x-headroom-user",
        "x-headroom-principal",
        "x-headroom-app",
        "content-type",
        "author",
        "model",
    ):
        assert not should_redact_key(key), key


def test_wire_debug_keeps_codex_auth_routing_metadata_readable() -> None:
    metadata = {"auth_mode": "chatgpt", "is_chatgpt_auth": True, "x-auth-token": "t"}

    assert redact_for_wire_debug(metadata) == {
        "auth_mode": "chatgpt",
        "is_chatgpt_auth": True,
        "x-auth-token": WIRE_DEBUG_REDACTED,
    }
