"""Isolated test setup: a throwaway SQLite file per test (in pytest's
``tmp_path``), wired into the app via the get_db dependency override."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# The app refuses to start with the dev-only JWT secret unless
# COPILOT_ENV=dev, so tests run with their own throwaway secret.
os.environ.setdefault("COPILOT_SECRET", "test-only-secret-not-for-production")
# The optional LLM step stays off unless a test opts in.
os.environ.pop("COPILOT_LLM_PROVIDER", None)

from app import ratelimit, security  # noqa: E402
from app.database import connect  # noqa: E402
from app.main import app, get_db  # noqa: E402

# Production work factor, read before any test lowers it.
PRODUCTION_PBKDF2_ITERATIONS = security.PBKDF2_ITERATIONS


@pytest.fixture(autouse=True)
def fast_password_hashing(monkeypatch):
    """Each PBKDF2 hash at the production work factor costs ~0.2 s and the
    suite hashes hundreds of passwords. Tests check behaviour, not the work
    factor (tests/test_auth_hardening.py pins that), so they use 1,000."""
    monkeypatch.setattr(security, "PBKDF2_ITERATIONS", 1_000)


@pytest.fixture()
def db_path(tmp_path) -> Path:
    """The SQLite file the app uses in this test: unique per test, so tests
    never share state and can run in parallel."""
    return tmp_path / "copilot.db"


@pytest.fixture()
def client(db_path):
    def _override_db():
        conn = connect(db_path)
        try:
            yield conn
        finally:
            conn.close()

    app.dependency_overrides[get_db] = _override_db
    ratelimit.reset_all()
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def register(client, tenant="Acme Support", username="alice", password="correct-horse"):
    resp = client.post(
        "/auth/register",
        json={"tenant_name": tenant, "username": username, "password": password},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def auth_headers(client, username="alice", password="correct-horse"):
    resp = client.post("/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


@pytest.fixture()
def alice(client):
    register(client)
    return auth_headers(client)


@pytest.fixture()
def bob(client):
    register(client, tenant="Beta Corp", username="bob")
    return auth_headers(client, username="bob")
