"""AI Support Copilot — FastAPI application.

Endpoints
---------
- ``GET /health``
- ``GET /metrics`` — Prometheus text format (optional bearer token)
- ``POST /auth/register`` — creates a tenant + its owner user
- ``POST /auth/login`` — JWT bearer <redacted>
- ``GET /auth/me`` — current user + tenant
- ``GET /tenants/me`` — current tenant
- ``GET/POST /users``, ``DELETE /users/{id}`` — manage a tenant's admins
  and agents (owner/admin only)
- ``GET/POST/DELETE /widget-key``, ``PUT /widget-key/origins`` — the
  tenant's public widget key and its CORS origin allowlist (owner/admin)
- ``POST /documents`` — ingest a text/markdown document (chunked on write)
- ``GET /documents`` — paginated list, own tenant only
- ``GET /documents/{id}`` — document with its chunks
- ``DELETE /documents/{id}`` — delete document + chunks
- ``POST /chat`` — ask a question (Bearer JWT or public ``X-Widget-Key``);
  FTS5/BM25 retrieval over the tenant's chunks, extractive (or optional
  citation-checked LLM) answer with citations, needs_human handoff flag
- ``GET /conversations`` — paginated list of stored conversations
- ``GET /conversations/{id}`` — conversation with its messages
- ``DELETE /conversations/{id}`` — delete a conversation + its messages
- ``GET /analytics/summary`` — per-tenant usage analytics:
  question counts, handoff rate, daily series, top cited documents,
  recent questions that needed a human
- ``GET /`` — web app shell: auth, chat UI, admin pages
- ``GET /widget`` — embeddable chat widget demo page
- ``GET /static/*`` — the frontend's CSS/JS assets

Tenant isolation: the tenant id always comes from the JWT (or the widget
key), never from the request body or URL. Every document/chunk query is
filtered by it, and cross-tenant access returns 404 (never revealing that
the resource exists elsewhere).
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import sqlite3
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles

from . import __version__, config, errors, llm, observability, ratelimit, widget
from .analytics import DEFAULT_DAYS, MAX_DAYS, compute_summary
from .chunking import chunk_text
from .database import DEFAULT_DB_PATH, connect
from .retrieval import (
    FALLBACK_ANSWER,
    compose_answer,
    insert_chunks,
    search_chunks,
)
from .schemas import (
    AnalyticsSummary,
    ChatIn,
    ChatOut,
    ChunkOut,
    CitationOut,
    ConversationDetail,
    ConversationOut,
    DocumentCreate,
    DocumentDetail,
    DocumentOut,
    ErrorOut,
    LoginIn,
    MessageOut,
    PagedConversations,
    PagedDocuments,
    RegisterIn,
    TenantOut,
    TokenOut,
    UserCreate,
    UserOut,
    UserSummary,
    WidgetKeyCreated,
    WidgetKeyIn,
    WidgetKeyInfo,
    WidgetOriginsIn,
)
from .security import (
    AuthError,
    burn_password_check,
    create_token,
    decode_token,
    hash_password,
    slugify,
    verify_password,
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    observability.configure_logging()
    # Refuse to start with the dev-only JWT secret outside COPILOT_ENV=dev.
    config.validate_settings()
    llm.get_provider()  # fail fast on a misconfigured COPILOT_LLM_PROVIDER
    yield


API_DESCRIPTION = """Multi-tenant support API: each tenant's documents are chunked and indexed
(SQLite FTS5 + BM25), and `POST /chat` answers from them with citations, or
hands the question off to a human.

**Auth.** Staff sign in with `POST /auth/login` and send
`Authorization: Bearer <token>`. The embeddable widget sends the tenant's
public `X-Widget-Key`, which can only call `POST /chat`.

