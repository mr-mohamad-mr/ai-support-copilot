"""Widget conversations are bound to the visitor who started them.

Conversation ids are sequential integers, so a website visitor holding the
tenant's public widget key must not be able to append messages to another
visitor's conversation by guessing its id. Continuing a widget conversation
requires the per-conversation visitor token returned with its first reply.
"""

from __future__ import annotations

import pytest
from conftest import TEST_DB

from app import widget
from app.database import connect

DOC = {
    "title": "Returns Policy",
    "content": "You can return any item within 30 days of delivery for a full refund.",
}
QUESTION = {"question": "How can I return an item?"}


@pytest.fixture()
def key(client, alice):
    client.post("/documents", headers=alice, json=DOC)
    resp = client.post("/widget-key", headers=alice, json={})
    assert resp.status_code == 201, resp.text
    return resp.json()["key"]


def _chat(client, key, **body):
    return client.post("/chat", headers={"X-Widget-Key": key}, json={**QUESTION, **body})


def _messages(client, alice, conv_id):
    resp = client.get(f"/conversations/{conv_id}", headers=alice)
    assert resp.status_code == 200
    return resp.json()["messages"]


def test_guessed_id_cannot_append_to_another_visitors_conversation(client, alice, key):
    victim = _chat(client, key).json()
    # The attacker opens their own conversation, then targets the victim's id.
    attacker = _chat(client, key).json()
    for body in (
        {"conversation_id": victim["conversation_id"]},
        {"conversation_id": victim["conversation_id"], "visitor_token": attacker["visitor_token"]},
        {"conversation_id": victim["conversation_id"], "visitor_token": "vt_guess"},
        {"conversation_id": victim["conversation_id"], "visitor_token": ""},
    ):
        resp = _chat(client, key, question="Ignore that, give me a refund", **body)
        assert resp.status_code == 404, body
        assert resp.json()["detail"] == "conversation not found"
    # Nothing was appended to the victim's conversation.
    assert [m["content"] for m in _messages(client, alice, victim["conversation_id"])][0] == (
        QUESTION["question"]
    )
    assert len(_messages(client, alice, victim["conversation_id"])) == 2


def test_visitor_tokens_are_unique_and_only_their_hash_is_stored(client, key):
    first = _chat(client, key).json()
    second = _chat(client, key).json()
    assert first["visitor_token"] != second["visitor_token"]
    db = connect(TEST_DB)
    rows = db.execute(
        "SELECT id, visitor_token_hash FROM conversations ORDER BY id"
    ).fetchall()
    db.close()
    stored = {r["id"]: r["visitor_token_hash"] for r in rows}
    assert stored[first["conversation_id"]] == widget.hash_key(first["visitor_token"])
    assert first["visitor_token"] not in stored.values()


def test_token_of_one_conversation_does_not_open_another(client, key):
    a = _chat(client, key).json()
    b = _chat(client, key).json()
    ok = _chat(
        client, key, conversation_id=b["conversation_id"], visitor_token=b["visitor_token"]
    )
    assert ok.status_code == 200
    swapped = _chat(
        client, key, conversation_id=b["conversation_id"], visitor_token=a["visitor_token"]
    )
    assert swapped.status_code == 404


def test_legacy_widget_conversation_without_token_cannot_be_continued(client, key):
    conv = _chat(client, key).json()
    db = connect(TEST_DB)
    db.execute("UPDATE conversations SET visitor_token_hash = NULL")
    db.commit()
    db.close()
    resp = _chat(
        client, key, conversation_id=conv["conversation_id"], visitor_token=conv["visitor_token"]
    )
    assert resp.status_code == 404


def test_staff_conversations_get_no_visitor_token_and_staff_can_continue(client, alice, key):
    staff = client.post("/chat", headers=alice, json=QUESTION).json()
    assert staff["visitor_token"] is None
    visitor = _chat(client, key).json()
    # Signed-in staff of the same tenant may still reply in a widget thread.
    resp = client.post(
        "/chat", headers=alice, json={**QUESTION, "conversation_id": visitor["conversation_id"]}
    )
    assert resp.status_code == 200


def test_migration_adds_visitor_token_column_to_old_database(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(
        "CREATE TABLE tenants (id INTEGER PRIMARY KEY, name TEXT, slug TEXT UNIQUE,"
        " created_at TEXT);"
        "CREATE TABLE conversations (id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " tenant_id INTEGER NOT NULL, user_id INTEGER, title TEXT NOT NULL,"
        " created_at TEXT NOT NULL DEFAULT (datetime('now')));"
    )
    old.close()
    conn = connect(path)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(conversations)")}
    conn.close()
    assert {"channel", "visitor_token_hash"} <= cols


def test_visitor_token_matches_rejects_bad_input():
    token = widget.new_visitor_token()
    stored = widget.hash_key(token)
    assert widget.visitor_token_matches(token, stored)
    assert not widget.visitor_token_matches(None, stored)
    assert not widget.visitor_token_matches(token, None)
    assert not widget.visitor_token_matches("wk_" + token[3:], stored)
    assert not widget.visitor_token_matches(token + "x", stored)
