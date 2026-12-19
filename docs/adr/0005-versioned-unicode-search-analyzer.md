# ADR 0005: One versioned, Unicode-normalising analyzer for documents and questions

## Status
Accepted (analyzer v2, after 1.0.0; supersedes the ASCII-only v1).

## Date
2026-12-19 (recorded)

## Context
Retrieval (ADR 0001) only works if documents and questions are turned
into terms the same way. Analyzer v1 kept only lowercase `[a-z0-9]+`, so a
Russian or Persian knowledge base had no search terms at all (every
question was handed off), and "café" did not match "cafe". Stored chunks
keep their analysed `search_text`, so changing the analyzer without
re-analysing old chunks would silently split one database into two
vocabularies.

## Decision
- `retrieval.normalize`: Unicode **NFKD** (full-width and presentation
  forms fold to plain letters and digits), combining marks dropped
  (accents), then `casefold`. Tokens are runs of letters and digits in any
  script (`[^\W_]+`), a small English stopword set is removed, and a light,
  conservative English stemmer folds plurals, `-ed`, `-ing` and trailing
  `-e`. The same functions build `chunks.search_text` at ingestion and the
  query at question time.
- The analyzer is part of the index contract: `ANALYZER_VERSION` (now 2) is
  stored in a `meta` table, and on startup a database whose stored version
  differs re-analyses every chunk once and the FTS5 index follows.

## Alternatives considered
- **Index raw text and rely on FTS5's `unicode61` tokenizer**: it handles
  case and diacritics, but stemming and stopwords would still live in
  Python, so the two halves could drift. FTS5 still tokenizes the stored
  `search_text` with `unicode61`, but that text is already analysed, so
  the Python analyzer is the single source of truth.
- **A full stemmer (Snowball) or language detection**: better for English
  morphology and other languages, but a new dependency and per-language
  behaviour; the light stemmer is deliberately conservative so it never
  merges unrelated support words.
- **Re-analyse lazily or leave old chunks**: mixed vocabularies give wrong
  scores with no error.

## Consequences
- Non-Latin knowledge bases are searchable, and spelling variants with
  accents, full-width digits or ligatures match. No change on the English
  eval set (tests/eval).
- Scripts written without spaces (Chinese, Japanese, Thai) are not
  segmented into words, and stemming is English-only.
- Any change to `normalize`, `tokenize`, `stem` or the stopwords must bump
  `ANALYZER_VERSION`; the first start after such a change re-analyses the
  whole database, which takes time on a large corpus.