**Errors.** Every error has the same body: FastAPI's `detail` plus an
`error` object with a stable `code`, a `message` and the `request_id`
(also in the `X-Request-ID` header). Validation errors list each invalid
input in `error.fields`.
"""

OPENAPI_TAGS = [
    {"name": "auth", "description": "Register a tenant, sign in, current user."},
    {"name": "users", "description": "A tenant's admins and agents (owner/admin only)."},
    {"name": "widget", "description": "The public widget key and its allowed origins."},
    {"name": "documents", "description": "The knowledge base: ingest, list, read, delete."},
    {"name": "chat", "description": "Ask a question; cited answer or human handoff."},
    {"name": "conversations", "description": "Stored conversations and their messages."},
    {"name": "analytics", "description": "Per-tenant usage summary (owner/admin only)."},
    {"name": "ops", "description": "Health check."},
]

app = FastAPI(
    title="AI Support Copilot",
    version=__version__,
    description=API_DESCRIPTION,
    openapi_tags=OPENAPI_TAGS,
    lifespan=lifespan,
)
# One error envelope for HTTP, validation and unhandled errors (app/errors.py).
errors.install(app)
# X-Request-ID on every response, one JSON access-log line per request and
# RED metrics per route template (see app/observability.py).
app.add_middleware(observability.ObservabilityMiddleware)
chat_log = logging.getLogger("copilot.chat")
bearer_scheme = HTTPBearer(auto_error=False, description="JWT from POST /auth/login")
widget_key_scheme = APIKeyHeader(
    name="X-Widget-Key",
    auto_error=False,
    description="The tenant's public widget key; only accepted by POST /chat",
)


def _errors(*codes: int) -> dict[int | str, dict]:
    """OpenAPI ``responses`` entries for the error statuses an operation
    can return, all documented with the shared ``ErrorOut`` envelope."""
    text = {
        401: "Missing or invalid credentials",
        403: "Authenticated, but the role or origin is not allowed",
        404: "Not found in the caller's tenant",
        409: "Conflicts with an existing resource",
        422: "Request validation failed",
        429: "Rate limited; see the Retry-After header",
    }
    return {code: {"model": ErrorOut, "description": text[code]} for code in codes}


def _pages(total: int, page_size: int) -> int:
    return (total + page_size - 1) // page_size

STATIC_DIR = Path(__file__).resolve().parent / "static"


@app.get("/", include_in_schema=False)
def frontend_index() -> FileResponse:
    """The web app shell: auth + chat + admin, vanilla JS."""
    return FileResponse(STATIC_DIR / "index.html", media_type="text/html")


@app.get("/widget", include_in_schema=False)
def widget_demo() -> FileResponse:
    """Demo page for the embeddable chat widget."""
    return FileResponse(STATIC_DIR / "widget-demo.html", media_type="text/html")


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def get_db():
    conn = connect(DEFAULT_DB_PATH)
    try:
        yield conn
    finally:
        conn.close()


DbDep = Annotated[sqlite3.Connection, Depends(get_db)]


def _tenant_out(row: sqlite3.Row) -> TenantOut:
    return TenantOut(id=row["id"], name=row["name"], slug=row["slug"])


def current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    db: DbDep,
) -> dict:
    if credentials is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing bearer <redacted>")
    try:
        payload = decode_token(credentials.credentials)
    except AuthError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from exc
    row = db.execute(
        "SELECT id, tenant_id, username, role FROM users WHERE id = ?", (payload["sub"],)
    ).fetchone()
    if row is None or row["tenant_id"] != payload.get("tenant_id"):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "unknown user")
    return dict(row)


UserDep = Annotated[dict, Depends(current_user)]

# Roles: owner (created with the tenant) and admin manage the tenant —
# documents, users, the widget key, conversation deletion and analytics.
# Agents work the queue: they can chat, read documents and conversations.
MANAGER_ROLES = ("owner", "admin")


def require_roles(*roles: str) -> Callable[..., dict]:
    def dependency(user: UserDep) -> dict:
        if user["role"] not in roles:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN, f"requires role: {' or '.join(roles)}"
            )
        return user

    return dependency


ManagerDep = Annotated[dict, Depends(require_roles(*MANAGER_ROLES))]


def client_ip(request: Request) -> str:
    if config.trust_proxy():
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded.strip():
            return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _too_many(retry_after: int, headers: dict | None = None) -> HTTPException:
    return HTTPException(
        status.HTTP_429_TOO_MANY_REQUESTS,
        "too many requests, try again later",
        headers={"Retry-After": str(retry_after), **(headers or {})},
    )


def _document_or_404(db: sqlite3.Connection, doc_id: int, tenant_id: int) -> dict:
    row = db.execute(
        "SELECT * FROM documents WHERE id = ? AND tenant_id = ?", (doc_id, tenant_id)
    ).fetchone()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found")
    return dict(row)


@app.get("/health", tags=["ops"], summary="Liveness check")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/metrics", include_in_schema=False)
def metrics(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> PlainTextResponse:
    """Prometheus text format: request count/latency per route template,
    chat answers per answer_mode, LLM step outcomes. Aggregate counts only
    (no tenant, user or request data). When ``COPILOT_METRICS_TOKEN`` is
    set, a scraper must send it as ``Authorization: Bearer <token>``."""
    expected = os.environ.get("COPILOT_METRICS_TOKEN", "")
    if expected and (
        credentials is None or not hmac.compare_digest(credentials.credentials, expected)
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "metrics token required")
    return PlainTextResponse(
        observability.render_metrics(), media_type="text/plain; version=0.0.4; charset=utf-8"
    )


@app.post(
    "/auth/register",
    response_model=UserOut,
    status_code=status.HTTP_201_CREATED,
    tags=["auth"],
    summary="Create a tenant and its owner",
    responses=_errors(409, 422, 429),
)
def register(data: RegisterIn, request: Request, db: DbDep) -> UserOut:
    wait = ratelimit.register_attempts.hit(client_ip(request))
    if wait:
        raise _too_many(wait)
    slug = slugify(data.tenant_name)
    base_slug, n = slug, 1
    while db.execute("SELECT 1 FROM tenants WHERE slug = ?", (slug,)).fetchone():
        n += 1
        slug = f"{base_slug}-{n}"
    try:
        cur = db.execute(
            "INSERT INTO tenants (name, slug) VALUES (?, ?)", (data.tenant_name, slug)
        )
        tenant_id = cur.lastrowid
        cur = db.execute(
            "INSERT INTO users (tenant_id, username, password_hash, role)"
            " VALUES (?, ?, ?, 'owner')",
            (tenant_id, data.username, hash_password(data.password)),
        )
        db.commit()
    except sqlite3.IntegrityError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "username already taken") from exc
    tenant = db.execute("SELECT * FROM tenants WHERE id = ?", (tenant_id,)).fetchone()
    return UserOut(
        id=cur.lastrowid, username=data.username, role="owner", tenant=_tenant_out(tenant)
    )


@app.post(
    "/auth/login",
    response_model=TokenOut,
    tags=["auth"],
    summary="Sign in and get a bearer token",
    responses=_errors(401, 422, 429),
)
def login(data: LoginIn, request: Request, db: DbDep) -> TokenOut:
    # Throttle failed attempts per client IP + username, and per IP overall.
    # Checked before the password so a locked-out caller learns nothing.
    ip = client_ip(request)
    account_key = f"{ip}|{data.username.lower()}"
    wait = max(
        ratelimit.login_failures.retry_after(account_key),
        ratelimit.login_failures_ip.retry_after(ip),
    )
    if wait:
        raise _too_many(wait)
    row = db.execute(
        "SELECT id, tenant_id, username, role, password_hash FROM users WHERE username = ?",
        (data.username,),
    ).fetchone()
    if row is None:
        burn_password_check(data.password)  # equalise timing with the wrong-password path
    if row is None or not verify_password(data.password, row["password_hash"]):
        ratelimit.login_failures.hit(account_key)
        ratelimit.login_failures_ip.hit(ip)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid credentials")
    ratelimit.login_failures.reset(account_key)
    return TokenOut(
        access_token=create_token(row["id"], row["username"], row["tenant_id"], row["role"])
    )


@app.get(
    "/auth/me", response_model=UserOut, tags=["auth"], summary="Current user",
    responses=_errors(401),
)
def me(user: UserDep, db: DbDep) -> UserOut:
    tenant = db.execute("SELECT * FROM tenants WHERE id = ?", (user["tenant_id"],)).fetchone()
    return UserOut(
        id=user["id"], username=user["username"], role=user["role"], tenant=_tenant_out(tenant)
    )


@app.get(
    "/tenants/me", response_model=TenantOut, tags=["auth"], summary="Current tenant",
    responses=_errors(401),
)
def my_tenant(user: UserDep, db: DbDep) -> TenantOut:
    tenant = db.execute("SELECT * FROM tenants WHERE id = ?", (user["tenant_id"],)).fetchone()
    return _tenant_out(tenant)


# ---------------------------------------------------------------------------
# Users of a tenant: managers add admins/agents (owner only for admins).
# ---------------------------------------------------------------------------


def _user_summary(row: sqlite3.Row) -> UserSummary:
    return UserSummary(
        id=row["id"], username=row["username"], role=row["role"], created_at=row["created_at"]
    )


@app.get(
    "/users", response_model=list[UserSummary], tags=["users"], summary="List users",
    responses=_errors(401, 403),
)
def list_users(user: ManagerDep, db: DbDep) -> list[UserSummary]:
    rows = db.execute(
        "SELECT id, username, role, created_at FROM users WHERE tenant_id = ? ORDER BY id",
        (user["tenant_id"],),
    ).fetchall()
    return [_user_summary(r) for r in rows]


@app.post(
    "/users",
    response_model=UserSummary,
    status_code=status.HTTP_201_CREATED,
    tags=["users"],
    summary="Add an admin or agent",
    responses=_errors(401, 403, 409, 422),
)
def create_user(data: UserCreate, user: ManagerDep, db: DbDep) -> UserSummary:
    if data.role == "admin" and user["role"] != "owner":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "only the owner can add admins")
    try:
        cur = db.execute(
            "INSERT INTO users (tenant_id, username, password_hash, role) VALUES (?, ?, ?, ?)",
            (user["tenant_id"], data.username, hash_password(data.password), data.role),
        )
        db.commit()
    except sqlite3.IntegrityError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "username already taken") from exc
    row = db.execute(
        "SELECT id, username, role, created_at FROM users WHERE id = ?", (cur.lastrowid,)
    ).fetchone()
    return _user_summary(row)


@app.delete(
    "/users/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["users"],
    summary="Remove an admin or agent",
    responses=_errors(401, 403, 404, 422),
)
def delete_user(user_id: int, user: ManagerDep, db: DbDep) -> None:
    row = db.execute(
        "SELECT id, role FROM users WHERE id = ? AND tenant_id = ?", (user_id, user["tenant_id"])
    ).fetchone()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "user not found")
    if row["role"] == "owner" or row["id"] == user["id"]:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "cannot delete the owner or yourself")
    if row["role"] == "admin" and user["role"] != "owner":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "only the owner can remove admins")
    db.execute("DELETE FROM users WHERE id = ?", (user_id,))
    db.commit()


# ---------------------------------------------------------------------------
# Public widget key + origin allowlist (managers only). The key is shown
# once on create/rotate; only its SHA-256 hash is stored.
# ---------------------------------------------------------------------------


def _widget_info(db: sqlite3.Connection, tenant_id: int) -> WidgetKeyInfo:
    row = db.execute(
        "SELECT key_prefix, created_at FROM widget_keys WHERE tenant_id = ?", (tenant_id,)
    ).fetchone()
    return WidgetKeyInfo(
        configured=row is not None,
        key_prefix=row["key_prefix"] if row else None,
        created_at=row["created_at"] if row else None,
        allowed_origins=widget.allowed_origins(db, tenant_id),
    )


def _set_origins_or_422(db: sqlite3.Connection, tenant_id: int, origins: list[str]) -> None:
    try:
        widget.set_origins(db, tenant_id, origins)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from exc


@app.get(
    "/widget-key", response_model=WidgetKeyInfo, tags=["widget"],
    summary="Widget key status and allowed origins", responses=_errors(401, 403),
)
def get_widget_key(user: ManagerDep, db: DbDep) -> WidgetKeyInfo:
    return _widget_info(db, user["tenant_id"])


@app.post(
    "/widget-key",
    response_model=WidgetKeyCreated,
    status_code=status.HTTP_201_CREATED,
    tags=["widget"],
    summary="Create or rotate the widget key",
    responses=_errors(401, 403, 422),
)
def create_widget_key(
    user: ManagerDep, db: DbDep, data: WidgetKeyIn | None = None
) -> WidgetKeyCreated:
    """Create the tenant's widget key, or rotate it: the old key stops
    working immediately. Optionally sets the origin allowlist too."""
    key = widget.new_key()
    db.execute("DELETE FROM widget_keys WHERE tenant_id = ?", (user["tenant_id"],))
    db.execute(
        "INSERT INTO widget_keys (tenant_id, key_hash, key_prefix) VALUES (?, ?, ?)",
        (user["tenant_id"], widget.hash_key(key), widget.display_prefix(key)),
    )
    if data is not None and data.allowed_origins is not None:
        _set_origins_or_422(db, user["tenant_id"], data.allowed_origins)
    db.commit()
    return WidgetKeyCreated(key=key, **_widget_info(db, user["tenant_id"]).model_dump())


@app.put(
    "/widget-key/origins", response_model=WidgetKeyInfo, tags=["widget"],
    summary="Replace the allowed origins", responses=_errors(401, 403, 422),
)
def set_widget_origins(data: WidgetOriginsIn, user: ManagerDep, db: DbDep) -> WidgetKeyInfo:
    _set_origins_or_422(db, user["tenant_id"], data.allowed_origins)
    db.commit()
    return _widget_info(db, user["tenant_id"])


@app.delete(
    "/widget-key", status_code=status.HTTP_204_NO_CONTENT, tags=["widget"],
    summary="Revoke the widget key", responses=_errors(401, 403),
)
def revoke_widget_key(user: ManagerDep, db: DbDep) -> None:
    db.execute("DELETE FROM widget_keys WHERE tenant_id = ?", (user["tenant_id"],))
    db.commit()


@app.post(
    "/documents",
    response_model=DocumentDetail,
    status_code=status.HTTP_201_CREATED,
    tags=["documents"],
    summary="Ingest a text or Markdown document",
    responses=_errors(401, 403, 422),
)
def create_document(
    data: DocumentCreate, user: ManagerDep, db: DbDep, response: Response
) -> DocumentDetail:
    chunks = chunk_text(data.content)
    cur = db.execute(
        "INSERT INTO documents (tenant_id, title, source, content, char_count, chunk_count)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (user["tenant_id"], data.title, data.source, data.content, len(data.content), len(chunks)),
    )
    doc_id = cur.lastrowid
    insert_chunks(db, doc_id, user["tenant_id"], chunks)
    db.commit()
    response.headers["Location"] = f"/documents/{doc_id}"
    return DocumentDetail(
        id=doc_id,
        title=data.title,
        source=data.source,
        char_count=len(data.content),
        chunk_count=len(chunks),
        created_at=db.execute(
            "SELECT created_at FROM documents WHERE id = ?", (doc_id,)
        ).fetchone()["created_at"],
        chunks=[
            ChunkOut(
                index=c.index,
                text=c.text,
                heading=c.heading,
                char_start=c.char_start,
                char_end=c.char_end,
                word_count=c.word_count,
            )
            for c in chunks
        ],
    )


@app.get(
    "/documents", response_model=PagedDocuments, tags=["documents"],
    summary="List documents (paginated)", responses=_errors(401, 422),
)
def list_documents(
    user: UserDep,
    db: DbDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> PagedDocuments:
    total = db.execute(
        "SELECT COUNT(*) FROM documents WHERE tenant_id = ?", (user["tenant_id"],)
    ).fetchone()[0]
    rows = db.execute(
        "SELECT * FROM documents WHERE tenant_id = ? ORDER BY id DESC LIMIT ? OFFSET ?",
        (user["tenant_id"], page_size, (page - 1) * page_size),
    ).fetchall()
    return PagedDocuments(
        items=[
            DocumentOut(
                id=r["id"],
                title=r["title"],
                source=r["source"],
                char_count=r["char_count"],
                chunk_count=r["chunk_count"],
                created_at=r["created_at"],
            )
            for r in rows
        ],
        total=total,
        page=page,
        page_size=page_size,
        pages=_pages(total, page_size),
    )


@app.get(
    "/documents/{doc_id}", response_model=DocumentDetail, tags=["documents"],
    summary="A document with its chunks", responses=_errors(401, 404, 422),
)
def get_document(doc_id: int, user: UserDep, db: DbDep) -> DocumentDetail:
    doc = _document_or_404(db, doc_id, user["tenant_id"])
    rows = db.execute(
        "SELECT * FROM chunks WHERE document_id = ? AND tenant_id = ? ORDER BY idx",
        (doc_id, user["tenant_id"]),
    ).fetchall()
    return DocumentDetail(
        **{k: doc[k] for k in ("id", "title", "source", "char_count", "chunk_count", "created_at")},
        chunks=[
            ChunkOut(
                index=r["idx"],
                text=r["text"],
                heading=r["heading"],
                char_start=r["char_start"],
                char_end=r["char_end"],
                word_count=r["word_count"],
            )
            for r in rows
        ],
    )


@app.delete(
    "/documents/{doc_id}", status_code=status.HTTP_204_NO_CONTENT, tags=["documents"],
    summary="Delete a document and its chunks", responses=_errors(401, 403, 404, 422),
)
def delete_document(doc_id: int, user: ManagerDep, db: DbDep) -> None:
    _document_or_404(db, doc_id, user["tenant_id"])
    db.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
    db.commit()


# ---------------------------------------------------------------------------
# Chat: FTS5/BM25 retrieval over the tenant's chunks, extractive answer
# (or optional citation-checked LLM answer) with per-chunk citations,
# needs_human handoff flag, and conversation storage — all tenant-scoped.
# ---------------------------------------------------------------------------


def _conversation_or_404(db: sqlite3.Connection, conv_id: int, tenant_id: int) -> dict:
    row = db.execute(
        "SELECT * FROM conversations WHERE id = ? AND tenant_id = ?",
        (conv_id, tenant_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conversation not found")
    return dict(row)


def _conversation_title(question: str) -> str:
    title = " ".join(question.split())
    if len(title) <= 60:
        return title
    cut = title[:60].rsplit(" ", 1)[0]
    return (cut or title[:60]) + "…"


def _store_message(
    db: sqlite3.Connection,
    conversation_id: int,
    tenant_id: int,
    role: str,
    content: str,
    needs_human: bool = False,
    citations: list[dict] | None = None,
) -> None:
    """Store one message. Assistant replies may carry their citations:
    a compact JSON list of ``{document_id, document_title, score}`` so
    analytics can rank the documents that answer questions.
    Handoff replies store an empty list."""
    db.execute(
        "INSERT INTO messages (conversation_id, tenant_id, role, content,"
        " needs_human, citations) VALUES (?, ?, ?, ?, ?, ?)",
        (
            conversation_id,
            tenant_id,
            role,
            content,
            1 if needs_human else 0,
            json.dumps(citations or []),
        ),
    )


def chat_principal(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    db: DbDep,
    x_widget_key: Annotated[str | None, Depends(widget_key_scheme)],
) -> dict:
    """Who is asking: a signed-in user (Bearer JWT) or a website visitor
    using the tenant's public widget key (``X-Widget-Key``).

    Widget requests from a browser must come from an origin on the
    tenant's allowlist (or from this app's own pages), and are rate
    limited per key + client IP and per key overall.
    """
    if credentials is not None:
        user = current_user(credentials, db)
        return {
            "tenant_id": user["tenant_id"],
            "user_id": user["id"],
            "channel": "app",
            "cors": {},
        }
    if not x_widget_key:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing bearer token or widget key")
    tenant_id = widget.tenant_for_key(db, x_widget_key)
    if tenant_id is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid widget key")
    cors: dict[str, str] = {}
    origin = request.headers.get("origin")
    if origin:
        host = request.headers.get("host")
        if not widget.origin_allowed_for_tenant(db, tenant_id, origin, host):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "origin not allowed for this widget key")
        cors = widget.cors_headers(origin)
    key_hash = widget.hash_key(x_widget_key)
    wait = ratelimit.widget_chat.hit(f"{key_hash}|{client_ip(request)}")
    if not wait:
        wait = ratelimit.widget_chat_key.hit(key_hash)
    if wait:
        raise _too_many(wait, headers=cors)
    return {"tenant_id": tenant_id, "user_id": None, "channel": "widget", "cors": cors}


PrincipalDep = Annotated[dict, Depends(chat_principal)]


@app.options("/chat", include_in_schema=False)
def chat_preflight(request: Request, db: DbDep) -> Response:
    """CORS preflight for the embeddable widget. Only POST with the
    ``Content-Type`` and ``X-Widget-Key`` headers is allowed, and only from
    an allowlisted origin. (An ``Authorization`` header is never allowed
    cross-origin, so a user's JWT cannot be used from another site.)"""
    origin = request.headers.get("origin")
    method = request.headers.get("access-control-request-method", "")
    requested = {
        h.strip().lower()
        for h in request.headers.get("access-control-request-headers", "").split(",")
        if h.strip()
    }
    if (
        not origin
        or method.upper() != widget.ALLOWED_METHODS
        or not requested <= widget.ALLOWED_HEADERS
        or not widget.origin_allowed_for_any_tenant(db, origin, request.headers.get("host"))
    ):
        return Response(status_code=status.HTTP_403_FORBIDDEN, headers={"Vary": "Origin"})
    return Response(
        status_code=status.HTTP_204_NO_CONTENT,
        headers={
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Methods": widget.ALLOWED_METHODS,
            "Access-Control-Allow-Headers": "Content-Type, X-Widget-Key",
            "Access-Control-Max-Age": "600",
            "Vary": "Origin",
        },
    )


@app.post(
    "/chat",
    response_model=ChatOut,
    tags=["chat"],
    summary="Ask a question",
    description="Retrieves from the caller's tenant only and answers with citations,"
    " or sets `needs_human` when nothing in the knowledge base clears the relevance"
    " floor. Accepts a bearer token or the public `X-Widget-Key`.",
    responses=_errors(401, 403, 404, 422, 429),
)
def chat(data: ChatIn, principal: PrincipalDep, response: Response, db: DbDep) -> ChatOut:
    tenant_id = principal["tenant_id"]
    for name, value in principal["cors"].items():
        response.headers[name] = value

    # Resolve (or create) the conversation first: the user's question is
    # stored even when retrieval finds nothing, so handoffs are never lost.
    visitor_token: str | None = None
    if data.conversation_id is not None:
        conv = _conversation_or_404(db, data.conversation_id, tenant_id)
        # A widget visitor may only continue a widget conversation they
        # started: ids are sequential, so the visitor token is required.
        # Every mismatch is the same 404, so ids cannot be probed.
        if principal["channel"] == "widget" and (
            conv["channel"] != "widget"
            or not widget.visitor_token_matches(data.visitor_token, conv["visitor_token_hash"])
        ):
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, "conversation not found", headers=principal["cors"]
            )
        conversation_id = conv["id"]
    else:
        token_hash = None
        if principal["channel"] == "widget":
            visitor_token = widget.new_visitor_token()
            token_hash = widget.hash_key(visitor_token)
        cur = db.execute(
            "INSERT INTO conversations (tenant_id, user_id, title, channel, visitor_token_hash)"
            " VALUES (?, ?, ?, ?, ?)",
            (
                tenant_id,
                principal["user_id"],
                _conversation_title(data.question),
                principal["channel"],
                token_hash,
            ),
        )
        conversation_id = cur.lastrowid
    _store_message(db, conversation_id, tenant_id, "user", data.question)

    # Retrieval runs over this tenant's chunks only: the FTS5 search joins
    # back to chunks and filters on tenant_id (the isolation boundary, see
    # database.py), so another tenant's documents can never be cited.
    hits = search_chunks(db, tenant_id, data.question, top_k=data.top_k)

    answer_mode = "extractive"
    if hits:
        answer, citations = compose_answer(data.question, hits)
        # Optional grounded LLM step: only the retrieved chunks are sent, and
        # a reply whose citations don't check out keeps the extractive answer.
        provider = llm.get_provider()
        if provider is not None:
            generated = llm.grounded_answer(data.question, hits, provider)
            if generated is not None:
                answer, citations = generated
                answer_mode = "generated"
        needs_human = False
        top_score = hits[0].score
    else:
        answer, citations = FALLBACK_ANSWER, []
        needs_human = True
        top_score = 0.0
    # Metrics/log name for how the question was answered.
    if needs_human:
        metric_mode = "handoff"
    else:
        metric_mode = "llm" if answer_mode == "generated" else "extractive"
    observability.record_answer(metric_mode, principal["channel"])
    observability.log_event(
        chat_log,
        logging.INFO,
        "chat_answered",
        tenant_id=tenant_id,
        channel=principal["channel"],
        answer_mode=metric_mode,
        hits=len(hits),
        top_score=round(top_score, 4),
        needs_human=needs_human,
    )
    _store_message(
        db,
        conversation_id,
        tenant_id,
        "assistant",
        answer,
        needs_human,
        citations=[
            {
                "document_id": c["document_id"],
                "document_title": c["document_title"],
                "score": c["score"],
            }
            for c in citations
        ],
    )
    db.commit()
    return ChatOut(
        conversation_id=conversation_id,
        answer=answer,
        citations=[CitationOut(**c) for c in citations],
        needs_human=needs_human,
        top_score=top_score,
        answer_mode=answer_mode,
        visitor_token=visitor_token,
    )


