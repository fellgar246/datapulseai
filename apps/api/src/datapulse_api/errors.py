"""Render every error as `application/problem+json` (RFC 9457).

Each problem carries the stable `code` from the domain error hierarchy, so clients
branch on `code` instead of parsing messages. Unexpected exceptions are logged and
reported as a generic `internal_error` without internal details.
"""

from collections.abc import Mapping
from http import HTTPStatus
from typing import Any

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from datapulse_core.errors import DataPulseError

__all__ = ["PROBLEM_JSON", "install_error_handlers", "internal_error_response", "problem_response"]

PROBLEM_JSON = "application/problem+json"

_HTTP_CODES = {404: "not_found", 405: "method_not_allowed", 401: "unauthorized", 403: "forbidden"}


def problem_response(
    request: Request,
    *,
    status: int,
    code: str,
    detail: str,
    extra: dict[str, Any] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    """Build a problem details response for `request`."""
    body: dict[str, Any] = {
        "type": f"urn:datapulse:problem:{code}",
        "title": HTTPStatus(status).phrase,
        "status": status,
        "detail": detail,
        "instance": request.url.path,
        "code": code,
        **(extra or {}),
    }
    trace_id = structlog.contextvars.get_contextvars().get("trace_id")
    if trace_id is not None:
        body["trace_id"] = trace_id
    return JSONResponse(body, status_code=status, media_type=PROBLEM_JSON, headers=headers)


def internal_error_response(request: Request) -> JSONResponse:
    """The response for an unexpected exception; it never includes the exception text."""
    return problem_response(
        request,
        status=500,
        code="internal_error",
        detail="An unexpected error occurred. The error has been logged.",
    )


async def _domain_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, DataPulseError)
    extra = {"context": exc.context} if exc.context else None
    return problem_response(
        request, status=exc.status, code=exc.code, detail=exc.message, extra=extra
    )


async def _validation_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    errors = [
        {"loc": list(error["loc"]), "msg": error["msg"], "type": error["type"]}
        for error in exc.errors()
    ]
    return problem_response(
        request,
        status=422,
        code="invalid_input",
        detail="The request is not valid.",
        extra={"errors": errors},
    )


async def _http_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    status = exc.status_code
    detail = str(exc.detail) or HTTPStatus(status).phrase
    return problem_response(
        request,
        status=status,
        code=_HTTP_CODES.get(status, "http_error"),
        detail=detail,
        headers=exc.headers,
    )


def install_error_handlers(app: FastAPI) -> None:
    """Register the problem+json handlers on `app`."""
    app.add_exception_handler(DataPulseError, _domain_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(StarletteHTTPException, _http_error)
