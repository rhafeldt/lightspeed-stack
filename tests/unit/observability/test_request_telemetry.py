"""Unit tests for per-request telemetry records stored in the service database."""

# pylint: disable=redefined-outer-name

import json
import logging
from collections.abc import Generator
from datetime import UTC, datetime
from typing import Any

import pytest
from ogx_api.openai_responses import (
    OpenAIResponseMessage,
)
from ogx_api.openai_responses import (
    OpenAIResponseOutputMessageFunctionToolCall as FunctionCall,
)
from ogx_api.openai_responses import (
    OpenAIResponseOutputMessageMCPCall as MCPCall,
)
from pydantic import BaseModel
from pytest_mock import MockerFixture
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app import database
from models.api.requests import ResponsesRequest
from models.common.turn_summary import (
    RAGContext,
    ToolCallSummary,
    ToolResultSummary,
    TurnSummary,
)
from models.database.base import Base
from models.database.request_telemetry import RequestTelemetry
from observability.request_telemetry import (
    RequestTelemetryData,
    extract_tool_summaries,
    is_request_telemetry_enabled,
    queue_completed_response_telemetry,
    queue_request_telemetry,
    serialize_model_input,
    store_request_telemetry,
    strip_nul_characters,
)
from tests.unit.app.endpoints.test_responses import build_api_params_and_context
from utils.token_counter import TokenCounter

MODULE = "observability.request_telemetry"
MOCK_AUTH = ("mock_user_id", "mock_username", False, "mock_token")
VALID_CONV_ID = "conv_e6afd7aaa97b49ce8f4f96a801b07893d9cb784d72e53e3c"
VALID_CONV_ID_NORMALIZED = "e6afd7aaa97b49ce8f4f96a801b07893d9cb784d72e53e3c"


def _make_data(**overrides: Any) -> RequestTelemetryData:
    """Build a RequestTelemetryData record with sensible defaults.

    Args:
        overrides: Field values overriding the defaults.

    Returns:
        RequestTelemetryData: The record.

    """
    values: dict[str, Any] = {
        "id": "req-1",
        "endpoint": "/v1/infer",
        "org_id": "org1",
        "system_id": "sys1",
        "model": "provider/model1",
        "question": "How do I list files?",
        "model_input": "How do I list files?\n\nstdin",
        "response": "Use ls.",
    }
    values.update(overrides)
    return RequestTelemetryData(**values)


def _set_enabled(mocker: MockerFixture, enabled: bool) -> None:
    """Patch the configuration used by the telemetry module.

    Args:
        mocker: The pytest mocker fixture.
        enabled: Value for ``request_telemetry.enabled``.

    """
    mock_config = mocker.Mock()
    mock_config.request_telemetry.enabled = enabled
    mocker.patch(f"{MODULE}.configuration", mock_config)


@pytest.fixture(name="sqlite_session_local")
def sqlite_session_local_fixture(
    mocker: MockerFixture,
) -> Generator[sessionmaker, None, None]:
    """Point app.database at an in-memory SQLite DB with all tables created.

    Args:
        mocker: The pytest mocker fixture.

    Yields:
        sessionmaker: Session factory bound to the in-memory database.

    """
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session_local = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    mocker.patch.object(database, "engine", engine)
    mocker.patch.object(database, "session_local", session_local)
    yield session_local
    engine.dispose()


# ---------------------------------------------------------------------------
# is_request_telemetry_enabled
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("enabled", [True, False])
def test_is_request_telemetry_enabled(mocker: MockerFixture, enabled: bool) -> None:
    """Reflect the request_telemetry.enabled configuration value.

    Args:
        mocker: The pytest mocker fixture.
        enabled: Configured value.

    """
    _set_enabled(mocker, enabled)
    assert is_request_telemetry_enabled() is enabled


# ---------------------------------------------------------------------------
# store_request_telemetry
# ---------------------------------------------------------------------------


