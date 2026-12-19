"""The search analyzer (normalize -> tokenize -> stem) and its index
contract: documents and questions are analysed identically, in any script,
and stored search terms are rebuilt when the analyzer version changes."""

from __future__ import annotations

import pytest
from test_retrieval import RETURNS, SHIPPING, _add_doc, _db

from app.database import analyzer_version, connect
from app.retrieval import ANALYZER_VERSION, index_text, normalize, search_chunks, tokenize


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Café", "cafe"),
        ("RÜCKGABE", "ruckgabe"),
        ("Straße", "strasse"),
        ("３０ days", "30 days"),  # full-width digits
        ("ﬁle", "file"),  # ligature
        ("ＲＥＦＵＮＤ", "refund"),  # full-width letters
    ],
)
def test_normalize_folds_presentation_forms_accents_and_case(text, expected):
    assert normalize(text) == expected


@pytest.mark.parametrize(
    ("text", "tokens"),
    [
        ("Return within 30 days!", ["return", "within", "30", "days"]),
        ("pre-paid label", ["pre", "paid", "label"]),
        ("snake_case_word", ["snake", "case", "word"]),
        ("Возврат товара", ["возврат", "товара"]),
        ("بازگشت کالا", ["بازگشت", "کالا"]),
        ("I’ve got an order", ["ve", "got", "order"]),
    ],
)
def test_tokenize_keeps_letters_of_every_script(text, tokens):
    assert tokenize(text) == tokens


def test_document_and_question_spellings_meet_in_the_index():
    db = _db(docs=(("Café menu", "Our café accepts returns of unopened coffee beans."),))
    for question in ("cafe returns", "CAFÉ RETURNS", "ｃａｆｅ returns"):
        hits = search_chunks(db, 1, question)
        assert [h.document_title for h in hits] == ["Café menu"], question


def test_full_width_numbers_match_ascii_numbers():
    db = _db()
    hits = search_chunks(db, 1, "return within ３０ days")
    assert hits and hits[0].document_title == "Returns Policy"
    assert "30" in hits[0].matched_terms


@pytest.mark.parametrize(
    ("title", "text", "question"),
    [
        (
            "Политика возврата",
            "Вы можете вернуть любой товар в течение 30 дней после доставки.",
            "Как вернуть товар?",
        ),
        (
            "سیاست بازگشت",
            "شما می‌توانید هر کالا را تا ۳۰ روز پس از تحویل بازگشت دهید.",
            "چطور کالا را بازگشت دهم؟",
        ),
    ],
)
def test_non_latin_knowledge_bases_are_searchable(title, text, question):
    # Analyzer 1 dropped every non-ASCII letter, so these questions had no
    # content terms at all and always went to a human.
    db = _db(docs=((title, text), ("Shipping FAQ", SHIPPING)))
    hits = search_chunks(db, 1, question)
    assert hits and hits[0].document_title == title


def test_new_database_records_the_analyzer_version(tmp_path):
    db = connect(tmp_path / "new.db")
    assert analyzer_version(db) == ANALYZER_VERSION
    db.close()


def test_chunks_from_an_older_analyzer_are_reindexed(tmp_path):
    path = tmp_path / "v1.db"
    db = connect(path)
    db.execute("INSERT INTO tenants (id, name, slug) VALUES (1, 'Acme', 'acme')")
    _add_doc(db, 1, "Café menu", "Our café accepts returns of unopened beans.")
    _add_doc(db, 1, "Returns Policy", RETURNS)
    # Simulate a database written by analyzer 1: ASCII-only terms, so the
    # accented word was split ("caf") and no version was recorded.
    db.execute("UPDATE chunks SET search_text = 'our caf accept return unopen bean' WHERE id = 1")
    db.execute("DELETE FROM meta WHERE key = 'analyzer_version'")
    db.commit()
    assert search_chunks(db, 1, "cafe") == []
    db.close()

    db = connect(path)
    assert analyzer_version(db) == ANALYZER_VERSION
    stored = db.execute("SELECT search_text FROM chunks WHERE id = 1").fetchone()[0]
    assert stored == index_text("Our café accepts returns of unopened beans.")
    # The FTS5 index followed the update (trigger), so the new terms match.
    assert [h.document_title for h in search_chunks(db, 1, "cafe")] == ["Café menu"]
    db.close()


def test_reindex_runs_once(tmp_path):
    path = tmp_path / "once.db"
    db = connect(path)
    db.execute("INSERT INTO tenants (id, name, slug) VALUES (1, 'Acme', 'acme')")
    _add_doc(db, 1, "Returns Policy", RETURNS)
    db.commit()
    db.execute("UPDATE chunks SET search_text = 'sentinel' WHERE id = 1")
    db.commit()
    db.close()
    # Version already current: a later connect must not rewrite the terms.
    db = connect(path)
    assert db.execute("SELECT search_text FROM chunks").fetchone()[0] == "sentinel"
    db.close()


def test_tenant_scores_ignore_other_tenants_documents():
    """BM25 statistics (chunk count, average length, document frequency)
    are per tenant: another tenant's corpus cannot change this tenant's
    ranking or scores."""
    db = _db()
    before = [(h.document_title, h.score) for h in search_chunks(db, 1, "return refund item")]
    for i in range(30):
        _add_doc(db, 2, f"Beta returns {i}", "Return refund item " * (i + 1))
    db.commit()
    after = [(h.document_title, h.score) for h in search_chunks(db, 1, "return refund item")]
    assert before == after
    assert all(not t.startswith("Beta") for t, _ in after)
