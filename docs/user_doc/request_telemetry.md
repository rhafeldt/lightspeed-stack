# Request Telemetry Records

Lightspeed Core Stack can store one telemetry record per completed request in
the service database. Each record holds everything about the request in a
single row, so analytics do not have to combine Splunk events with OGX storage
tables.

## Overview

When enabled, a row is written to the `request_telemetry` table for:

- **Successful rlsapi v1 inference requests** (`/v1/infer`, used by the RHEL
  Lightspeed Command Line Assistant)
- **Completed Responses API requests** (`/v1/responses`) that passed shield
  moderation

Records are written in the background after the response is sent. A failure to
store a record is logged and never affects the request. NUL characters, which
PostgreSQL cannot store, are removed from stored text.

### Compared to Splunk events

| Data | Splunk event | `request_telemetry` row |
|------|--------------|-------------------------|
| Question and response | Yes | Yes |
| Org ID and system ID | Yes | Yes |
| Tokens, model, timing | Yes | Yes |
| Full model input (question plus stdin, attachments, terminal output) | No | Yes |
| System instructions | No | Yes |
| Tool calls and tool results (including MCP and OKP) | No | Yes |
| OGX conversation and response IDs | Conversation ID only (Responses API) | Yes |

The two features are independent. Either can be enabled without the other.

## Configuration

Add the `request_telemetry` section to your `lightspeed-stack.yaml`. Records
are written to the database configured in the `database` section:

```yaml
request_telemetry:
  enabled: true

database:
  postgres:
    host: postgres.example.com
    port: 5432
    db: lightspeed
    user: lightspeed
    password: ${env.POSTGRES_PASSWORD}
```

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `enabled` | bool | No | `false` | Store one record per completed request |

The table is created automatically at startup.

Configure a persistent database. When the `database` section is omitted, the
service falls back to a local SQLite file (`/tmp/lightspeed-stack.db`), which
is lost when a container restarts and is not shared between replicas.

## Data handling

Records contain end-user content: questions, attached files, terminal output,
tool output, and model responses, together with Red Hat organization and system
identifiers. Enable this feature only where storing that content is approved.
The service does not expire records; configure retention in the database.

When PII redaction is configured for `/v1/infer`, `model_input` holds the
redacted input that was sent to the model, but the `question` field holds the
question as submitted. `/v1/responses` does not redact input, so both fields
hold the input as submitted.

## Table schema

| Column | Type | Description |
|--------|------|-------------|
| `id` | string | Request ID (`/v1/infer`) or OGX response ID (`/v1/responses`) |
| `created_at` | timestamp | Time the record was stored |
| `endpoint` | string | Endpoint path that served the request |
| `org_id` | string | Red Hat organization ID, `auth_disabled` when RH Identity authentication is not used |
| `system_id` | string | Red Hat system or user ID, `auth_disabled` when RH Identity authentication is not used |
| `user_agent` | string | `User-Agent` header |
| `client_version` | string | CLA version from the request body (`/v1/infer` only) |
| `system_os`, `system_version`, `system_arch` | string | Client system info (`/v1/infer` only) |
| `conversation_id` | string | OGX conversation ID without the `conv_` prefix (`/v1/responses` only) |
| `response_id` | string | OGX response ID |
| `model` | string | Model in `provider/model` format |
| `question` | text | The user's question, without attached context |
| `model_input` | text | Input of this request as sent to the model. For `/v1/responses`, the request `input` (a string, or a JSON array of input items); conversation history that OGX adds server-side is not included |
| `instructions` | text | System instructions sent to the model |
| `response` | text | Final response text |
| `tool_calls` | JSON | List of tool calls (`id`, `name`, `args`, `type`). For `/v1/responses`, client-side tool calls are omitted when server tools are merged (`X-LCS-Merge-Server-Tools`) |
| `tool_results` | JSON | List of tool results (`id`, `status`, `content`, `type`, `round`) |
| `input_tokens`, `output_tokens` | integer | Token usage |
| `inference_time` | float | Request processing duration in seconds |

## Example queries

Questions and tool usage per organization over the last day:

```sql
SELECT org_id,
       count(*) AS requests,
       sum(json_array_length(tool_calls)) AS tool_calls
FROM request_telemetry
WHERE created_at > now() - interval '1 day'
GROUP BY org_id
ORDER BY requests DESC;
```

Requests that called a specific tool:

```sql
SELECT id, created_at, question
FROM request_telemetry, json_array_elements(tool_calls) AS call
WHERE call->>'name' = 'search_portal';
```