def test_store_request_telemetry_writes_row(sqlite_session_local: sessionmaker) -> None:
    """Insert one row with all fields, JSON columns round-tripping.

    Args:
        sqlite_session_local: Session factory bound to the in-memory database.

    """
    tool_calls = [
        {
            "id": "call_1",
            "name": "mcp_tool",
            "args": {"server_label": "srv", "nested": {"a": [1, 2]}},
            "type": "mcp_call",
        }
    ]
    tool_results = [
        {
            "id": "call_1",
            "status": "success",
            "content": "output",
            "type": "mcp_call",
            "round": 1,
        }
    ]
    data = _make_data(
        instructions="You are helpful.",
        conversation_id=VALID_CONV_ID_NORMALIZED,
        response_id="resp_1",
        user_agent="CLA/0.1",
        client_version="0.1",
        system_os="RHEL",
        system_version="9.4",
        system_arch="x86_64",
        tool_calls=tool_calls,
        tool_results=tool_results,
        input_tokens=10,
        output_tokens=5,
        inference_time=1.5,
    )

    store_request_telemetry(data)

    session: Session
    with sqlite_session_local() as session:
        rows = session.query(RequestTelemetry).all()
        assert len(rows) == 1
        row = rows[0]
        assert row.id == "req-1"
        assert row.endpoint == "/v1/infer"
        assert row.org_id == "org1"
        assert row.system_id == "sys1"
        assert row.model == "provider/model1"
        assert row.question == "How do I list files?"
        assert row.model_input == "How do I list files?\n\nstdin"
        assert row.response == "Use ls."
        assert row.instructions == "You are helpful."
        assert row.conversation_id == VALID_CONV_ID_NORMALIZED
        assert row.response_id == "resp_1"
        assert row.user_agent == "CLA/0.1"
        assert row.client_version == "0.1"
        assert row.system_os == "RHEL"
        assert row.system_version == "9.4"
        assert row.system_arch == "x86_64"
        assert row.tool_calls == tool_calls
        assert row.tool_results == tool_results
        assert row.input_tokens == 10
        assert row.output_tokens == 5
        assert row.inference_time == 1.5
        assert row.created_at is not None


def test_store_request_telemetry_defaults(sqlite_session_local: sessionmaker) -> None:
    """Store optional fields as NULL and empty tool lists as empty JSON arrays.

    Args:
        sqlite_session_local: Session factory bound to the in-memory database.

    """
    store_request_telemetry(_make_data())

    with sqlite_session_local() as session:
        row = session.get(RequestTelemetry, "req-1")
        assert row is not None
        assert row.instructions is None
        assert row.conversation_id is None
        assert row.response_id is None
        assert row.tool_calls == []
        assert row.tool_results == []
        assert row.input_tokens == 0


def test_store_request_telemetry_duplicate_id_is_swallowed(
    sqlite_session_local: sessionmaker, caplog: pytest.LogCaptureFixture
) -> None:
    """Log and swallow an IntegrityError for a duplicate primary key.

    Args:
        sqlite_session_local: Session factory bound to the in-memory database.
        caplog: Pytest log capture fixture.

    """
    store_request_telemetry(_make_data())
    with caplog.at_level(logging.ERROR):
        store_request_telemetry(_make_data(response="other"))

    assert "IntegrityError" in caplog.text
    with sqlite_session_local() as session:
        assert session.query(RequestTelemetry).count() == 1


def test_store_request_telemetry_sqlalchemy_error_is_logged(
    mocker: MockerFixture, caplog: pytest.LogCaptureFixture
) -> None:
    """Log and swallow SQLAlchemy errors raised by the session.

    Args:
        mocker: The pytest mocker fixture.
        caplog: Pytest log capture fixture.

    """
    mock_session = mocker.MagicMock()
    mock_session.__enter__.return_value = mock_session
    mock_session.commit.side_effect = OperationalError("INSERT", {}, Exception("x"))
    mocker.patch(f"{MODULE}.get_session", return_value=mock_session)

    with caplog.at_level(logging.ERROR):
        store_request_telemetry(_make_data())

    mock_session.add.assert_called_once()
    assert "Failed to store request telemetry record req-1" in caplog.text
    assert "OperationalError" in caplog.text
    # User content must not leak into the log
    assert "How do I list files?" not in caplog.text


def test_store_request_telemetry_db_not_initialized_is_logged(
    mocker: MockerFixture, caplog: pytest.LogCaptureFixture
) -> None:
    """Log and swallow the RuntimeError raised when the DB is not initialized.

    Args:
        mocker: The pytest mocker fixture.
        caplog: Pytest log capture fixture.

    """
    mocker.patch.object(database, "session_local", None)

    with caplog.at_level(logging.ERROR):
        store_request_telemetry(_make_data())

    assert "Failed to store request telemetry record req-1" in caplog.text
    assert "RuntimeError" in caplog.text


# ---------------------------------------------------------------------------
# queue_request_telemetry
# ---------------------------------------------------------------------------


