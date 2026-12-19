"""The shared error envelope (app/errors.py) and the API-design details
that came with it: Location on create, page counts, documented errors."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import main
from app.errors import ERROR_CODES, error_code

DOC = {"title": "Returns", "content": "You can return any item within 30 days."}


def _assert_envelope(resp, status_code: int, code: str) -> dict:
    assert resp.status_code == status_code
    body = resp.json()
    assert body["error"]["code"] == code
    assert body["error"]["request_id"] == resp.headers["x-request-id"]
    return body


def test_not_found_has_code_message_and_request_id(client, alice):
    resp = client.get("/documents/999", headers=alice)
    body = _assert_envelope(resp, 404, "not_found")
    # ``detail`` is unchanged for existing clients (api.js, widget.js).
    assert body["detail"] == "document not found"
    assert body["error"]["message"] == "document not found"


def test_unknown_route_uses_the_envelope(client):
    _assert_envelope(client.get("/no-such-route"), 404, "not_found")


@pytest.mark.parametrize(
    ("method", "path", "status_code", "code"),
    [
        ("get", "/documents", 401, "unauthorized"),
        ("get", "/auth/me", 401, "unauthorized"),
        ("post", "/chat", 401, "unauthorized"),
        ("delete", "/health", 405, "method_not_allowed"),
    ],
)
def test_status_codes_map_to_stable_codes(client, method, path, status_code, code):
    kwargs = {"json": {"question": "hi"}} if method == "post" else {}
    resp = getattr(client, method)(path, **kwargs)
    _assert_envelope(resp, status_code, code)


def test_conflict(client, alice):
    resp = client.post(
        "/auth/register",
        json={"tenant_name": "Other", "username": "alice", "password": "correct-horse"},
    )
    _assert_envelope(resp, 409, "conflict")


def test_validation_error_lists_fields(client, alice):
    resp = client.post("/documents", headers=alice, json={"title": "", "source": "x"})
    body = _assert_envelope(resp, 422, "validation_error")
    fields = {f["field"] for f in body["error"]["fields"]}
    assert {"body.title", "body.content"} <= fields
    assert isinstance(body["detail"], list)


def test_validation_error_never_echoes_the_rejected_input(client):
    secret = "short"  # too short for a password, so it is rejected
    resp = client.post(
        "/auth/register",
        json={"tenant_name": "Acme", "username": "carol", "password": secret},
    )
    assert resp.status_code == 422
    assert "input" not in resp.text
    assert f'"{secret}"' not in resp.text


def test_rate_limit_keeps_retry_after(client):
    bad = {"username": "nobody", "password": "wrong-password"}
    for _ in range(20):
        resp = client.post("/auth/login", json=bad)
        if resp.status_code == 429:
            break
    body = _assert_envelope(resp, 429, "rate_limited")
    assert int(resp.headers["retry-after"]) > 0
    assert body["detail"] == "too many requests, try again later"


def test_unhandled_exception_is_a_generic_500(client, alice, monkeypatch):
    def boom(*_args, **_kwargs):
        raise RuntimeError("database path /secret/location leaked")

    monkeypatch.setattr(main, "search_chunks", boom)
    with TestClient(main.app, raise_server_exceptions=False) as c:
        resp = c.post("/chat", headers=alice, json={"question": "How do I return an item?"})
    assert resp.status_code == 500
    body = resp.json()
    assert body["error"]["code"] == "internal_error"
    assert body["detail"] == "internal server error"
    assert "secret" not in resp.text


@pytest.mark.parametrize(("status_code", "code"), [*ERROR_CODES.items(), (418, "client_error")])
def test_error_code_table(status_code, code):
    assert error_code(status_code) == code


def test_error_code_unknown_server_status():
    assert error_code(599) == "server_error"


def test_create_document_returns_location(client, alice):
    resp = client.post("/documents", headers=alice, json=DOC)
    assert resp.status_code == 201
    assert resp.headers["location"] == f"/documents/{resp.json()['id']}"
    assert client.get(resp.headers["location"], headers=alice).status_code == 200


@pytest.mark.parametrize(("count", "page_size", "pages"), [(0, 2, 0), (1, 2, 1), (3, 2, 2)])
def test_paged_lists_report_pages(client, alice, count, page_size, pages):
    for i in range(count):
        client.post("/documents", headers=alice, json={**DOC, "title": f"Doc {i}"})
        client.post("/chat", headers=alice, json={"question": f"return item {i}"})
    for path in ("/documents", "/conversations"):
        body = client.get(f"{path}?page_size={page_size}", headers=alice).json()
        assert body["total"] == count
        assert body["pages"] == pages


def test_openapi_documents_errors_and_both_auth_schemes(client):
    spec = client.get("/openapi.json").json()
    schemes = spec["components"]["securitySchemes"]
    assert schemes["HTTPBearer"]["scheme"] == "bearer"
    assert schemes["APIKeyHeader"] == {
        "type": "apiKey",
        "in": "header",
        "name": "X-Widget-Key",
        "description": "The tenant's public widget key; only accepted by POST /chat",
    }
    chat = spec["paths"]["/chat"]["post"]
    assert chat["tags"] == ["chat"]
    for code in ("401", "403", "404", "422", "429"):
        ref = chat["responses"][code]["content"]["application/json"]["schema"]["$ref"]
        assert ref.endswith("/ErrorOut")
    # Every operation is tagged and summarised.
    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            assert op.get("tags"), f"{method} {path} has no tag"
            assert op.get("summary"), f"{method} {path} has no summary"
