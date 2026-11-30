"""Per-request telemetry record model."""

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import JSON, DateTime, Float, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from models.database.base import Base


class RequestTelemetry(Base):  # pylint: disable=too-few-public-methods
    """One row per completed request on the rlsapi v1 and Responses endpoints.

    Combines the fields sent to Splunk (identity, tokens, timing) with the
    full model input, tool calls, and tool results, so a single row describes
    the whole request.
    """

    __tablename__ = "request_telemetry"

    # Request ID (rlsapi v1) or OGX response ID (Responses API)
    id: Mapped[str] = mapped_column(primary_key=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),  # pylint: disable=not-callable
        index=True,
    )

    # Endpoint that served the request, e.g. "/v1/infer" or "/v1/responses"
    endpoint: Mapped[str] = mapped_column(index=True)

    # Red Hat identity context; "auth_disabled" when RH Identity auth is not used
    org_id: Mapped[str] = mapped_column(default="", index=True)
    system_id: Mapped[str] = mapped_column(default="", index=True)

    user_agent: Mapped[Optional[str]] = mapped_column(nullable=True)
    client_version: Mapped[Optional[str]] = mapped_column(nullable=True)
    system_os: Mapped[Optional[str]] = mapped_column(nullable=True)
    system_version: Mapped[Optional[str]] = mapped_column(nullable=True)
    system_arch: Mapped[Optional[str]] = mapped_column(nullable=True)

    # Links back to OGX storage (normalized conversation ID, OGX response ID)
    conversation_id: Mapped[Optional[str]] = mapped_column(nullable=True, index=True)
    response_id: Mapped[Optional[str]] = mapped_column(nullable=True, index=True)

    model: Mapped[str] = mapped_column(default="")

    # The user's question, without attached context
    question: Mapped[str] = mapped_column(Text, default="")

    # Input of this request as sent to the model (after PII redaction, when
    # configured). Excludes conversation history added server-side by OGX.
    model_input: Mapped[str] = mapped_column(Text, default="")

    # System instructions sent to the model
    instructions: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    response: Mapped[str] = mapped_column(Text, default="")

    # Lists of ToolCallSummary / ToolResultSummary dicts
    tool_calls: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    tool_results: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)

    input_tokens: Mapped[int] = mapped_column(default=0)
    output_tokens: Mapped[int] = mapped_column(default=0)

    # Request processing duration in seconds
    inference_time: Mapped[float] = mapped_column(Float, default=0.0)