def test_queue_request_telemetry_disabled_is_noop(
    mocker: MockerFixture, mock_background_tasks: Any
) -> None:
    """Do nothing when request telemetry storage is disabled.

    Args:
        mocker: The pytest mocker fixture.
        mock_background_tasks: Mock FastAPI BackgroundTasks.

    """
    _set_enabled(mocker, False)
    mock_store = mocker.patch(f"{MODULE}.store_request_telemetry")

    queue_request_telemetry(_make_data(), mock_background_tasks)
    queue_request_telemetry(_make_data(), None)

    mock_background_tasks.add_task.assert_not_called()
    mock_store.assert_not_called()


def test_queue_request_telemetry_uses_background_tasks(
    mocker: MockerFixture, mock_background_tasks: Any
) -> None:
    """Queue the store function as a background task when available.

    Args:
        mocker: The pytest mocker fixture.
        mock_background_tasks: Mock FastAPI BackgroundTasks.

    """
    _set_enabled(mocker, True)
    mock_store = mocker.patch(f"{MODULE}.store_request_telemetry")
    data = _make_data()

    queue_request_telemetry(data, mock_background_tasks)

    mock_background_tasks.add_task.assert_called_once_with(mock_store, data)
    mock_store.assert_not_called()


def test_queue_request_telemetry_without_background_tasks_stores_now(
    mocker: MockerFixture,
) -> None:
    """Store immediately when no background task manager is available.

    Args:
        mocker: The pytest mocker fixture.

    """
    _set_enabled(mocker, True)
    mock_store = mocker.patch(f"{MODULE}.store_request_telemetry")
    data = _make_data()

    queue_request_telemetry(data, None)

    mock_store.assert_called_once_with(data)


def test_queue_request_telemetry_end_to_end(
    mocker: MockerFixture, sqlite_session_local: sessionmaker
) -> None:
    """Write a row to the database when enabled without background tasks.

    Args:
        mocker: The pytest mocker fixture.
        sqlite_session_local: Session factory bound to the in-memory database.

    """
    _set_enabled(mocker, True)

    queue_request_telemetry(_make_data(id="req-e2e"), None)

    with sqlite_session_local() as session:
        assert session.get(RequestTelemetry, "req-e2e") is not None


# ---------------------------------------------------------------------------
# extract_tool_summaries
# ---------------------------------------------------------------------------


def test_extract_tool_summaries_none() -> None:
    """Return empty lists when there are no output items."""
    assert extract_tool_summaries(None) == ([], [])
    assert extract_tool_summaries([]) == ([], [])


def test_extract_tool_summaries_function_and_mcp_calls() -> None:
    """Dump function_call and mcp_call items into JSON-serializable dicts."""
    function_call = FunctionCall(
        call_id="call_fn",
        name="get_weather",
        arguments='{"city": "Brno"}',
    )
    mcp_call = MCPCall(
        id="mcp_1",
        name="search_docs",
        arguments='{"query": "ls"}',
        server_label="docs",
        output="ls lists files",
    )
    message = OpenAIResponseMessage(role="assistant", content="answer")

    tool_calls, tool_results = extract_tool_summaries(
        [function_call, message, mcp_call]
    )

    assert tool_calls == [
        {
            "id": "call_fn",
            "name": "get_weather",
            "args": {"city": "Brno"},
            "type": "function_call",
        },
        {
            "id": "mcp_1",
            "name": "search_docs",
            "args": {"query": "ls", "server_label": "docs"},
            "type": "mcp_call",
        },
    ]
    assert len(tool_results) == 1
    assert tool_results[0]["id"] == "mcp_1"
    assert tool_results[0]["status"] == "success"
    assert tool_results[0]["content"] == "ls lists files"
    # Must be storable in a JSON column
    json.dumps([tool_calls, tool_results])


# ---------------------------------------------------------------------------
# serialize_model_input
# ---------------------------------------------------------------------------


class _InputItem(BaseModel):
    """Simple pydantic input item used for serialization tests."""

    role: str
    content: str


def test_serialize_model_input_str_passthrough() -> None:
    """Return string input unchanged."""
    assert serialize_model_input("plain question") == "plain question"
    assert serialize_model_input("") == ""


def test_serialize_model_input_items() -> None:
    """Serialize a list of pydantic models and dicts as a JSON array."""
    result = serialize_model_input(
        [
            _InputItem(role="user", content="hi"),
            {"type": "message", "role": "assistant", "content": "hello"},
        ]
    )
    assert json.loads(result) == [
        {"role": "user", "content": "hi"},
        {"type": "message", "role": "assistant", "content": "hello"},
    ]


