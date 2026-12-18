"""Request IDs, structured JSON logs and a stdlib Prometheus ``/metrics``.

Questions on-call should be able to answer from this telemetry alone:

1. Is ``/chat`` slow or failing, and for which route? (request count by
   route + status class, latency histogram)
2. How are questions being answered? (``answer_mode`` counter: ``llm``,
   ``extractive`` or ``handoff``, per channel)
3. Is the optional LLM provider failing or being rejected by the citation
   checks, and how slow is it? (LLM outcome counter + latency histogram)
4. What happened to one specific request? (every log line carries the
   ``request_id`` that is also returned in the ``X-Request-ID`` header)

What is never logged or used as a label: request or response bodies
(questions, answers, document text), headers (``Authorization``,
``X-Widget-Key``), tokens, passwords, visitor tokens, client IPs, query
strings. Log lines are built from an allowlist of fields; metric labels come
from small fixed sets (route *templates*, never raw paths), so their
cardinality stays bounded.

No dependencies: the Prometheus text exposition format is rendered here.
"""

from __future__ import annotations

import contextvars
import json
import logging
import math
import os
import re
import sys
import threading
import time
import uuid
from collections.abc import Iterable

REQUEST_ID_HEADER = "x-request-id"
_VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")

_request_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "copilot_request_id", default=None
)

log = logging.getLogger("copilot.http")


def current_request_id() -> str | None:
    return _request_id.get()


def _request_id_from(headers: Iterable[tuple[bytes, bytes]]) -> str:
    """Accept a caller's ``X-Request-ID`` (so a proxy's id is kept) only if
    it is short and plain; otherwise mint one. A raw header is never echoed
    into logs or responses unchecked."""
    for name, value in headers:
        if name.lower() == REQUEST_ID_HEADER.encode():
            candidate = value.decode("latin-1").strip()
            if _VALID_REQUEST_ID.match(candidate):
                return candidate
            break
    return uuid.uuid4().hex


# ---------------------------------------------------------------------------
# Structured logging
# ---------------------------------------------------------------------------

# The only keys a log line may carry besides the fixed ones. Anything else
# passed in ``extra={"fields": ...}`` is dropped, so a careless call site
# cannot leak a body, header or token into the logs.
LOG_FIELDS = frozenset(
    {
        "method",
        "route",
        "status",
        "duration_ms",
        "tenant_id",
        "channel",
        "answer_mode",
        "hits",
        "top_score",
        "needs_human",
        "outcome",
        "error_type",
        "provider",
    }
)


class JsonFormatter(logging.Formatter):
    """One JSON object per line: ``ts``, ``level``, ``logger``, ``event``,
    ``request_id`` and allowlisted fields."""

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, object] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created))
            + f".{int(record.msecs):03d}Z",
            "level": record.levelname.lower(),
            "logger": record.name,
            "event": record.getMessage(),
        }
        request_id = getattr(record, "request_id", None) or current_request_id()
        if request_id:
            entry["request_id"] = request_id
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            for key, value in fields.items():
                if key in LOG_FIELDS:
                    entry[key] = value
        if record.exc_info and record.exc_info[0] is not None:
            # The exception type only: messages can carry request data.
            entry["error_type"] = record.exc_info[0].__name__
        return json.dumps(entry, separators=(",", ":"), default=str)


_configured = False


def configure_logging() -> None:
    """Send ``copilot.*`` logs to stderr as JSON lines (idempotent).

    ``COPILOT_LOG_LEVEL`` (default ``INFO``) sets the level;
    ``COPILOT_LOG_FORMAT=text`` keeps plain text for local reading.
    """
    global _configured
    if _configured:
        return
    _configured = True
    logger = logging.getLogger("copilot")
    logger.setLevel(os.environ.get("COPILOT_LOG_LEVEL", "INFO").upper())
    handler = logging.StreamHandler(sys.stderr)
    if os.environ.get("COPILOT_LOG_FORMAT", "json").strip().lower() == "text":
        handler.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))
    else:
        handler.setFormatter(JsonFormatter())
    logger.addHandler(handler)


def log_event(logger: logging.Logger, level: int, event: str, **fields: object) -> None:
    logger.log(level, event, extra={"fields": fields})


# ---------------------------------------------------------------------------
# Metrics (Prometheus text format, stdlib only)
# ---------------------------------------------------------------------------

LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
ANSWER_MODES = ("llm", "extractive", "handoff")
LLM_OUTCOMES = ("accepted", "rejected", "error")


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _labels(pairs: tuple[tuple[str, str], ...]) -> str:
    if not pairs:
        return ""
    return "{" + ",".join(f'{k}="{_escape(v)}"' for k, v in pairs) + "}"


def _num(value: float) -> str:
    if math.isinf(value):
        return "+Inf"
    if float(value).is_integer():
        return str(int(value))
    return repr(float(value))


class Counter:
    def __init__(self, name: str, help_text: str, label_names: tuple[str, ...]):
        self.name, self.help, self.label_names = name, help_text, label_names
        self._values: dict[tuple[str, ...], float] = {}
        self._lock = threading.Lock()

    def inc(self, *labels: str, amount: float = 1.0) -> None:
        with self._lock:
            self._values[labels] = self._values.get(labels, 0.0) + amount

    def value(self, *labels: str) -> float:
        with self._lock:
            return self._values.get(labels, 0.0)

    def render(self) -> list[str]:
        lines = [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} counter"]
        with self._lock:
            items = sorted(self._values.items())
        for labels, value in items:
            pairs = tuple(zip(self.label_names, labels, strict=True))
            lines.append(f"{self.name}{_labels(pairs)} {_num(value)}")
        return lines

    def reset(self) -> None:
        with self._lock:
            self._values.clear()


