# List of source files stored in `src/observability` directory

## [__init__.py](__init__.py)

Observability module for telemetry and event collection.

## [profiling.py](profiling.py)

Pyroscope CPU profiling initialization for Lightspeed Core Stack.

## [redacting_span_exporter.py](redacting_span_exporter.py)

Span exporter that redacts PII from span content before delegating to OTLP.

## [request_telemetry.py](request_telemetry.py)

Per-request telemetry records stored in the service database.

## [responses_telemetry.py](responses_telemetry.py)

Splunk telemetry helpers for the Responses API endpoint.

## [sentry.py](sentry.py)

Sentry error tracking initialization and configuration.

## [splunk.py](splunk.py)

Async Splunk HEC client for sending telemetry events.

