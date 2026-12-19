# Changelog

## 1.1.0 (2026-12-19)

Release: [v1.1.0](https://github.com/mr-mohamad-mr/ai-support-copilot/releases/tag/v1.1.0).
Operators can now see how the Copilot is doing (`/metrics`, request IDs,
JSON logs), non-English knowledge bases are searchable, the widget is
styled and keyboard/screen-reader friendly on any site, and widget
conversations can no longer be continued by another visitor. API errors
share one envelope, and the API contract is committed as OpenAPI. Quality
is measured on a held-out eval, in a real browser and in the built
container on every push. No endpoint or response field was removed:
error responses keep `detail` (422 items drop only `input` and `ctx`)
and add `error`. Widget conversations started before this release cannot
be continued from the widget (see Security).

### Added
- **Architecture decision records** (`docs/adr/`): SQLite FTS5 + BM25
  retrieval, extractive answers with a validated optional LLM step, the
  public widget key + visitor token model, stdlib observability, and the
  versioned Unicode analyzer. `tests/test_docs.py` checks the index and the
  constants the records quote against the code.
- **Browser E2E tests** (`e2e/`, Playwright + headless Chromium, own CI
  job): sign-up, sign-out and sign-in, a refused wrong password, document
  upload in Admin, in-app chat with a citation, widget key + origin
  allowlist, the widget on an allowlisted origin (cited answer, follow-up
  handoff, `Escape` returns focus) and refusal on an unlisted origin.
- **Eval audit** ([docs/evals.md](docs/evals.md)): the retrieval eval set
  gains `split` (dev / held-out test) and `category` fields and 30 held-out
  test cases. `scripts/eval_retrieval.py` reports hit@1, hit@3, handoff
  accuracy and wrong-answer rate per split and category with 95% Wilson
  intervals and lists every miss. Measured: dev 18/18 hit@1, 3/3 handoffs;
  test 18/22 hit@1, 5/8 handoffs. `tests/test_eval.py` gates on those
  floors.
- **Error envelope** (`app/errors.py`): every error keeps FastAPI's
  `detail` and adds `error: {code, message, request_id}`; validation errors
  add `error.fields` and no longer echo the rejected input (FastAPI's
  default `422` sent a too-short password back); unhandled exceptions
  return a generic `500` with `code = internal_error`.
- **OpenAPI contract** committed at `docs/api/openapi.json`, generated from
  the app by `scripts/export_openapi.py`, with a test that fails when it is
  stale. Operations are tagged and summarised, error statuses are
  documented with the `ErrorOut` schema, and `X-Widget-Key` is declared as
  an `APIKeyHeader` security scheme.
- `POST /documents` returns a `Location` header; paginated lists include
  `pages`.
- **Observability** (`app/observability.py`, stdlib only): an ASGI
  middleware adds `X-Request-ID` to every response (a caller's id is kept
  when it is short and plain) and writes one JSON access-log line per
  request with method, route template, status and `duration_ms`; chat and
  LLM-step events are logged as JSON too, from an allowlist of fields
  (no bodies, headers, tokens, keys or IPs). New `GET /metrics` in the
  Prometheus text format: request count and latency histogram per route
  template, `copilot_chat_answers_total{answer_mode="llm|extractive|handoff"}`
  and LLM-step outcomes and latency. Optional `COPILOT_METRICS_TOKEN`;
  `COPILOT_LOG_LEVEL`, `COPILOT_LOG_FORMAT`.
- **Architecture diagram** (`docs/diagrams/`): `architecture.json` rendered
  with the fireworks-tech-graph CLI to `architecture.svg` and
  `architecture.png` (layout, marker and collision checks pass), plus an
  animated `POST /chat` flow (`chat-flow.svg` with SMIL, `chat-flow.gif`)
  generated from the SVG's own edge geometry by `chat_flow.py`. Embedded
  in the README.
- README "Built with skills" table: every agent skill used as a
  reference, its source repository and what it changed here.
- Unit tests for widget origin normalisation and the allowlist helpers.

### Changed
- **Dependency audit**: new `audit.yml` workflow runs `pip-audit --strict`
  over the runtime, dev and E2E requirements on push, pull request and
  weekly. Audit on 2026-12-19: no known vulnerabilities; the manifests
  have no standard-library shadowing, backports, unpinned or duplicate
  entries. `greenlet` (Playwright's only dependency) is now pinned too.
- **Container**: two-stage `Dockerfile` (virtualenv built in a build stage,
  copied into the runtime), base image pinned by tag and digest
  (`python:3.12.16-slim-trixie@sha256:d348…0c14`), fixed non-root uid
  10001, exec-form `HEALTHCHECK`, a stricter `.dockerignore`. Compose adds
  a read-only root filesystem with tmpfs `/tmp`, `cap_drop: [ALL]`,
  `no-new-privileges` and memory/pid limits. New CI job: compose
  validation, `docker build` and `scripts/docker_smoke.sh` (healthcheck,
  `/health`, sign-up, document, cited `/chat`). Dependabot watches the
  base image.
- Accessibility pass from a Web Interface Guidelines audit: skip link, ARIA
  tabs with arrow keys, `aria-invalid` + focus on empty required fields,
  `aria-describedby` hints, Enter-to-send in Chat, a polite "Thinking…"
  status and `aria-controls` in the widget, decorative icons hidden,
  `.sr-only` instead of inline off-screen styles, tabular numbers,
  `overscroll-behavior: contain` on chat logs, `theme-color`. Covered by
  `e2e/test_a11y.py` (keyboard, focus, live regions, WCAG AA contrast).
- **Search analyzer v2** (`retrieval.normalize`, `ANALYZER_VERSION = 2`):
  text is NFKD-normalised, accents stripped and case-folded before
  tokenizing, and tokens are letters/digits of any script. Before, only
  `[a-z0-9]` survived, so a non-English knowledge base had no search terms
  (every question was handed off) and "cafe" did not match "café".
  Existing databases re-analyse their chunks once on startup (a `meta`
  table records the analyzer version). No change on the English eval set.
- Tests: each test gets its own SQLite file in `tmp_path` (was a fixed
  file inside `tests/`, shared by every test), a `db_path` fixture
  replaces the imported constant, and password hashing uses a low work factor in tests only
  (`security.PBKDF2_ITERATIONS`; the production 200,000 is pinned by a
  test). Full suite: about 143 s → 15 s locally.
- CI measures line + branch coverage with pytest-cov and fails below 97%
  (measured 97.41% when the gate was added); new edge-case tests cover the
  proxy-aware client IP, signed-but-invalid tokens, user-management
  conflicts and conversation titles.
- Dependencies updated: FastAPI 0.166.0, uvicorn 0.56.0, uvloop 0.24.0,
  httpx 0.29.0, httpx2/httpcore2 2.18.1, idna 3.21, opentelemetry-api
  1.46.1, packaging 26.4, plus the GitHub Actions used by CI.

### Fixed
- `docker-compose.yml` used `start-period` in its healthcheck, which
  Compose rejects (`start_period`); `docker compose up` failed validation.
  Found by the new compose check in CI.
- The signed-out page showed the app nav (a `display: flex` rule beat the
  `hidden` attribute) and a "Could not load conversations" error; signing
  out left the previous user's open conversation on the page.
- The widget was unstyled on customers' sites (its styles lived in the
  app's stylesheet). `widget.js` now adds a scoped `widget.css` itself;
  `data-styles="none"` opts out.
- Focus rings were a translucent box-shadow, invisible on the dark header
  and dropped in forced-colors mode; they are now outlines.
- Rate limiter: the memory sweep that bounds state under key spraying
  never removed expired keys (their history is only pruned when the same
  key is checked again), and `retry_after` allocated state for keys it had
  never seen. Both fixed, with fake-clock unit tests.
- A corrupt stored password hash or a non-ASCII token signature raised a
  `TypeError` (a `500`) instead of failing authentication; a malformed
  stored citation row could break the analytics summary. All are now
  handled.

### Security
- **Widget conversations bound to their visitor**: conversation ids are
  sequential, so any visitor holding a tenant's public widget key could
  append messages to another visitor's widget conversation by sending its
  id. A new widget conversation now returns a one-time `visitor_token`
  (only its SHA-256 hash is stored, compared in constant time), and
  continuing it needs the token; every mismatch is the same `404`.
  Widget conversations created before this change can no longer be
  continued from the widget (staff can still reply). `widget.js` sends the
  token and starts a new conversation if the old one is refused.
- **LLM step prompt-injection guards**: retrieved chunks and the question
  are wrapped in their own delimiters with look-alike tags defused and
  invisible format characters stripped; the system prompt states the
  instruction hierarchy; replies are rejected when they echo the prompt's
  delimiters or rules, carry a link, e-mail address or phone number that
  is not in the retrieved sources, or are not text (a non-text reply used
  to raise and return a `500`). Invisible characters are stripped from
  accepted replies.

## 1.0.0 (2026-11-28)

First tagged release: [v1.0.0](https://github.com/mr-mohamad-mr/ai-support-copilot/releases/tag/v1.0.0).
It includes everything listed under 0.1.0 and 0.2.0 below.

### Added
- Dependabot config (pip and GitHub Actions, weekly).
- Issue templates (bug report, feature request) and a pull request template.
- MIT `LICENSE` file.

## 0.2.0 (2026-11-23)

### Security
- **Widget key**: the embeddable widget now uses a per-tenant public widget
  key (`X-Widget-Key`) that can only call `POST /chat`. Owners/admins
  create, rotate and revoke it (`/widget-key`); only its SHA-256 hash is
  stored.
- **CORS**: `/chat` answers browser preflights only for origins on a
  tenant's allowlist (`PUT /widget-key/origins`), and checks the origin of
  widget requests against the key's own tenant. `Authorization` is never
  allowed cross-origin.
- **Rate limits** (in memory, configurable via `COPILOT_*_RATE`): failed
  logins per IP + username and per IP, registrations per IP, widget
  questions per key + IP and per key. Over the limit: `429` + `Retry-After`.
- **Startup check**: the app refuses to start with the built-in dev JWT
  secret unless `COPILOT_ENV=dev`.
- **Roles enforced**: owner/admin manage documents, users, the widget key,
  conversation deletion and analytics; agents chat and read. New `/users`
  endpoints to add and remove admins and agents.

### Added
- Optional grounded LLM step (`COPILOT_LLM_PROVIDER`: `openai`,
  `openai-compatible`, `ollama`), OpenAI-compatible API via stdlib. The
  model sees only retrieved chunks; replies without valid `[n]` citations
  fall back to the extractive answer. Off by default.
- `answer_mode` on chat responses, `channel` on conversations (additive).
- Retrieval eval set (`tests/eval/`) with a hit-rate test, plus
  `scripts/eval_retrieval.py` and `scripts/bench_chat.py`.
- Two more demo documents (account & billing, warranty & repairs).
- Admin UI card for the widget key and allowed origins;
  `seed_demo.py --widget-key`.
- GitHub Actions CI (ruff + pytest on Python 3.11 and 3.12), ruff config,
  exact dependency pins (`requirements.txt`, `requirements-dev.txt`).

### Changed
- Retrieval uses SQLite FTS5 with BM25 instead of rebuilding a TF-IDF index
  on every question (median `/chat` latency on 4,406 chunks: about
  350 ms → 17 ms). Light stemming matches word variants. Scores are
  normalised BM25 (0..1) with a relevance floor of 0.12, so `top_score`
  values differ from 0.1.x. Existing databases are migrated on startup.
- Tests use the `httpx2` test-client transport (removes the Starlette
  deprecation warning).

### Fixed
- Intermittent `500` errors under concurrent requests: the per-request
  SQLite connection could be used from a different threadpool thread than
  the one that opened it.

### Breaking changes
- `widget.js` no longer accepts `data-token`; use `data-widget-key` with a
  widget key. Embedding a login token in a public page is no longer
  supported.
- Agents (`role = agent`) get `403` on management endpoints (documents
  create/delete, conversation delete, analytics, users, widget key).
  Existing accounts are all owners, so they are unaffected.
- Without `COPILOT_SECRET`, the app only starts with `COPILOT_ENV=dev`.
- `POST /auth/login` and `POST /auth/register` can return `429`.

## 0.1.0

First release: multi-tenant FastAPI + SQLite backend with JWT auth,
document ingestion and chunking, TF-IDF retrieval with extractive cited
answers and human handoff, conversation storage, per-tenant analytics, a
vanilla JS web app and embeddable widget, and a Docker Compose setup.