def test_serialize_model_input_real_ogx_message() -> None:
    """Serialize OGX input message models."""
    result = serialize_model_input(
        [OpenAIResponseMessage(role="user", content="question")]
    )
    parsed = json.loads(result)
    assert parsed[0]["role"] == "user"
    assert parsed[0]["content"] == "question"


def test_serialize_model_input_none() -> None:
    """Serialize None as an empty JSON array."""
    assert serialize_model_input(None) == "[]"


# ---------------------------------------------------------------------------
# queue_completed_response_telemetry
# ---------------------------------------------------------------------------


def _build_completed(
    mocker: MockerFixture,
    background_tasks: Any,
    decision: str = "passed",
) -> tuple[Any, Any, TurnSummary]:
    """Build api_params, context and turn summary for a completed request.

    Args:
        mocker: The pytest mocker fixture.
        background_tasks: Background task manager for the context.
        decision: Moderation decision.

    Returns:
        Tuple of (api_params, context, turn_summary).

    """
    request = ResponsesRequest(
        input="How do I list files?",
        model="provider/model1",
        conversation=VALID_CONV_ID,
        instructions="Be brief.",
    )
    moderation = mocker.Mock()
    moderation.decision = decision
    api_params, context = build_api_params_and_context(
        updated_request=request,
        client=mocker.Mock(),
        auth=MOCK_AUTH,
        input_text="How do I list files?",
        started_at=datetime.now(UTC),
        moderation_result=moderation,
        inline_rag_context=RAGContext(),
        background_tasks=background_tasks,
        rh_identity_context=("org1", "sys1"),
        endpoint_path="/v1/responses",
        user_agent="test-agent/1.0",
    )
    turn_summary = TurnSummary(
        id="resp_123",
        llm_response="Use ls.",
        tool_calls=[
            ToolCallSummary(
                id="call_1", name="search", args={"q": "ls"}, type="mcp_call"
            )
        ],
        tool_results=[
            ToolResultSummary(
                id="call_1",
                status="success",
                content="found",
                type="mcp_call",
                round=1,
            )
        ],
        token_usage=TokenCounter(input_tokens=100, output_tokens=50),
    )
    return api_params, context, turn_summary


def test_queue_completed_response_telemetry_disabled(
    mocker: MockerFixture, mock_background_tasks: Any
) -> None:
    """Do nothing when request telemetry storage is disabled.

    Args:
        mocker: The pytest mocker fixture.
        mock_background_tasks: Mock FastAPI BackgroundTasks.

    """
    _set_enabled(mocker, False)
    mock_queue = mocker.patch(f"{MODULE}.queue_request_telemetry")
    api_params, context, turn_summary = _build_completed(mocker, mock_background_tasks)

    queue_completed_response_telemetry(
        api_params, context, turn_summary, 1.0, "Use ls."
    )

    mock_queue.assert_not_called()
    mock_background_tasks.add_task.assert_not_called()


def test_queue_completed_response_telemetry_moderation_blocked(
    mocker: MockerFixture, mock_background_tasks: Any
) -> None:
    """Do nothing when the request was blocked by moderation.

    Args:
        mocker: The pytest mocker fixture.
        mock_background_tasks: Mock FastAPI BackgroundTasks.

    """
    _set_enabled(mocker, True)
    mock_queue = mocker.patch(f"{MODULE}.queue_request_telemetry")
    api_params, context, turn_summary = _build_completed(
        mocker, mock_background_tasks, decision="blocked"
    )

    queue_completed_response_telemetry(
        api_params, context, turn_summary, 1.0, "Use ls."
    )

    mock_queue.assert_not_called()


def test_queue_completed_response_telemetry_builds_record(
    mocker: MockerFixture, mock_background_tasks: Any
) -> None:
    """Build the record from api_params, context and turn summary.

    Args:
        mocker: The pytest mocker fixture.
        mock_background_tasks: Mock FastAPI BackgroundTasks.

    """
    _set_enabled(mocker, True)
    mock_queue = mocker.patch(f"{MODULE}.queue_request_telemetry")
    api_params, context, turn_summary = _build_completed(mocker, mock_background_tasks)

    queue_completed_response_telemetry(
        api_params, context, turn_summary, 2.5, "Use ls."
    )

    mock_queue.assert_called_once()
    data, background_tasks = mock_queue.call_args[0]
    assert background_tasks is mock_background_tasks
    assert isinstance(data, RequestTelemetryData)
    assert data == RequestTelemetryData(
        id="resp_123",
        endpoint="/v1/responses",
        org_id="org1",
        system_id="sys1",
        model="provider/model1",
        question="How do I list files?",
        model_input="How do I list files?",
        response="Use ls.",
        instructions="Be brief.",
        conversation_id=VALID_CONV_ID_NORMALIZED,
        response_id="resp_123",
        user_agent="test-agent/1.0",
        tool_calls=[
            {"id": "call_1", "name": "search", "args": {"q": "ls"}, "type": "mcp_call"}
        ],
        tool_results=[
            {
                "id": "call_1",
                "status": "success",
                "content": "found",
                "type": "mcp_call",
                "round": 1,
            }
        ],
        input_tokens=100,
        output_tokens=50,
        inference_time=2.5,
    )