class Histogram:
    def __init__(
        self,
        name: str,
        help_text: str,
        label_names: tuple[str, ...],
        buckets: tuple[float, ...] = LATENCY_BUCKETS,
    ):
        self.name, self.help, self.label_names = name, help_text, label_names
        self.buckets = tuple(sorted(buckets))
        self._series: dict[tuple[str, ...], list[float]] = {}
        self._lock = threading.Lock()

    def observe(self, value: float, *labels: str) -> None:
        with self._lock:
            # [bucket counts..., +Inf count, sum]
            series = self._series.setdefault(labels, [0.0] * (len(self.buckets) + 2))
            for i, bound in enumerate(self.buckets):
                if value <= bound:
                    series[i] += 1
            series[len(self.buckets)] += 1
            series[-1] += value

    def count(self, *labels: str) -> int:
        with self._lock:
            series = self._series.get(labels)
            return int(series[len(self.buckets)]) if series else 0

    def render(self) -> list[str]:
        lines = [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} histogram"]
        with self._lock:
            items = sorted((k, list(v)) for k, v in self._series.items())
        for labels, series in items:
            base = tuple(zip(self.label_names, labels, strict=True))
            for i, bound in enumerate(self.buckets):
                lines.append(
                    f"{self.name}_bucket{_labels(base + (('le', _num(bound)),))} {_num(series[i])}"
                )
            total = series[len(self.buckets)]
            lines.append(f"{self.name}_bucket{_labels(base + (('le', '+Inf'),))} {_num(total)}")
            lines.append(f"{self.name}_sum{_labels(base)} {repr(float(series[-1]))}")
            lines.append(f"{self.name}_count{_labels(base)} {_num(total)}")
        return lines

    def reset(self) -> None:
        with self._lock:
            self._series.clear()


http_requests = Counter(
    "copilot_http_requests_total",
    "HTTP requests by method, route template and status class.",
    ("method", "route", "status"),
)
http_duration = Histogram(
    "copilot_http_request_duration_seconds",
    "HTTP request latency in seconds by method and route template.",
    ("method", "route"),
)
chat_answers = Counter(
    "copilot_chat_answers_total",
    "Chat answers by answer_mode (llm, extractive, handoff) and channel (app, widget).",
    ("answer_mode", "channel"),
)
llm_requests = Counter(
    "copilot_llm_requests_total",
    "Optional LLM step calls by outcome (accepted, rejected, error).",
    ("outcome",),
)
llm_duration = Histogram(
    "copilot_llm_request_duration_seconds",
    "Latency of the optional LLM provider call in seconds.",
    (),
)

REGISTRY = (http_requests, http_duration, chat_answers, llm_requests, llm_duration)


def render_metrics() -> str:
    lines: list[str] = []
    for metric in REGISTRY:
        lines.extend(metric.render())
    return "\n".join(lines) + "\n"


def reset_metrics() -> None:
    for metric in REGISTRY:
        metric.reset()


def record_answer(answer_mode: str, channel: str) -> None:
    chat_answers.inc(answer_mode, channel)


def record_llm(outcome: str, seconds: float) -> None:
    llm_requests.inc(outcome)
    llm_duration.observe(seconds)


# ---------------------------------------------------------------------------
# ASGI middleware: request id + access log + RED metrics
# ---------------------------------------------------------------------------


def _route_label(scope: dict) -> str:
    """The matched route *template* (``/documents/{doc_id}``), the mount
    path for static files, or ``unmatched``: never the raw path."""
    route = scope.get("route")
    path = getattr(route, "path", None)
    if isinstance(path, str) and path:
        return path
    return "unmatched"


def _status_class(status: int) -> str:
    return f"{status // 100}xx"


class ObservabilityMiddleware:
    """Pure ASGI middleware (no body buffering, streaming-safe)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = _request_id_from(scope.get("headers") or [])
        token = _request_id.set(request_id)
        start = time.perf_counter()
        status_holder = {"status": 500}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                status_holder["status"] = message["status"]
                headers = [
                    (k, v)
                    for k, v in message.get("headers", [])
                    if k.lower() != REQUEST_ID_HEADER.encode()
                ]
                headers.append((REQUEST_ID_HEADER.encode(), request_id.encode()))
                message = {**message, "headers": headers}
            await send(message)

        error: BaseException | None = None
        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as exc:
            error = exc
            status_holder["status"] = 500
            raise
        finally:
            elapsed = time.perf_counter() - start
            method = scope.get("method", "GET")
            route = _route_label(scope)
            status = status_holder["status"]
            http_requests.inc(method, route, _status_class(status))
            http_duration.observe(elapsed, method, route)
            level = logging.ERROR if error is not None or status >= 500 else logging.INFO
            log.log(
                level,
                "http_request",
                exc_info=(type(error), error, error.__traceback__) if error else None,
                extra={
                    "request_id": request_id,
                    "fields": {
                        "method": method,
                        "route": route,
                        "status": status,
                        "duration_ms": round(elapsed * 1000, 2),
                    },
                },
            )
            _request_id.reset(token)
