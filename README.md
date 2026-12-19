# AI Support Copilot

[![CI](https://github.com/mr-mohamad-mr/ai-support-copilot/actions/workflows/ci.yml/badge.svg)](https://github.com/mr-mohamad-mr/ai-support-copilot/actions/workflows/ci.yml)

Multi-tenant AI support platform: each tenant uploads its own support
documents, and the platform answers customer questions from those documents
with citations, escalating to a human when it doesn't know. It ships with a
web app for the support team and an embeddable chat widget for the tenant's
own website.

![The web app answering from the knowledge base, with a citation](docs/screenshots/app-chat.png)

## Features

- **Multi-tenant by construction**: every row carries `tenant_id`, taken
  from the caller's token or widget key, never from the request.
- **Cited answers, honest handoffs**: SQLite FTS5 (BM25) retrieval; the
  answer quotes the best sentences with `[n]` citations (document, chunk,
  exact character offsets, score). When nothing is relevant enough, the
  question is flagged `needs_human` instead of guessed.
- **Optional grounded LLM step**: plug in any OpenAI-compatible model
  (OpenAI, a hosted API, or a free local one such as Ollama). It only sees
  the retrieved chunks, and its reply is rejected unless every citation
  maps to one of them. Off by default.
- **Embeddable widget with a public key**: a per-tenant widget key that can
  only ask questions, a CORS origin allowlist and per-visitor rate limits.
- **Roles**: owner and admins manage the tenant; agents chat and review.
- **Analytics**: questions, handoff rate, daily series, the documents that
  actually answer questions, recent handoffs.
- Plain FastAPI + stdlib `sqlite3`, vanilla JS frontend, no build step.

## Architecture

![Architecture: widget and staff clients, the FastAPI app with widget gate, auth and roles, POST /chat, FTS5/BM25 retrieval, extractive answer, optional LLM step with citation and injection checks, human handoff and observability, over SQLite](docs/diagrams/architecture.png)

How one `POST /chat` from the widget travels through it (the GIF loops; an
[animated SVG](docs/diagrams/chat-flow.svg) of the same flow plays in a
browser):

![Animated POST /chat flow: widget key, tenant scope and visitor token, FTS5 + BM25 retrieval, extractive answer, optional LLM rewrite and checks, answer_mode metric and JSON log, or a human handoff](docs/diagrams/chat-flow.gif)

The diagram is rendered from [`docs/diagrams/architecture.json`](docs/diagrams/architecture.json)
with the [fireworks-tech-graph](https://github.com/yizhiyanhua-ai/fireworks-tech-graph)
CLI (`render` → `check` → `export-png`), and the flow animation is drawn
from that SVG's own edge geometry by
[`docs/diagrams/chat_flow.py`](docs/diagrams/chat_flow.py) (CairoSVG +
ffmpeg), so the three files cannot drift apart.

Module map:

```
┌──────────────────────────────────────────────────────────────────┐
│ FastAPI app (app/main.py), one process, one SQLite database      │
│  /auth/*            register (tenant + owner), login, me         │
│  /users             owner/admin manage admins and agents         │
│  /widget-key        public widget key + CORS origin allowlist    │
│  /documents         ingest (chunk + index on write), list, delete│
│  /chat              question → retrieval → cited answer/handoff  │
│  /conversations     stored chats: list, get, delete              │
│  /analytics/summary per-tenant usage analytics                   │
│  /metrics           Prometheus text format                       │
├──────────────────────────────────────────────────────────────────┤
│ app/security.py   PBKDF2 passwords + HS256 JWT (stdlib)          │
│ app/config.py     env settings; refuses the dev secret in prod   │
│ app/ratelimit.py  in-memory sliding-window limits (login, widget)│
│ app/chunking.py   recursive chunker, 1000 chars / 15% overlap,   │
│                   heading context + exact char offsets           │
│ app/retrieval.py  FTS5 candidates → tenant-level BM25, 0..1      │
│                   score, extractive answer with [n] citations    │
│ app/llm.py        optional grounded generation + citation and    │
│                   prompt-injection checks                        │
│ app/observability.py X-Request-ID, JSON logs, Prometheus /metrics│
│ app/widget.py     widget keys (hashed), origin allowlist, CORS   │
│ app/analytics.py  per-tenant usage summary                       │
│ app/database.py   schema, FTS5 index + triggers, migrations      │
│ app/static/       vanilla JS app (chat, admin, analytics) and    │
│                   widget.js                                      │
└──────────────────────────────────────────────────────────────────┘
```

## Quickstart

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
COPILOT_ENV=dev .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

`COPILOT_ENV=dev` allows the built-in development JWT secret. Outside dev
mode the app refuses to start until `COPILOT_SECRET` is set to a real
secret.

Open <http://127.0.0.1:8000/> to sign in or create a workspace, chat, and
manage documents, the widget and conversations from Admin.

Seed demo data (tenant `Demo Store`, user `demo` / `demo-password`, four
sample documents). `--demo-chats` asks three questions so Analytics has
data; `--widget-key` creates a widget key and prints an embed snippet:

```bash
.venv/bin/python scripts/seed_demo.py --demo-chats --widget-key
```

## Configuration

| Variable | Default | Purpose |
| -------- | ------- | ------- |
| `COPILOT_SECRET` | dev-only value | JWT signing secret. **Required** unless `COPILOT_ENV=dev` |
| `COPILOT_ENV` | `production` | `dev` allows the built-in secret |
| `COPILOT_DB_PATH` | `copilot.db` next to `app/` | SQLite file |
| `COPILOT_LOGIN_RATE` | `10/300` | failed logins per client IP + username (count/seconds) |
| `COPILOT_LOGIN_IP_RATE` | `50/300` | failed logins per client IP |
| `COPILOT_REGISTER_RATE` | `10/3600` | registrations per client IP |
| `COPILOT_WIDGET_CHAT_RATE` | `20/60` | widget questions per widget key + client IP |
| `COPILOT_WIDGET_CHAT_KEY_RATE` | `600/60` | widget questions per widget key |
| `COPILOT_TRUST_PROXY` | off | take the client IP from `X-Forwarded-For` (only behind your own proxy) |
| `COPILOT_LLM_PROVIDER` | unset | `openai`, `openai-compatible`, `ollama` or `none` |
| `COPILOT_LLM_BASE_URL` / `_MODEL` / `_API_KEY` | per provider | see [LLM step](#optional-grounded-llm-step) |
| `COPILOT_LOG_LEVEL` | `INFO` | level of the `copilot.*` JSON logs |
| `COPILOT_LOG_FORMAT` | `json` | `text` for plain log lines while developing |
| `COPILOT_METRICS_TOKEN` | unset | if set, `GET /metrics` needs `Authorization: Bearer <token>` |

Rate limits are kept in memory per process: right for the single-process
deployment shipped here; use a shared store before running several workers.

## Roles

`POST /auth/register` creates a tenant and its **owner**. The owner can add
**admins** and **agents** (`POST /users`); admins can add agents.

| | owner | admin | agent |
| - | :-: | :-: | :-: |
| Chat, read documents and conversations | ✓ | ✓ | ✓ |
| Add/delete documents, delete conversations, analytics | ✓ | ✓ | |
| Manage the widget key and allowed origins | ✓ | ✓ | |
| Add/remove agents | ✓ | ✓ | |
| Add/remove admins | ✓ | | |

Roles are read from the database on every request, so a change applies to
existing tokens immediately.

## Embeddable widget

![The widget on another origin, answering with a citation](docs/screenshots/widget-cross-origin.png)

1. As owner or admin, open **Admin → Website widget** and create a widget
   key (or `POST /widget-key`). The key is shown once; only its hash is
   stored. Rotating it disables the old key immediately.
2. Add your website's origin (e.g. `https://shop.example.com`) to the
   allowed origins (`PUT /widget-key/origins`).
3. Paste the snippet:

```html
<script src="https://YOUR-COPILOT-HOST/static/js/widget.js"
        data-api="https://YOUR-COPILOT-HOST"
        data-widget-key="wk_..."
        data-title="Need help?"></script>
```

**Security model.** The widget key is public by design (it is in your page
source), so it grants one thing: `POST /chat` for its tenant. Every other
endpoint needs a signed-in user's token. Browsers on origins outside the
allowlist are refused at the CORS preflight and on the request itself, and
`Authorization` headers are never allowed cross-origin, so a user token
cannot be used from another site. Pages served by the Copilot itself
(such as the `/widget` demo) are always allowed. Requests are rate limited
per key + client IP and per key. Conversation ids are sequential, so a
widget conversation is bound to the visitor who started it: its first reply
carries a one-time `visitor_token` (only its SHA-256 hash is stored), and
continuing it needs `conversation_id` **and** that token; anything else is
a `404`. `widget.js` handles this for you. Conversations from the widget
show up in Admin with `channel: "widget"`.

**Styling.** `widget.js` adds its own stylesheet (`/static/css/widget.css`,
next to the script) to the host page, so the widget is styled on any
website. Every rule in it is scoped to `.copilot-widget-*` classes (a test
enforces this), so it never restyles your page. Add `data-styles="none"`
to the script tag to style it yourself.

## Accessibility

The app and the widget were audited against the
[Web Interface Guidelines](https://github.com/vercel-labs/web-interface-guidelines)
and the findings fixed:

- a skip link to the main content (it moves focus without touching the
  hash route), and keyboard focus shown as a real outline (kept in
  Windows high-contrast mode), light on the dark header and widget head;
- the sign-in / create-workspace tabs follow the ARIA tabs pattern
  (arrow keys, Home/End, roving `tabindex`, `tabpanel`s);
- empty required fields are marked `aria-invalid` and get focus, hints
  are tied to their fields with `aria-describedby`, usernames and origins
  have spellcheck and autocapitalise off;
- answers arrive in `role="log"` live regions; the widget has a polite
  "Thinking…" status, `aria-controls`/`aria-expanded` on its launcher,
  decorative icons hidden from screen readers, `Escape` to close with
  focus returned to the launcher;
- in Chat, Enter sends and Shift+Enter adds a line;
- the signed-out page no longer shows the app nav (a `display: flex` rule
  beat the `hidden` attribute) or a "could not load conversations" error,
  and signing out clears the previous user's open conversation;
- numbers use tabular figures, long titles and answers wrap, scrolling
  logs do not chain to the page, and `prefers-reduced-motion` is honoured.

`e2e/test_a11y.py` checks these in Chromium, including WCAG AA (4.5:1)
contrast for every visible text element on the sign-in, chat, admin and
analytics views and in the widget on a foreign site.

## Retrieval and answers

`POST /chat` asks a question against the tenant's own documents:

1. The question goes through the same analyzer the documents did:
   Unicode-normalised (full-width forms and ligatures folded, accents
   removed, case-folded, so "Café", "cafe" and "ｃａｆｅ" match), split into
   letters and digits of any script (a Russian or Persian knowledge base
   is searchable), stopwords removed, light stemming so "refund" matches
   "refunds" and "refunded".
2. SQLite FTS5 returns candidate chunks for the tenant, ranked by `bm25()`.
   The index is updated by triggers when documents are added or deleted,
   so nothing is rebuilt per request.
3. Candidates are re-scored with BM25 using the tenant's own statistics
   and normalised to 0..1. Below `MIN_SCORE` (0.12) a chunk is not an
   answer; if nothing clears it, `needs_human` is `true`.
4. The extractive answer quotes the best sentences of each hit with `[n]`
   markers and one citation per chunk.

Existing databases are migrated on startup (search terms backfilled, index
built once). The analyzer is versioned (`retrieval.ANALYZER_VERSION`): when
it changes, every stored chunk is re-analysed once and the FTS5 index
follows, so documents and questions never use different analyzers.

**Latency** (`scripts/bench_chat.py`, 4 synthetic documents, 4,406 chunks,
30 questions, in-process): the old per-request TF-IDF rebuild took a median
of about 350 ms per question; FTS5 takes about 17 ms. Ingestion is slower
because it now indexes (about 1.4 s instead of 0.5 s for the 3.6 MB corpus).

**Quality gate**: `tests/eval/eval_set.json` holds 52 labelled questions
over the demo documents in two splits: `dev` (18 answerable, 3 off-topic,
used while tuning) and a held-out `test` split (22 answerable, 8 that must
hand off: paraphrases, near-miss questions, normalisation and an injection
attempt). `python scripts/eval_retrieval.py` prints per-question results,
per-category pass rates and 95% confidence intervals. Currently dev is
18/18 hit@1 and 3/3 handoffs; test is 18/22 hit@1 and 5/8 handoffs.
`tests/test_eval.py` keeps dev perfect and fails if test drops below those
measured values. The audit, failure categories (missed paraphrases,
single-stray-word false matches) and what is not measured (the optional
LLM step) are in [docs/evals.md](docs/evals.md).

### Optional grounded LLM step

Off unless `COPILOT_LLM_PROVIDER` is set; without it, answers are exactly
the extractive ones above. When enabled, the model receives only the
retrieved chunks as numbered sources and must cite them as `[n]`. Its reply
is used only if it has citations, every citation points at a source it was
given, and every paragraph cites. Otherwise (or on `NO_ANSWER`, an error or
a timeout) the extractive answer is returned. Cited sources are renumbered
and only they are returned as citations; `answer_mode` in the response is
`generated` or `extractive`.

**Prompt-injection guards.** Retrieved chunks and the customer's question
are treated as untrusted data. Each chunk is wrapped in its own
`<source id="n">` block and the question in `<customer_question>`; look-alike
tags inside them are defused and invisible format characters (zero-width,
bidi overrides, Unicode tag characters) are stripped, so a document or a
question cannot close its block and pose as another source. The system
prompt states that only it gives instructions. A reply is also rejected
(extractive answer instead) when it echoes the prompt's delimiters or rules,
carries a link, e-mail address or phone number that is not in the retrieved
sources (an injected phishing link would otherwise pass as "cited" with a
`[1]` marker), or is not text at all. `tests/test_llm_injection.py` plays
injected documents and adversarial provider replies through a fake provider.

```bash
# Local and free, with Ollama (https://ollama.com):
ollama pull llama3.2
COPILOT_LLM_PROVIDER=ollama COPILOT_LLM_MODEL=llama3.2 ...

# Any OpenAI-compatible server (LM Studio, llama.cpp, vLLM, hosted APIs):
COPILOT_LLM_PROVIDER=openai-compatible \
COPILOT_LLM_BASE_URL=http://127.0.0.1:1234/v1 COPILOT_LLM_MODEL=my-model ...

# OpenAI (needs a key; without one the step stays off):
COPILOT_LLM_PROVIDER=openai COPILOT_LLM_API_KEY=sk-... COPILOT_LLM_MODEL=gpt-4o-mini ...
```

## API

| Method | Endpoint | Auth | Description |
| ------ | -------- | ---- | ----------- |
| GET | `/health` | none | liveness |
| GET | `/metrics` | none, or `COPILOT_METRICS_TOKEN` | Prometheus text format |
| POST | `/auth/register` | none | `{tenant_name, username, password}` → tenant + owner (rate limited) |
| POST | `/auth/login` | none | → `{access_token}` (JWT, 24 h; failed attempts rate limited) |
| GET | `/auth/me` | Bearer | current user + tenant |
| GET | `/tenants/me` | Bearer | current tenant |
| GET | `/users` | owner/admin | users of the tenant |
| POST | `/users` | owner/admin | `{username, password, role: admin\|agent}` |
| DELETE | `/users/{id}` | owner/admin | remove an agent (owner: also admins) |
| GET | `/widget-key` | owner/admin | `{configured, key_prefix, created_at, allowed_origins}` |
| POST | `/widget-key` | owner/admin | create or rotate; `{allowed_origins?}` → includes `key` (shown once) |
| PUT | `/widget-key/origins` | owner/admin | `{allowed_origins: [...]}` |
| DELETE | `/widget-key` | owner/admin | revoke |
| POST | `/documents` | owner/admin | `{title, content, source?}` → document with chunks |
| GET | `/documents?page=&page_size=` | Bearer | paginated, own tenant only |
| GET | `/documents/{id}` | Bearer | document with its chunks |
| DELETE | `/documents/{id}` | owner/admin | delete document + chunks |
| POST | `/chat` | Bearer or `X-Widget-Key` | `{question, conversation_id?, visitor_token?, top_k?}` → `{answer, citations, needs_human, top_score, answer_mode, visitor_token?}` (widget: `visitor_token` on a new conversation's first reply; required to continue it) |
| OPTIONS | `/chat` | none | CORS preflight for allowlisted widget origins |
| GET | `/conversations?page=&page_size=` | Bearer | paginated, own tenant only |
| GET | `/conversations/{id}` | Bearer | conversation with its messages |
| DELETE | `/conversations/{id}` | owner/admin | delete conversation + messages |
| GET | `/analytics/summary?days=` | owner/admin | usage analytics (below) |

Example:

```bash
curl -X POST http://127.0.0.1:8000/chat \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"question": "How can I return an item?"}'
# → {"answer": "…within 30 days of delivery. … [1]",
#    "citations": [{"document_title": "Returns Policy", "char_start": 0, …}],
#    "needs_human": false, "top_score": 0.80, "answer_mode": "extractive"}
```

### Errors

Every error response has the same shape. `detail` is FastAPI's usual field
(kept for existing clients); `error` adds a stable `code`, the `message`
and the `request_id` that is also in the `X-Request-ID` header:

```json
{"detail": "document not found",
 "error": {"code": "not_found", "message": "document not found", "request_id": "4f1c…"}}
```

Codes: `unauthorized` (401), `forbidden` (403), `not_found` (404),
`method_not_allowed` (405), `conflict` (409), `validation_error` (422, with
`error.fields: [{field, message}]`), `rate_limited` (429, with
`Retry-After`), `internal_error` (500, never the exception text).
Validation errors never echo the rejected input (a password that is too
short is not sent back). `POST /documents` returns `Location:
/documents/{id}`; paginated lists include `pages`.

### OpenAPI

The contract is generated from the code and committed at
[`docs/api/openapi.json`](docs/api/openapi.json) (OpenAPI 3.1): every
operation is tagged and summarised, both auth schemes are declared
(`HTTPBearer`, and `APIKeyHeader` for `X-Widget-Key`), and every error
status is documented with the shared `ErrorOut` schema. The running app
serves the same spec at `/openapi.json` and interactive docs at `/docs`.
`tests/test_openapi_spec.py` fails when the committed file is stale;
regenerate it with `python scripts/export_openapi.py`.

### Analytics

`GET /analytics/summary?days=14` (`days` 1–90, default 14):

| Field | Meaning |
| ----- | ------- |
| `total_questions` / `total_conversations` | lifetime totals for this tenant |
| `answered` / `handed_off` / `handoff_rate` | assistant replies split by the `needs_human` flag |
| `avg_questions_per_conversation` | questions per conversation |
| `avg_citation_score` | mean top-citation score on answered questions (`null` when none) |
| `daily[]` | one row per day (`date`, `questions`, `answered`, `handed_off`), zero-filled |
| `top_documents[]` | the 5 most-cited documents with citation counts |
| `recent_handoffs[]` | the last 10 questions that needed a human, with conversation id |

The **Analytics** view in the app shows the same data. Headline totals
cover the tenant's whole history; `days` bounds the daily series and the
handoffs list.

## Docker

```bash
cp .env.example .env   # set a real COPILOT_SECRET
docker compose up --build
```

Then open <http://127.0.0.1:8000/>. The SQLite database lives in the named
volume `copilot-data` (mounted at `/data`), so data survives
`docker compose down`. The port is bound to localhost only and the
container health-checks `GET /health`.

The image is two-stage: dependencies are installed into a virtualenv in a
build stage and only that is copied into the runtime stage, on
`python:3.12.16-slim-trixie` pinned by digest (Dependabot bumps it). It
runs as a fixed non-root uid (10001). Compose runs it with a read-only
root filesystem (plus a small tmpfs `/tmp`), all Linux capabilities
dropped, `no-new-privileges`, and memory and process limits, and restarts
it unless stopped. CI validates the compose file, builds the image and
runs `scripts/docker_smoke.sh`, which starts the container with the same
restrictions, waits for the healthcheck to report healthy and then signs
up, adds a document and gets a cited `/chat` answer over HTTP. Seed demo data inside the stack with:

```bash
docker compose run --rm api python scripts/seed_demo.py --base-url http://api:8000 --demo-chats
```

To use a local Ollama from the container, set
`COPILOT_LLM_BASE_URL=http://host.docker.internal:11434/v1` in `.env`.

## Observability

Built so these questions can be answered from telemetry alone: is `/chat`
slow or failing, how are questions being answered (LLM, extractive or a
human handoff), is the LLM provider failing or being rejected, and what
happened to one request.

- **Request IDs.** Every response carries `X-Request-ID`. A caller's own id
  (for example from a reverse proxy) is kept when it is 1–64 plain
  characters (`A-Z a-z 0-9 . _ : -`); otherwise a new one is minted.
- **Structured logs.** `copilot.*` loggers write one JSON object per line
  to stderr, each with `ts`, `level`, `event` and the `request_id`:
  `http_request` (method, route template, status, `duration_ms`),
  `chat_answered` (tenant id, channel, `answer_mode`, hit count, top score)
  and `llm_failed` / `llm_rejected` (outcome, exception type, duration).
  Fields come from an allowlist: questions, answers, document text,
  headers, tokens, widget keys, visitor tokens, passwords, client IPs and
  query strings are never logged, and an exception is logged by type only.
- **Metrics.** `GET /metrics` serves the Prometheus text format (stdlib,
  no client library): `copilot_http_requests_total{method,route,status}`
  (status class such as `2xx`), the `copilot_http_request_duration_seconds`
  histogram, `copilot_chat_answers_total{answer_mode,channel}` with
  `answer_mode` `llm`, `extractive` or `handoff`, and the LLM step's
  `copilot_llm_requests_total{outcome}` (`accepted`, `rejected`, `error`)
  plus its latency histogram. Labels are route *templates* such as
  `/documents/{doc_id}` (unknown paths are `unmatched`), so cardinality
  stays bounded. Counters live in process memory, like the rate limits.

```console
$ curl -si localhost:8000/health | grep -i x-request-id
x-request-id: 3f2c…
$ curl -s localhost:8000/metrics | grep chat_answers
copilot_chat_answers_total{answer_mode="extractive",channel="app"} 12
```

## Built with skills

Agent skills used as references for this release. Their text was read as
guidance; every change was written and tested in this repo.

| Skill | Source | What it changed here |
|-------|--------|----------------------|
| security-review | [getsentry/skills](https://github.com/getsentry/skills) | Traced attacker-controlled input to confirmed findings: the widget visitor-token fix (sequential conversation ids could be continued by any holder of the public key). |
| llm-redteam | [awarexone/Agentic-Bug-Hunter](https://github.com/awarexone/Agentic-Bug-Hunter) | Direct/indirect prompt injection, invisible-Unicode smuggling, prompt leaks and exfiltration links: the delimited prompt and reply checks in `app/llm.py`, `tests/test_llm_injection.py`. |
| observability-and-instrumentation | [addyosmani/agent-skills](https://github.com/addyosmani/agent-skills) | On-call questions first, correlation ids, allowlisted structured logs, RED metrics with bounded labels: `app/observability.py`, `/metrics`, `X-Request-ID`. |
| fireworks-tech-graph | [yizhiyanhua-ai/fireworks-tech-graph](https://github.com/yizhiyanhua-ai/fireworks-tech-graph) | JSON graph → render → check → PNG: `docs/diagrams/architecture.*` and the animated `/chat` flow. |
| fastapi | [fastapi/fastapi](https://github.com/fastapi/fastapi) | Reusable `Annotated` dependency aliases (`DbDep`, `UserDep`, `ManagerDep`, `PrincipalDep`), documented error responses per route, and the exception handlers behind the error envelope. |
| api-design-principles | [wshobson/agents](https://github.com/wshobson/agents) | One error envelope (`error.code`, `message`, `request_id`, `fields`) that no longer echoes rejected input; `Location` on create; `pages` on paginated lists. |
| openapi-spec-generation | [wshobson/agents](https://github.com/wshobson/agents) | Tagged, summarised operations, `ErrorOut` on error statuses, `X-Widget-Key` as an API-key scheme; committed `docs/api/openapi.json` with a staleness test. |
| python-testing-patterns | [wshobson/agents](https://github.com/wshobson/agents) | A fresh SQLite file per test, a `db_path` fixture, fast hashing in tests only, the 97% line + branch coverage gate and edge-case tests (suite ~143 s → ~15 s). |
| distributed-search | [proyecto26/system-design-skills](https://github.com/proyecto26/system-design-skills) | Treating the analyzer as part of the index contract: Unicode-normalising analyzer v2 and a versioned one-time reindex on startup (ADR 0005). |
| eval-audit | [hamelsmu/evals-skills](https://github.com/hamelsmu/evals-skills) | Dev/held-out test split, failure categories from observed misses, Wilson intervals, honest floors and the audit in `docs/evals.md` (noting the LLM step is unevaluated). |
| webapp-testing | [anthropics/skills](https://github.com/anthropics/skills) | Playwright (Python, headless Chromium) E2E in `e2e/`: sign-up/sign-in, upload, chat, widget key + allowlist, widget on allowed and unlisted origins; own CI job. |
| web-design-guidelines | [vercel-labs/agent-skills](https://github.com/vercel-labs/agent-skills) | UI audit: skip link, outline focus rings, ARIA tabs, inline field errors, live-region status, scoped self-injected `widget.css`; found the nav showing while signed out. Checked by `e2e/test_a11y.py` incl. WCAG AA contrast. |
| devops-engineer | [jeffallan/claude-skills](https://github.com/jeffallan/claude-skills) | Two-stage Dockerfile on a digest-pinned base, fixed non-root uid, hardened compose (read-only, `cap_drop: ALL`, limits), CI `docker build` + container smoke test; found a compose healthcheck typo. |
| dependency-doctor | [Shubhamsaboo/awesome-llm-apps](https://github.com/Shubhamsaboo/awesome-llm-apps) | Manifest check (no shadowing, backports, unpinned or duplicate entries; pinned `greenlet`) and `pip-audit --strict` in a weekly + per-push workflow. |
| documentation-and-adrs | [addyosmani/agent-skills](https://github.com/addyosmani/agent-skills) | Five ADRs in `docs/adr/` and `tests/test_docs.py`, which fails when the index or the constants they quote drift from the code. |
| ship | [garrytan/gstack](https://github.com/garrytan/gstack) | Release discipline: bump level judged from the diff (minor), one CHANGELOG entry cross-checked against every commit since v1.0.0, tag and GitHub Release for v1.1.0. |

## Design docs

- [Architecture decision records](docs/adr/README.md): retrieval (SQLite
  FTS5 + BM25), extractive answers with a validated LLM step, the widget
  key and visitor token model, observability, and the search analyzer.
  `tests/test_docs.py` fails if the index or the constants they quote
  drift from the code.
- [Retrieval eval audit](docs/evals.md): held-out results with confidence
  intervals, failure categories and what is not measured.
- [OpenAPI contract](docs/api/openapi.json), regenerated by
  `scripts/export_openapi.py` and checked by a test.

## Development

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/ruff check .
.venv/bin/python -m pytest tests/ -q
.venv/bin/python -m pytest tests/ -q --cov   # line + branch coverage, gate in pyproject.toml
```

Dependencies are pinned to exact versions, transitive ones included
(`requirements.txt` for the app, `requirements-dev.txt` adds pytest, ruff
and the test client transport, `requirements-e2e.txt` adds Playwright).
`.github/workflows/audit.yml` runs `pip-audit --strict` over all three on
every push, pull request and weekly; Dependabot proposes updates for pip,
GitHub Actions and the Docker base image. Last audit (2026-12-19): no known
vulnerabilities, no accepted exceptions.
CI runs ruff and pytest on Python 3.11 and 3.12 for every push and pull
request.

Each test gets its own SQLite file in pytest's `tmp_path` (so tests share
no state), and password hashing runs at a low work factor in tests only
(the production value is pinned by a test); the suite runs in about 15 s.
CI fails below 97% line + branch coverage (`fail_under` in
`pyproject.toml`, set at the measured 97.41%). Tests cover chunking invariants,
auth and rate limits, roles, tenant isolation, FTS5 retrieval (ranking,
stemming, index sync on delete, migration of old databases), the widget key
(scope, rotation, CORS preflight and origin checks, rate limits, visitor
tokens), the LLM step with fake providers (no network) including
prompt-injection cases, request IDs, JSON logs (no secrets or bodies) and
`/metrics`, the retrieval eval set, analytics,
and the frontend (served pages, no-`innerHTML` XSS guard, `node --check` on
every JS file, a full register → chat journey).

**Browser end-to-end tests** (`e2e/`, Playwright with headless Chromium)
run the real app under uvicorn on a free local port with a throwaway
database, plus a second local origin that plays the customer's website.
`e2e/test_e2e.py` creates a workspace and signs in through the UI, upload a document in
Admin, ask in Chat and check the citation, create a widget key and
allowlist the website origin, then use the widget on that website: a cited
answer, a follow-up handoff, `Escape` closing the panel with focus back on
the launcher, and the conversation showing up in Admin. A website that is
not on the allowlist is refused. CI runs them in their own job.

```bash
.venv/bin/pip install -r requirements-e2e.txt
.venv/bin/python -m playwright install chromium   # add --with-deps on a fresh Linux box
.venv/bin/python -m pytest e2e/ -q
```

See [CHANGELOG.md](CHANGELOG.md) for changes between versions.