def test_queue_completed_response_telemetry_without_response_id(
    mocker: MockerFixture, mock_background_tasks: Any
) -> None:
    """Generate a record ID and leave response_id empty when the summary has no ID.

    Args:
        mocker: The pytest mocker fixture.
        mock_background_tasks: Mock FastAPI BackgroundTasks.

    """
    _set_enabled(mocker, True)
    mock_queue = mocker.patch(f"{MODULE}.queue_request_telemetry")
    mocker.patch(f"{MODULE}.get_suid", return_value="generated-id")
    api_params, context, turn_summary = _build_completed(mocker, mock_background_tasks)
    turn_summary.id = ""

    queue_completed_response_telemetry(
        api_params, context, turn_summary, 1.0, "Use ls."
    )

    data = mock_queue.call_args[0][0]
    assert data.id == "generated-id"
    assert data.response_id is None


def test_strip_nul_characters_nested() -> None:
    """Remove NUL characters from strings nested in lists and dicts."""
    value = {"a": "x\x00y", "b": ["\x00z", 3, None], "c": {"d": "w\x00"}}

    assert strip_nul_characters(value) == {
        "a": "xy",
        "b": ["z", 3, None],
        "c": {"d": "w"},
    }
    assert strip_nul_characters(7) == 7


def test_store_request_telemetry_strips_nul_characters(
    sqlite_session_local: sessionmaker,
) -> None:
    """Store a row with NUL characters removed from text and JSON fields.

    PostgreSQL rejects NUL characters, so they are removed before the insert.

    Args:
        sqlite_session_local: Session factory bound to an in-memory SQLite DB.

    """
    store_request_telemetry(
        _make_data(
            question="pwd\x00?",
            model_input="pwd\x00?\n\nbinary\x00stdin",
            tool_calls=[{"id": "c1", "name": "t", "args": {"q": "a\x00b"}}],
        )
    )

    with sqlite_session_local() as session:
        row = session.get(RequestTelemetry, "req-1")
        assert row is not None
        assert row.question == "pwd?"
        assert row.model_input == "pwd?\n\nbinarystdin"
        assert row.tool_calls == [{"id": "c1", "name": "t", "args": {"q": "ab"}}]


def test_store_request_telemetry_non_sqlalchemy_error_is_logged(
    mocker: MockerFixture, caplog: pytest.LogCaptureFixture
) -> None:
    """Log and swallow errors that are not SQLAlchemy errors.

    psycopg2 raises a plain ValueError for some invalid values, which
    SQLAlchemy does not wrap.

    Args:
        mocker: The pytest mocker fixture.
        caplog: Pytest log capture fixture.

    """
    mock_session = mocker.MagicMock()
    mock_session.__enter__.return_value = mock_session
    mock_session.commit.side_effect = ValueError("bad value")
    mocker.patch(f"{MODULE}.get_session", return_value=mock_session)

    with caplog.at_level(logging.ERROR):
        store_request_telemetry(_make_data())

    assert "Failed to store request telemetry record req-1: ValueError" in caplog.text


def test_queue_completed_response_telemetry_build_error_is_logged(
    mocker: MockerFixture,
    mock_background_tasks: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Log and skip the record when building it raises.

    Args:
        mocker: The pytest mocker fixture.
        mock_background_tasks: Mock FastAPI BackgroundTasks.
        caplog: Pytest log capture fixture.

    """
    _set_enabled(mocker, True)
    mock_queue = mocker.patch(f"{MODULE}.queue_request_telemetry")
    mocker.patch(f"{MODULE}.serialize_model_input", side_effect=TypeError("boom"))
    api_params, context, turn_summary = _build_completed(mocker, mock_background_tasks)

    with caplog.at_level(logging.ERROR):
        queue_completed_response_telemetry(
            api_params, context, turn_summary, 1.0, "Use ls."
        )

    mock_queue.assert_not_called()
    assert "Failed to build request telemetry record: TypeError" in caplog.text
