"""Unit tests for the origin helpers in app.widget (normalisation, same-origin
shortcut and allowlist lookups) without going through the HTTP layer."""

from __future__ import annotations

import sqlite3

import pytest

from app import widget


@pytest.fixture()
def db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE widget_origins (tenant_id INTEGER, origin TEXT)")
    conn.execute("CREATE TABLE widget_keys (tenant_id INTEGER, key_hash TEXT)")
    yield conn
    conn.close()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://Shop.Example.com", "https://shop.example.com"),
        ("https://shop.example.com:443/", "https://shop.example.com"),
        ("http://shop.example.com:80", "http://shop.example.com"),
        ("http://localhost:3000", "http://localhost:3000"),
        ("  https://a.example.com  ", "https://a.example.com"),
        ("http://[::1]:8080", "http://[::1]:8080"),
    ],
)
def test_normalize_origin_canonical_form(raw, expected):
    assert widget.normalize_origin(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "ftp://example.com",
        "example.com",
        "https://example.com/path",
        "https://example.com?x=1",
        "https://example.com#frag",
        "https://user:pw@example.com",
        "https://*.example.com",
        "https://example.com:notaport",
        "https://example.com:99999",
    ],
)
def test_normalize_origin_rejects_non_origins(raw):
    with pytest.raises(ValueError):
        widget.normalize_origin(raw)


def test_set_origins_dedupes_sorts_and_skips_blank(db):
    result = widget.set_origins(
        db,
        1,
        ["https://B.example.com", "https://b.example.com:443", "", "  ", "https://a.example.com"],
    )
    assert result == ["https://a.example.com", "https://b.example.com"]
    assert widget.allowed_origins(db, 1) == result


def test_set_origins_replaces_previous_list_and_is_tenant_scoped(db):
    widget.set_origins(db, 1, ["https://one.example.com"])
    widget.set_origins(db, 2, ["https://two.example.com"])
    widget.set_origins(db, 1, ["https://uno.example.com"])
    assert widget.allowed_origins(db, 1) == ["https://uno.example.com"]
    assert widget.allowed_origins(db, 2) == ["https://two.example.com"]


def test_set_origins_invalid_entry_raises_before_touching_rows(db):
    widget.set_origins(db, 1, ["https://keep.example.com"])
    with pytest.raises(ValueError):
        widget.set_origins(db, 1, ["https://ok.example.com", "https://bad.example.com/x"])
    assert widget.allowed_origins(db, 1) == ["https://keep.example.com"]


def test_same_origin_matches_host_header_case_insensitively():
    assert widget.is_same_origin("http://App.Local:8000", " app.local:8000 ")
    assert not widget.is_same_origin("http://app.local:8000", "other.local:8000")
    assert not widget.is_same_origin("http://app.local:8000", None)
    assert not widget.is_same_origin("http://app.local:8000", "")


def test_origin_allowed_for_tenant(db):
    widget.set_origins(db, 1, ["https://shop.example.com"])
    assert widget.origin_allowed_for_tenant(db, 1, "https://SHOP.example.com:443", None)
    assert not widget.origin_allowed_for_tenant(db, 2, "https://shop.example.com", None)
    assert not widget.origin_allowed_for_tenant(db, 1, "not an origin", None)
    assert widget.origin_allowed_for_tenant(db, 2, "http://self.local", "self.local")


def test_origin_allowed_for_any_tenant(db):
    widget.set_origins(db, 7, ["https://shop.example.com"])
    assert widget.origin_allowed_for_any_tenant(db, "https://shop.example.com", None)
    assert not widget.origin_allowed_for_any_tenant(db, "https://evil.example.com", None)
    assert not widget.origin_allowed_for_any_tenant(db, "javascript:alert(1)", None)
    assert widget.origin_allowed_for_any_tenant(db, "http://self.local", "self.local")


def test_tenant_for_key_rejects_bad_prefix_and_oversized_keys(db):
    assert widget.tenant_for_key(db, "nope") is None
    assert widget.tenant_for_key(db, widget.KEY_PREFIX + "x" * 200) is None
    key = widget.KEY_PREFIX + "abc"
    db.execute("INSERT INTO widget_keys VALUES (5, ?)", (widget.hash_key(key),))
    assert widget.tenant_for_key(db, key) == 5
