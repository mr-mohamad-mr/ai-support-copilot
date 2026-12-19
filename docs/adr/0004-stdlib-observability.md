# ADR 0004: Request IDs, allowlisted JSON logs and a stdlib Prometheus `/metrics`

## Status
Accepted (added after 1.0.0).

## Date
2026-12-19 (recorded)

## Context
On-call needs to answer, from telemetry alone: is `/chat` slow or failing
and on which route; how questions are being answered (LLM, extractive or
handoff); whether the LLM provider is failing or being rejected by the
citation checks; and what happened to one request. The data is sensitive:
questions, answers and documents are customer content, and requests carry
JWTs, widget keys and visitor tokens. The image should stay small and the
app dependency-light.

## Decision
- An ASGI middleware gives every request an id (a caller's
  `X-Request-ID` is kept only if it matches `^[A-Za-z0-9._:-]{1,64}$`) and
  returns it in `X-Request-ID`; error envelopes carry it too.
- One **JSON access-log line** per request (method, route template, status,
  `duration_ms`, request id) and JSON events for chat and the LLM step,
  built from an **allowlist of fields**. Never logged: bodies, headers,
  tokens, keys, passwords, client IPs, query strings.
  `COPILOT_LOG_FORMAT=text` is available for local reading.
- **`GET /metrics`** in the Prometheus text format, rendered by the app
  itself: request count and latency histogram per route *template* and
  status class, `copilot_chat_answers_total{answer_mode, channel}`, and
  LLM-step outcomes and latency. Labels come from small fixed sets.
  Optional bearer protection with `COPILOT_METRICS_TOKEN`.

## Alternatives considered
- **`prometheus_client` / OpenTelemetry SDK**: standard and richer, but
  more dependencies for a handful of counters and histograms; the
  exposition format is simple to render and is tested.
- **Logging requests as-is (framework defaults)**: raw paths and query
  strings can carry ids and tokens; an allowlist makes leaks a code change
  that review sees, not a default.
- **Raw paths as metric labels**: unbounded cardinality (`/documents/123`).

## Consequences
- The three questions above are answerable from `/metrics` and the logs,
  and one request can be followed by its id across log lines.
- Metrics live in process memory: they reset on restart and are per
  worker, so a multi-worker deployment needs each worker scraped or a
  shared registry.
- No distributed tracing; the request id is the correlation mechanism.
- Adding a log field means adding it to the allowlist, deliberately.
