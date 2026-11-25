"""Per-request telemetry records stored in the service database.

Writes one ``request_telemetry`` row per completed request so that the
question, full model input, response, tool calls, tool results, and Red Hat
identity for a request are available from a single source. Storage is
controlled by the ``request_telemetry.enabled`` configuration option and is
off by default.

Failures to store a record are logged and never propagate to the caller.
"""

import json
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from typing import Any, Optional

from fastapi import BackgroundTasks
from sqlalchemy.exc import SQLAlchemyError

from app.database import get_session
from configuration import configuration
from log import get_logger
from models.common.responses.contexts import ResponsesContext
from models.common.responses.responses_api_params import ResponsesApiParams
from models.common.turn_summary import TurnSummary
from models.database.request_telemetry import RequestTelemetry
from utils.responses import build_tool_call_summary
from utils.suid import get_suid, normalize_conversation_id

logger = get_logger(__name__)


@dataclass
class RequestTelemetryData:  # pylint: disable=too-many-instance-attributes
    """Data for one ``request_telemetry`` row.

    Attributes:
        id: Request ID (rlsapi v1) or OGX response ID (Responses API).
        endpoint: Endpoint path that served the request.
        org_id: Red Hat organization ID, or empty string.
        system_id: Red Hat system ID, or empty string.
        model: Model identifier in provider/model format.
        question: The user's question, without attached context.
        model_input: Exact input sent to the model.
        response: Final response text sent to the client.
        instructions: System instructions sent to the model.
        conversation_id: Normalized OGX conversation ID, when one exists.
        response_id: OGX response ID, when available.
        user_agent: User-Agent header of the request.
        client_version: Client version reported in the request body.
        system_os: Client operating system.
        system_version: Client operating system version.
        system_arch: Client CPU architecture.
        tool_calls: Tool calls made by the model, as dicts.
        tool_results: Tool results returned to the model, as dicts.
        input_tokens: Prompt tokens consumed.
        output_tokens: Completion tokens produced.
        inference_time: Request processing duration in seconds.

    """

    id: str
    endpoint: str
    org_id: str
    system_id: str
    model: str
    question: str
    model_input: str
    response: str
    instructions: Optional[str] = None
    conversation_id: Optional[str] = None
    response_id: Optional[str] = None
    user_agent: Optional[str] = None
    client_version: Optional[str] = None
    system_os: Optional[str] = None
    system_version: Optional[str] = None
    system_arch: Optional[str] = None
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    tool_results: list[dict[str, Any]] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    inference_time: float = 0.0


def is_request_telemetry_enabled() -> bool:
    """Return whether per-request telemetry storage is enabled.

    Returns:
        True when ``request_telemetry.enabled`` is set in the configuration.

    """
    return configuration.request_telemetry.enabled


def extract_tool_summaries(
    output_items: Optional[Iterable[Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract tool calls and tool results from Responses API output items.

    Args:
        output_items: The ``output`` list of an OGX response object, or None.

    Returns:
        Tuple of (tool_calls, tool_results) as lists of JSON-serializable dicts.

    """
    tool_calls: list[dict[str, Any]] = []
    tool_results: list[dict[str, Any]] = []
    for item in output_items or []:
        tool_call, tool_result = build_tool_call_summary(item)
        if tool_call is not None:
            tool_calls.append(tool_call.model_dump(mode="json"))
        if tool_result is not None:
            tool_results.append(tool_result.model_dump(mode="json"))
    return tool_calls, tool_results


def serialize_model_input(model_input: Any) -> str:
    """Serialize Responses API input into text for storage.

    Args:
        model_input: A string, or a list of input items (Pydantic models or dicts).

    Returns:
        The input string unchanged, or a JSON array of the input items.

    """
    if isinstance(model_input, str):
        return model_input
    items = [
        item.model_dump(mode="json") if hasattr(item, "model_dump") else item
        for item in model_input or []
    ]
    return json.dumps(items, default=str)


def store_request_telemetry(data: RequestTelemetryData) -> None:
    """Insert one ``request_telemetry`` row.

    Errors are logged and swallowed so telemetry never affects the request.

    Args:
        data: The record to store.

    """
    try:
        with get_session() as session:
            session.add(RequestTelemetry(**asdict(data)))
            session.commit()
        logger.debug("Stored request telemetry record %s", data.id)
    except (SQLAlchemyError, RuntimeError) as e:
        logger.error(
            "Failed to store request telemetry record %s: %s",
            data.id,
            type(e).__name__,
        )


def queue_request_telemetry(
    data: RequestTelemetryData,
    background_tasks: Optional[BackgroundTasks],
) -> None:
    """Store a telemetry record after the response is sent, when enabled.

    Uses ``background_tasks`` when available, otherwise stores immediately.
    No-op when request telemetry storage is disabled.

    Args:
        data: The record to store.
        background_tasks: FastAPI background task manager, or None.

    """
    if not is_request_telemetry_enabled():
        return
    if background_tasks is not None:
        background_tasks.add_task(store_request_telemetry, data)
    else:
        store_request_telemetry(data)


def queue_completed_response_telemetry(
    api_params: ResponsesApiParams,
    context: ResponsesContext,
    turn_summary: TurnSummary,
    inference_time: float,
    response_text: str,
) -> None:
    """Queue a telemetry record for a completed Responses API request.

    No-op when request telemetry storage is disabled or the request was
    blocked by moderation.

    Args:
        api_params: Responses API parameters for the completed request.
        context: Request-scoped Responses API context.
        turn_summary: Summary with tool calls, results, and token usage.
        inference_time: Request processing duration in seconds.
        response_text: Final text sent to the client.

    """
    if not is_request_telemetry_enabled():
        return
    if context.moderation_result.decision != "passed":
        return
    org_id, system_id = context.rh_identity_context
    data = RequestTelemetryData(
        id=turn_summary.id or get_suid(),
        endpoint=context.endpoint_path,
        org_id=org_id,
        system_id=system_id,
        model=api_params.model,
        question=context.input_text,
        model_input=serialize_model_input(api_params.input),
        response=response_text,
        instructions=api_params.instructions,
        conversation_id=normalize_conversation_id(api_params.conversation),
        response_id=turn_summary.id or None,
        user_agent=context.user_agent,
        tool_calls=[call.model_dump(mode="json") for call in turn_summary.tool_calls],
        tool_results=[
            result.model_dump(mode="json") for result in turn_summary.tool_results
        ],
        input_tokens=turn_summary.token_usage.input_tokens,
        output_tokens=turn_summary.token_usage.output_tokens,
        inference_time=inference_time,
    )
    queue_request_telemetry(data, context.background_tasks)
