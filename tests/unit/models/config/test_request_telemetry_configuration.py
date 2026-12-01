"""Unit tests for RequestTelemetryConfiguration model."""

import pytest
from pydantic import ValidationError

from configuration import AppConfig
from models.config import Configuration, RequestTelemetryConfiguration


def test_default_values() -> None:
    """Keep request telemetry storage disabled by default."""
    cfg = RequestTelemetryConfiguration()  # pyright: ignore[reportCallIssue]
    assert cfg.enabled is False


def test_enabled() -> None:
    """Allow request telemetry storage to be enabled explicitly."""
    cfg = RequestTelemetryConfiguration(enabled=True)
    assert cfg.enabled is True


def test_extra_fields_rejected() -> None:
    """Reject unknown fields in the request telemetry configuration."""
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        RequestTelemetryConfiguration(
            enabled=True, retention_days=30  # pyright: ignore[reportCallIssue]
        )


def test_app_config_default_and_override(minimal_config: AppConfig) -> None:
    """Expose request_telemetry on AppConfig and allow enabling it in Configuration.

    Args:
        minimal_config: Minimal loaded application configuration.

    """
    assert minimal_config.request_telemetry.enabled is False

    cfg = Configuration.model_validate(
        {
            "name": "test",
            "service": {"host": "localhost", "port": 8080},
            "ogx": {
                "api_key": "test-key",
                "url": "http://test.com:1234",
                "use_as_library_client": False,
            },
            "user_data_collection": {},
            "authentication": {"module": "noop"},
            "request_telemetry": {"enabled": True},
        }
    )
    assert cfg.request_telemetry.enabled is True
