"""X-Request-ID, structured JSON logs and the /metrics endpoint."""

from __future__ import annotations

import io
import json
import logging
import re

import pytest

from app import llm, observability

DOC = {
    "title": "Returns Policy",
    "content": "You can return any item within 30 days of delivery for a full refund.",
}
QUESTION = {"question": "How can I return an item?"}
SECRET_QUESTION = "How can I return an item? my password is hunter2-SECRET"


@pytest.fixture(autouse=True)
def _fresh_metrics():
    observability.reset_metrics()
    yield
    observability.reset_metrics()
    llm.set_provider(None)


@pytest.fixture()
def json_logs():
    """Capture copilot.* records through the real JSON formatter."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(observability.JsonFormatter())
    logger = logging.getLogger("copilot")
    old_level = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)

    def lines():
        handler.flush()
        return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]

    yield lines
    logger.removeHandler(handler)
    logger.setLevel(old_level)


def _metric(text: str, name: str, **labels: str) -> float:
    want = ",".join(f'{k}="{v}"' for k, v in labels.items())
    pattern = re.escape(name) + (r"\{" + re.escape(want) + r"\}" if labels else "") + r" (\S+)"
    match = re.search(r"^" + pattern + r"$", text, re.MULTILINE)
    return float(match.group(1)) if match else 0.0


# --- request id ------------------------------------------------------------


def test_every_response_gets_a_request_id(client):
    first = client.get("/health").headers["x-request-id"]
    second = client.get("/health").headers["x-request-id"]
    assert re.fullmatch(r"[0-9a-f]{32}", first) and first != second
    # Errors carry one too.
    assert client.get("/documents").headers["x-request-id"]


def test_caller_request_id_is_kept_when_safe(client):
    resp = client.get("/health", headers={"X-Request-ID": "edge-proxy.abc-123"})
    assert resp.headers["x-request-id"] == "edge-proxy.abc-123"


@pytest.mark.parametrize("bad", ["x" * 65, "has space", 'inj"ect', "a/b<script>", ""])
def test_unsafe_caller_request_id_is_replaced(client, bad):
    resp = client.get("/health", headers={"X-Request-ID": bad})
    assert re.fullmatch(r"[0-9a-f]{32}", resp.headers["x-request-id"])


# --- structured logs ---------------------------------------------------------


def test_access_log_is_json_with_request_id_and_timing(client, json_logs):
    resp = client.get("/health", headers={"X-Request-ID": "req-42"})
    entries = [e for e in json_logs() if e["event"] == "http_request"]
    assert entries, "no access log line"
    entry = entries[-1]
    assert entry["request_id"] == "req-42" == resp.headers["x-request-id"]
    assert entry["method"] == "GET" and entry["route"] == "/health"
    assert entry["status"] == 200 and entry["level"] == "info"
    assert isinstance(entry["duration_ms"], (int, float)) and entry["duration_ms"] >= 0


def test_logs_use_route_templates_not_raw_paths(client, alice, json_logs):
    client.get("/documents/987654", headers=alice)
    client.get("/no/such/path?token=abc")
    routes = [e["route"] for e in json_logs() if e["event"] == "http_request"]
    assert "/documents/{doc_id}" in routes and "unmatched" in routes
    assert not any("987654" in r or "token" in r for r in routes)


def test_secrets_and_bodies_never_reach_the_logs(client, alice, json_logs):
    client.post("/documents", headers=alice, json=DOC)
    key = client.post("/widget-key", headers=alice, json={}).json()["key"]
    widget_reply = client.post(
        "/chat", headers={"X-Widget-Key": key}, json={"question": SECRET_QUESTION}
    ).json()
    client.post("/chat", headers=alice, json={"question": SECRET_QUESTION})
    client.post("/auth/login", json={"username": "alice", "password": "wrong-password-XYZ"})
    raw = json.dumps(json_logs())
    bearer = alice["Authorization"].split()[1]
    for secret in (
        bearer,
        key,
        widget_reply["visitor_token"],
        "hunter2-SECRET",
        "wrong-password-XYZ",
        "correct-horse",
        "within 30 days",  # answer / document text
    ):
        assert secret not in raw, secret


def test_chat_answered_event_carries_mode_and_request_id(client, alice, json_logs):
    client.post("/documents", headers=alice, json=DOC)
    resp = client.post("/chat", headers=alice, json=QUESTION)
    events = [e for e in json_logs() if e["event"] == "chat_answered"]
    assert events[-1]["answer_mode"] == "extractive"
    assert events[-1]["channel"] == "app" and events[-1]["hits"] >= 1
    assert events[-1]["request_id"] == resp.headers["x-request-id"]


def test_formatter_drops_fields_outside_the_allowlist():
    record = logging.LogRecord("copilot.test", logging.INFO, __file__, 1, "evt", None, None)
    record.fields = {"route": "/x", "question": "secret question", "authorization": "Bearer t"}
    entry = json.loads(observability.JsonFormatter().format(record))
    assert entry["route"] == "/x" and entry["event"] == "evt"
    assert "question" not in entry and "authorization" not in entry


def test_llm_failure_logs_exception_type_only(client, alice, json_logs):
    class Boom:
        def complete(self, system, user):
            raise RuntimeError("upstream said: sk-live-LEAKED-KEY")

    client.post("/documents", headers=alice, json=DOC)
    llm.set_provider(Boom())
    client.post("/chat", headers=alice, json=QUESTION)
    events = [e for e in json_logs() if e["event"] == "llm_failed"]
    assert events and events[-1]["error_type"] == "RuntimeError"
    assert "LEAKED" not in json.dumps(json_logs())


# --- metrics -----------------------------------------------------------------


def test_metrics_prometheus_format_and_request_counts(client):
    client.get("/health")
    client.get("/health")
    resp = client.get("/metrics")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain")
    text = resp.text
    assert "# TYPE copilot_http_requests_total counter" in text
    assert "# TYPE copilot_http_request_duration_seconds histogram" in text
    assert (
        _metric(text, "copilot_http_requests_total", method="GET", route="/health", status="2xx")
        == 2
    )
    assert (
        _metric(
            text, "copilot_http_request_duration_seconds_count", method="GET", route="/health"
        )
        == 2
    )
    inf = _metric(
        text,
        "copilot_http_request_duration_seconds_bucket",
        method="GET",
        route="/health",
        le="+Inf",
    )
    assert inf == 2


def test_histogram_buckets_are_cumulative():
    h = observability.Histogram("t_seconds", "test", ("route",), buckets=(0.1, 1.0))
    for v in (0.05, 0.5, 5.0):
        h.observe(v, "/x")
    text = "\n".join(h.render())
    assert 't_seconds_bucket{route="/x",le="0.1"} 1' in text
    assert 't_seconds_bucket{route="/x",le="1"} 2' in text
    assert 't_seconds_bucket{route="/x",le="+Inf"} 3' in text
    assert 't_seconds_count{route="/x"} 3' in text
    assert 't_seconds_sum{route="/x"} 5.55' in text


def test_answer_mode_counters(client, alice):
    client.post("/documents", headers=alice, json=DOC)
    client.post("/chat", headers=alice, json=QUESTION)  # extractive
    client.post("/chat", headers=alice, json={"question": "What is the weather in Paris?"})

    class Good:
        def complete(self, system, user):
            return "You can return items within 30 days [1]."

    llm.set_provider(Good())
    client.post("/chat", headers=alice, json=QUESTION)  # llm
    key = client.post("/widget-key", headers=alice, json={}).json()["key"]
    client.post("/chat", headers={"X-Widget-Key": key}, json=QUESTION)  # llm via widget
    text = client.get("/metrics").text
    assert _metric(text, "copilot_chat_answers_total", answer_mode="extractive", channel="app") == 1
    assert _metric(text, "copilot_chat_answers_total", answer_mode="handoff", channel="app") == 1
    assert _metric(text, "copilot_chat_answers_total", answer_mode="llm", channel="app") == 1
    assert _metric(text, "copilot_chat_answers_total", answer_mode="llm", channel="widget") == 1
    assert _metric(text, "copilot_llm_requests_total", outcome="accepted") == 2
    assert _metric(text, "copilot_llm_request_duration_seconds_count") == 2


def test_llm_rejected_and_error_outcomes_counted(client, alice):
    client.post("/documents", headers=alice, json=DOC)

    class Uncited:
        def complete(self, system, user):
            return "No citation here."

    class Broken:
        def complete(self, system, user):
            raise TimeoutError

    llm.set_provider(Uncited())
    client.post("/chat", headers=alice, json=QUESTION)
    llm.set_provider(Broken())
    client.post("/chat", headers=alice, json=QUESTION)
    text = client.get("/metrics").text
    assert _metric(text, "copilot_llm_requests_total", outcome="rejected") == 1
    assert _metric(text, "copilot_llm_requests_total", outcome="error") == 1
    assert _metric(text, "copilot_chat_answers_total", answer_mode="extractive", channel="app") == 2


def test_metric_labels_are_bounded(client, alice):
    for n in range(5):
        client.get(f"/documents/{987650 + n}", headers=alice)
        client.get(f"/random-{n}")
    text = client.get("/metrics").text
    routes = set(re.findall(r'route="([^"]*)"', text))
    assert {"/documents/{doc_id}", "unmatched"} <= routes
    assert routes <= {"/documents/{doc_id}", "unmatched", "/auth/register", "/auth/login"}
    # No tenant, user or request data in any series.
    assert "tenant" not in text and "request_id" not in text


def test_metrics_token_when_configured(client, monkeypatch):
    monkeypatch.setenv("COPILOT_METRICS_TOKEN", "scrape-token-123")
    assert client.get("/metrics").status_code == 401
    bad = {"Authorization": "Bearer nope"}
    assert client.get("/metrics", headers=bad).status_code == 401
    good = {"Authorization": "Bearer scrape-token-123"}
    assert client.get("/metrics", headers=good).status_code == 200
