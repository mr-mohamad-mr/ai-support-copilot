"""Corrupted stored data must degrade gracefully, not raise.

Covers a malformed stored password hash and malformed citation rows when
computing the analytics summary.
"""

from __future__ import annotations

import json

import pytest

from app.analytics import compute_summary
from app.database import connect
from app.security import hash_password, verify_password


@pytest.mark.parametrize("stored", ["zz$abcd", "not-hex$00", "nodollar", ""])
def test_verify_password_rejects_corrupt_hash(stored):
    assert verify_password("secret", stored) is False


def test_verify_password_roundtrip():
    assert verify_password("secret", hash_password("secret")) is True
    assert verify_password("other", hash_password("secret")) is False


def test_summary_survives_malformed_citations(tmp_path):
    db = connect(tmp_path / "t.db")
    db.execute("INSERT INTO tenants (name, slug) VALUES ('T', 't')")
    db.execute("INSERT INTO conversations (tenant_id, title) VALUES (1, 'c')")
    rows = [
        json.dumps([{"document_id": 1, "document_title": "A", "score": None}]),
        json.dumps(["oops", {"document_id": 1, "document_title": "A", "score": 0.5}]),
        json.dumps({"not": "a list"}),
        json.dumps([{"document_id": 2, "document_title": "B", "score": "bad"}]),
        "{broken json",
    ]
    for cit in rows:
        db.execute(
            "INSERT INTO messages (conversation_id, tenant_id, role, content,"
            " needs_human, citations) VALUES (1, 1, 'assistant', 'x', 0, ?)",
            (cit,),
        )
    db.commit()
    summary = compute_summary(db, 1, 7)
    docs = {d["document_id"]: d["citations"] for d in summary["top_documents"]}
    assert docs == {1: 2, 2: 1}
    assert summary["avg_citation_score"] is not None


@pytest.mark.parametrize("token", ["a.b.é", "e30.e30.sig\u00ff"])
def test_non_ascii_signature_is_auth_error(token):
    from app import security

    with pytest.raises(security.AuthError):
        security.decode_token(token)


def test_verify_password_non_ascii_digest():
    assert verify_password("x", "aa$é") is False
