# Splunk HEC Integration

Lightspeed Core Stack can send inference telemetry events to Splunk via the HTTP Event Collector (HEC) protocol for monitoring and analytics.

## Overview

When enabled, the service sends telemetry events for:

- **Successful inference requests** (`infer_with_llm` sourcetype)
- **Failed inference requests** (`infer_error` sourcetype)
- **Shield-blocked inference requests** (`infer_shield_blocked` sourcetype)
- **Responses API requests** (`responses_completed`, `responses_error`, `responses_shield_blocked` sourcetypes)

Events are sent asynchronously in the background and never block or affect the main request flow.

## Configuration

Add the `splunk` section to your `lightspeed-stack.yaml`:

```yaml
splunk:
  enabled: true
  url: "https://splunk.corp.example.com:8088/services/collector"
  token_path: "/var/secrets/splunk-hec-token"
  index: "rhel_lightspeed"
  source: "lightspeed-stack"
  timeout: 5
  verify_ssl: true

deployment_environment: "production"
```

### Configuration Options

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `enabled` | bool | No | `false` | Enable/disable Splunk integration |
| `url` | string | Yes* | - | Splunk HEC endpoint URL |
| `token_path` | string | Yes* | - | Path to file containing HEC token |
| `index` | string | Yes* | - | Target Splunk index |
| `source` | string | No | `lightspeed-stack` | Event source identifier |
| `timeout` | int | No | `5` | HTTP timeout in seconds |
| `verify_ssl` | bool | No | `true` | Verify SSL certificates |

*Required when `enabled: true`

### Token File

Store your HEC token in a file (not directly in the config):

```bash
echo "your-hec-token-here" > /var/secrets/splunk-hec-token
chmod 600 /var/secrets/splunk-hec-token
```

The token is read from file on each request, supporting rotation without service restart.

## Event Format

`/v1/infer` events follow the rlsapi telemetry format for consistency with existing analytics. `/v1/responses` events use the [Responses format](#responses-event-payload).

### HEC Envelope

```json
{
    "time": 1737470400,
    "host": "pod-lcs-abc123",
    "source": "lightspeed-stack (v1.0.0)",
    "sourcetype": "infer_with_llm",
    "index": "rhel_lightspeed",
    "event": { ... }
}
```

### Event Payload

```json
{
    "question": "How do I configure SSH?",
    "refined_questions": [],
    "context": "piped stdin\n\nattachment contents\n\nterminal output",
    "response": "To configure SSH, edit /etc/ssh/sshd_config...",
    "inference_time": 2.34,
    "model": "granite-3-8b-instruct",
    "deployment": "production",
    "org_id": "12345678",
    "system_id": "abc-def-123",
    "total_llm_tokens": 150,
    "request_id": "req_xyz789",
    "cla_version": "CLA/0.8.0rc1",
    "system_os": "RHEL",
    "system_version": "9.3",
    "system_arch": "x86_64",
    "tool_calls": [
        {"id": "mcp_1", "name": "search_portal", "args": {"query": "ssh", "server_label": "okp"}, "type": "mcp_call"}
    ],
    "tool_results": [
        {"id": "mcp_1", "status": "success", "content": "...", "type": "mcp_call", "round": 1}
    ]
}
```

### Field Descriptions

| Field | Description |
|-------|-------------|
| `question` | User's original question |
| `refined_questions` | Reserved for RAG (empty array) |
| `context` | CLA context: non-empty `stdin`, attachment contents, and terminal output, joined with blank lines |
| `response` | LLM-generated response text |
| `inference_time` | Time in seconds for LLM inference |
| `model` | Model identifier from configuration |
| `deployment` | Value of `deployment_environment` config |
| `org_id` | Organization ID from RH Identity, or `auth_disabled` |
| `system_id` | System CN from RH Identity, or `auth_disabled` |
| `total_llm_tokens` | Input plus output tokens used by the LLM call |
| `request_id` | Unique request identifier |
| `cla_version` | Client User-Agent header |
| `system_os` | Client operating system |
| `system_version` | Client OS version |
| `system_arch` | Client CPU architecture |
| `tool_calls` | Tool calls made by the LLM (for example OKP `mcp_call` items); empty on error and shield-blocked events |
| `tool_results` | Full tool results matching `tool_calls` by `id`; empty on error and shield-blocked events |

### Responses Event Payload

```json
{
    "input_text": "How do I configure SSH?",
    "response_text": "To configure SSH, edit /etc/ssh/sshd_config...",
    "conversation_id": "e6afd7aaa97b49ce8f4f96a801b07893d9cb784d72e53e3c",
    "inference_time": 2.34,
    "model": "provider/model",
    "deployment": "production",
    "org_id": "12345678",
    "system_id": "abc-def-123",
    "total_llm_tokens": 150,
    "user_agent": "goose/1.0.0",
    "tool_calls": [],
    "tool_results": []
}
```

`tool_calls` and `tool_results` use the same shape as the `/v1/infer` event and are only filled on `responses_completed` events. When `X-LCS-Merge-Server-Tools: true` is set, only server-side tool calls are included.

### Size and Privacy

- `question`, `input_text`, `context`, and tool results are sent unredacted, even when PII redaction is configured.
- Tool results are included in full and can make events large. An event rejected by the HEC endpoint (for example HTTP 413) is logged as a warning and dropped.

## Endpoints

Currently, Splunk telemetry is enabled for:

| Endpoint | Sourcetype (Success) | Sourcetype (Error) |
|----------|---------------------|-------------------|
| `/rlsapi/v1/infer` | `infer_with_llm` | `infer_error` |
| `/v1/responses` | `responses_completed` | `responses_error` |

## Graceful Degradation

The Splunk client is designed for resilience:

- **Disabled by default**: No impact when not configured
- **Non-blocking**: Events sent via FastAPI BackgroundTasks
- **Fail-safe**: HTTP errors logged as warnings, never raise exceptions
- **Missing config**: Silently skips when required fields are missing

## Troubleshooting

### Events Not Appearing in Splunk

1. Verify `splunk.enabled: true` in config
2. Check token file exists and is readable
3. Verify HEC endpoint URL is correct
4. Check service logs for warning messages:
   ```text
   Splunk HEC request failed with status 403: Invalid token
   ```

### Connection Timeouts

Increase the timeout value:

```yaml
splunk:
  timeout: 10
```

### SSL Certificate Errors

For development/testing with self-signed certs:

```yaml
splunk:
  verify_ssl: false
```

**Warning**: Do not disable SSL verification in production.

## Extending to Other Endpoints

See [src/observability/README.md](../../src/observability/README.md) for developer documentation on adding Splunk telemetry to additional endpoints.
