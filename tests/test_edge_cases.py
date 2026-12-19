"""Branches the rest of the suite did not reach (found with pytest-cov):
proxy-aware client IPs, token edge cases, user-management conflicts and
conversation titles. Each test checks behaviour, not line numbers."""

from __future__ import annotations

import base64
import json

import pytest
from conftest import auth_headers

from app import main, security

BAD_LOGIN = {"username": "alice", "password": "wrong-password"}


def _add_user(client, headers, username, role="agent"):
    return client.post(
        "/users",
        headers=headers,
        json={"username": username, "password": "agent-password", "role": role},
    )


@pytest.mark.parametrize(
    ("trust_proxy", "second_ip_limited"),
    [
        # Behind a trusted proxy each X-Forwarded-For client has its own budget.
        ("1", False),
        # Without it the header is ignored: every request is the same client.
        ("", True),
    ],
)
def test_login_limits_follow_x_forwarded_for_only_when_trusted(
    client, alice, monkeypatch, trust_proxy, second_ip_limited
):
    monkeypatch.setenv("COPILOT_TRUST_PROXY", trust_proxy)
    monkeypatch.setenv("COPILOT_LOGIN_RATE", "2/300")
    first = {"X-Forwarded-For": "203.0.113.7, 10.0.0.1"}
    for _ in range(2):
        assert client.post("/auth/login", json=BAD_LOGIN, headers=first).status_code == 401
    assert client.post("/auth/login", json=BAD_LOGIN, headers=first).status_code == 429
    second = {"X-Forwarded-For": "198.51.100.9"}
    status = client.post("/auth/login", json=BAD_LOGIN, headers=second).status_code
    assert (status == 429) is second_ip_limited


def _token_with_payload(payload: object) -> str:
    """A correctly signed token whose payload is ``payload``."""

    def b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    import hashlib
    import hmac

    header = b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    body = b64(json.dumps(payload).encode())
    sig = b64(
        hmac.new(
            security.secret_key().encode(), f"{header}.{body}".encode(), hashlib.sha256
        ).digest()
    )
    return f"{header}.{body}.{sig}"


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (["not", "an", "object"], "malformed token"),
        ({"sub": 1, "tenant_id": 1, "exp": 1}, "expired token"),
    ],
)
def test_signed_but_invalid_tokens_are_rejected(client, alice, payload, message):
    token = _token_with_payload(payload)
    with pytest.raises(security.AuthError, match=message):
        security.decode_token(token)
    resp = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401
    assert resp.json()["detail"] == message


def test_adding_an_existing_username_is_a_conflict(client, alice):
    assert _add_user(client, alice, "carol").status_code == 201
    resp = _add_user(client, alice, "carol")
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "conflict"


def test_deleting_an_unknown_user_is_404(client, alice):
    resp = client.delete("/users/999", headers=alice)
    assert resp.status_code == 404
    assert resp.json()["detail"] == "user not found"


def test_admin_cannot_remove_another_admin(client, alice):
    _add_user(client, alice, "dave", "admin")
    other = _add_user(client, alice, "erin", "admin").json()
    dave = auth_headers(client, username="dave", password="agent-password")
    resp = client.delete(f"/users/{other['id']}", headers=dave)
    assert resp.status_code == 403
    assert resp.json()["detail"] == "only the owner can remove admins"
    assert client.delete(f"/users/{other['id']}", headers=alice).status_code == 204


@pytest.mark.parametrize(
    ("question", "title"),
    [
        ("  How   do I return\nan item?  ", "How do I return an item?"),
        ("x" * 80, "x" * 60 + "…"),
        ("word " * 20, ("word " * 12).strip() + "…"),
    ],
)
def test_conversation_title(question, title):
    assert main._conversation_title(question) == title
