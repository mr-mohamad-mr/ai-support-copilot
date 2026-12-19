# Architecture decision records

Why the system is built the way it is. Each record gives the context, the
decision, the alternatives that were weighed and the consequences, so a
change can be judged against the reasons rather than rediscovered.

Records are numbered and never deleted: a decision that changes gets a new
record that supersedes the old one. These were written down on 2026-12-19
for decisions already in the code; each says which release introduced it.

| # | Decision | Status |
|---|----------|--------|
| [0001](0001-sqlite-fts5-bm25-retrieval.md) | SQLite FTS5 candidates + per-tenant BM25 for retrieval | Accepted |
| [0002](0002-extractive-answers-with-validated-llm-step.md) | Extractive answers by default; an optional LLM step that must pass citation checks | Accepted |
| [0003](0003-public-widget-key-and-visitor-tokens.md) | A public, chat-only widget key with an origin allowlist, and per-conversation visitor tokens | Accepted |
| [0004](0004-stdlib-observability.md) | Request IDs, allowlisted JSON logs and a stdlib Prometheus `/metrics` | Accepted |
| [0005](0005-versioned-unicode-search-analyzer.md) | One versioned, Unicode-normalising analyzer for documents and questions | Accepted |

Template: Status, Date, Context, Decision, Alternatives considered,
Consequences.
