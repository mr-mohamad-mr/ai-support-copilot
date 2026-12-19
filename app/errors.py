"""One error envelope for every API error.

Every error response keeps FastAPI's ``detail`` field (a string for HTTP
errors, the list of field errors for validation errors) so existing
clients keep working, and adds a machine-readable ``error`` object::

    {
      "detail": "document not found",
      "error": {
        "code": "not_found",
        "message": "document not found",
        "request_id": "4f1c…"
      }
    }

``code`` is stable and derived from the status code, ``message`` is the
human-readable text, ``request_id`` matches the ``X-Request-ID`` response
header (see ``observability.py``) so a user's report can be found in the
logs. Validation errors also carry ``error.fields``: one ``{field,
message}`` entry per invalid input, with the location as a dotted path
(``body.question``, ``query.page_size``). Unhandled exceptions become a
generic ``500`` with ``code = internal_error``; the exception text is
never returned.
"""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import observability

log = logging.getLogger("copilot.errors")

ERROR_CODES: dict[int, str] = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "payload_too_large",
    422: "validation_error",
    429: "rate_limited",
    500: "internal_error",
    502: "bad_gateway",
    503: "service_unavailable",
}


def error_code(status_code: int) -> str:
    if status_code in ERROR_CODES:
        return ERROR_CODES[status_code]
    return "client_error" if 400 <= status_code < 500 else "server_error"


def error_body(status_code: int, message: str, detail: object | None = None, **extra) -> dict:
    """The JSON body of an error response (see the module docstring)."""
    error: dict[str, object] = {"code": error_code(status_code), "message": message}
    request_id = observability.current_request_id()
    if request_id:
        error["request_id"] = request_id
    error.update(extra)
    return {"detail": message if detail is None else detail, "error": error}


def _field_path(loc: tuple | list) -> str:
    return ".".join(str(part) for part in loc)


async def http_exception_handler(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
    message = exc.detail if isinstance(exc.detail, str) else "request failed"
    detail = exc.detail if exc.detail is not None else message
    return JSONResponse(
        error_body(exc.status_code, message, detail),
        status_code=exc.status_code,
        headers=getattr(exc, "headers", None),
    )


async def validation_exception_handler(
    _request: Request, exc: RequestValidationError
) -> JSONResponse:
    errors = exc.errors()
    fields = [{"field": _field_path(e.get("loc", ())), "message": e.get("msg", "")} for e in errors]
    # ``detail`` stays FastAPI's own list; ``input`` and ``ctx`` are
    # dropped from it so a rejected password or document is never echoed.
    detail = [{k: v for k, v in e.items() if k in ("type", "loc", "msg")} for e in errors]
    return JSONResponse(
        error_body(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "request validation failed",
            detail,
            fields=fields,
        ),
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
    )


async def unhandled_exception_handler(_request: Request, exc: Exception) -> JSONResponse:
    log.error("unhandled_exception", exc_info=exc)
    return JSONResponse(
        error_body(status.HTTP_500_INTERNAL_SERVER_ERROR, "internal server error"),
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )


def install(app: FastAPI) -> None:
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)
