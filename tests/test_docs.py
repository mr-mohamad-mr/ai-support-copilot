"""Docs drift checks: the ADR index lists every record, and the numbers the
ADRs quote from the code are still the numbers in the code."""

from __future__ import annotations

import re
from pathlib import Path

from app import retrieval

ADR_DIR = Path(__file__).resolve().parent.parent / "docs" / "adr"


def test_adr_index_lists_every_record():
    records = sorted(p.name for p in ADR_DIR.glob("[0-9][0-9][0-9][0-9]-*.md"))
    assert len(records) >= 3
    index = (ADR_DIR / "README.md").read_text(encoding="utf-8")
    for name in records:
        assert f"({name})" in index, f"{name} missing from docs/adr/README.md"
    for i, name in enumerate(records, start=1):
        assert name.startswith(f"{i:04d}-"), "ADR numbers must be sequential"
        text = (ADR_DIR / name).read_text(encoding="utf-8")
        assert text.startswith(f"# ADR {i:04d}: ")
        for section in ("## Status", "## Context", "## Decision", "## Consequences"):
            assert section in text, f"{name} lacks {section}"


def test_adr_constants_match_the_code():
    adr1 = (ADR_DIR / "0001-sqlite-fts5-bm25-retrieval.md").read_text(encoding="utf-8")
    assert f"`MIN_SCORE = {retrieval.MIN_SCORE}`" in adr1
    assert f"`RELATIVE_FLOOR = {retrieval.RELATIVE_FLOOR}`" in adr1
    assert f"`CANDIDATE_POOL = {retrieval.CANDIDATE_POOL}`" in adr1
    assert f"`k1 = {retrieval.BM25_K1}`" in adr1 and f"`b = {retrieval.BM25_B}`" in adr1
    adr5 = (ADR_DIR / "0005-versioned-unicode-search-analyzer.md").read_text(encoding="utf-8")
    assert re.search(rf"`ANALYZER_VERSION` \(now {retrieval.ANALYZER_VERSION}\)", adr5)