@app.get(
    "/conversations", response_model=PagedConversations, tags=["conversations"],
    summary="List conversations (paginated)", responses=_errors(401, 422),
)
def list_conversations(
    user: UserDep,
    db: DbDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> PagedConversations:
    total = db.execute(
        "SELECT COUNT(*) FROM conversations WHERE tenant_id = ?", (user["tenant_id"],)
    ).fetchone()[0]
    rows = db.execute(
        "SELECT c.*, (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id)"
        " AS message_count FROM conversations c WHERE c.tenant_id = ?"
        " ORDER BY c.id DESC LIMIT ? OFFSET ?",
        (user["tenant_id"], page_size, (page - 1) * page_size),
    ).fetchall()
    return PagedConversations(
        items=[
            ConversationOut(
                id=r["id"],
                title=r["title"],
                message_count=r["message_count"],
                created_at=r["created_at"],
                channel=r["channel"],
            )
            for r in rows
        ],
        total=total,
        page=page,
        page_size=page_size,
        pages=_pages(total, page_size),
    )


@app.get(
    "/conversations/{conv_id}", response_model=ConversationDetail, tags=["conversations"],
    summary="A conversation with its messages", responses=_errors(401, 404, 422),
)
def get_conversation(conv_id: int, user: UserDep, db: DbDep) -> ConversationDetail:
    conv = _conversation_or_404(db, conv_id, user["tenant_id"])
    rows = db.execute(
        "SELECT * FROM messages WHERE conversation_id = ? AND tenant_id = ? ORDER BY id",
        (conv_id, user["tenant_id"]),
    ).fetchall()
    return ConversationDetail(
        id=conv["id"],
        title=conv["title"],
        message_count=len(rows),
        created_at=conv["created_at"],
        channel=conv["channel"],
        messages=[
            MessageOut(
                id=r["id"],
                role=r["role"],
                content=r["content"],
                needs_human=bool(r["needs_human"]),
                created_at=r["created_at"],
            )
            for r in rows
        ],
    )


@app.delete(
    "/conversations/{conv_id}", status_code=status.HTTP_204_NO_CONTENT,
    tags=["conversations"], summary="Delete a conversation",
    responses=_errors(401, 403, 404, 422),
)
def delete_conversation(conv_id: int, user: ManagerDep, db: DbDep) -> None:
    _conversation_or_404(db, conv_id, user["tenant_id"])
    db.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
    db.commit()


# ---------------------------------------------------------------------------
# Analytics: per-tenant usage summary, computed from the stored
# messages and their citations. Tenant-scoped by the JWT, like everything
# else; another tenant's numbers are never visible.
# ---------------------------------------------------------------------------


@app.get(
    "/analytics/summary", response_model=AnalyticsSummary, tags=["analytics"],
    summary="Usage summary for the last N days", responses=_errors(401, 403, 422),
)
def analytics_summary(
    user: ManagerDep,
    db: DbDep,
    days: Annotated[int, Query(ge=1, le=MAX_DAYS)] = DEFAULT_DAYS,
) -> AnalyticsSummary:
    return AnalyticsSummary(**compute_summary(db, user["tenant_id"], days))
