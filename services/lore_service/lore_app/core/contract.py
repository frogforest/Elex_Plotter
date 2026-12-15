"""Shared REST conventions. Kept local so each service can run independently."""

import base64
import binascii
import logging
import os
import re
from collections.abc import Awaitable, Callable, Sequence
from contextvars import ContextVar
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Generic, Literal, TypeVar
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import HTMLResponse, JSONResponse, Response
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import ConsoleSpanExporter, SimpleSpanProcessor
from opentelemetry.trace import (
    NonRecordingSpan,
    SpanContext,
    SpanKind,
    Status,
    StatusCode,
    TraceFlags,
    TraceState,
)
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from pydantic import BaseModel, Field, field_serializer, field_validator
from starlette.exceptions import HTTPException

T = TypeVar("T")
F = TypeVar("F")
trace_id: ContextVar[str] = ContextVar("trace_id", default="")
log = logging.getLogger("canon.api")
propagator = TraceContextTextMapPropagator()


def trace_headers() -> dict[str, str]:
    headers: dict[str, str] = {}
    propagator.inject(headers)
    if trace_id.get():
        headers["TraceId"] = trace_id.get()
    return headers


class ErrorCode(StrEnum):
    NOT_FOUND = "NotFoundHttpException"
    VALIDATION = "ValidationError"
    CONFLICT = "Conflict"
    CONFIRMATION = "DependencyRemovalConfirmationRequired"
    STALE_CONFIRMATION = "StaleConfirmation"
    RESOURCE_IN_USE = "ResourceInUse"
    UPSTREAM = "UpstreamServiceError"
    INTERNAL = "InternalServerError"
    BAD_REQUEST = "BadRequest"
    UNAUTHORIZED = "Unauthorized"
    FORBIDDEN = "Forbidden"


class ErrorItem(BaseModel):
    code: ErrorCode
    message: str
    meta: dict[str, object] | None = None


class ErrorResponse(BaseModel):
    data: None = None
    errors: list[ErrorItem]


class DataResponse(BaseModel, Generic[T]):
    data: T


class Timestamped(BaseModel):
    created_at: datetime

    @field_serializer("created_at")
    def utc_timestamp(self, value: datetime) -> datetime:
        return value.replace(tzinfo=value.tzinfo or UTC).astimezone(UTC)


class Pagination(BaseModel):
    type: Literal["offset", "cursor"] = "offset"
    offset: int | None = Field(default=None, ge=0)
    limit: int = Field(default=10, ge=0, le=100)

    @field_validator("limit", mode="before")
    @classmethod
    def cap_limit(cls, value: object) -> object:
        # Unlimited requests are disabled to keep local services responsive.
        if isinstance(value, int) and not isinstance(value, bool):
            return max(0, min(value, 100))
        return value

    cursor: str | None = None


class SearchRequest(BaseModel, Generic[F]):
    filter: F | None = None
    sort: list[str] = Field(default_factory=list)
    pagination: Pagination = Field(default_factory=Pagination)


class OffsetMeta(BaseModel):
    type: Literal["offset"] = "offset"
    offset: int
    limit: int
    total: int


class CursorMeta(BaseModel):
    type: Literal["cursor"] = "cursor"
    cursor: str | None
    limit: int
    next_cursor: str | None
    previous_cursor: str | None


class PageMeta(BaseModel):
    pagination: OffsetMeta | CursorMeta


class Page(BaseModel, Generic[T]):
    data: list[T]
    meta: PageMeta


class ApiError(Exception):
    def __init__(
        self,
        message: str,
        code: ErrorCode = ErrorCode.BAD_REQUEST,
        status: int = 400,
        meta: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.meta = meta


class ResourceNotFoundException(ApiError):
    def __init__(self, resource: str, resource_id: str | int) -> None:
        super().__init__(
            f"{resource} with id '{resource_id}' was not found.", ErrorCode.NOT_FOUND, 404
        )


class ConflictException(ApiError):
    def __init__(self, detail: str, meta: dict[str, object] | None = None) -> None:
        super().__init__(detail, ErrorCode.CONFLICT, 400, meta)


class UpstreamServiceException(ApiError):
    def __init__(self, service: str, detail: str) -> None:
        super().__init__(f"Error communicating with {service}: {detail}", ErrorCode.UPSTREAM, 500)


def _token(anchor: int | None) -> str:
    return base64.urlsafe_b64encode(f"v1:{anchor or 0}".encode()).decode()


def _anchor(token: str) -> int:
    try:
        value = base64.b64decode(token, altchars=b"-_", validate=True).decode()
        if not value.startswith("v1:"):
            raise ValueError
        return int(value[3:])
    except (ValueError, UnicodeError, binascii.Error) as exc:
        raise ApiError("Invalid pagination cursor", ErrorCode.VALIDATION) from exc


def paginate(rows: Sequence[T], p: Pagination, key: Callable[[T], int]) -> Page[T]:
    """Cursor anchors reference a stable resource ID in the requested sort order."""
    if p.type == "offset":
        start = p.offset or 0
        return Page(
            data=list(rows[start : start + p.limit]),
            meta=PageMeta(pagination=OffsetMeta(offset=start, limit=p.limit, total=len(rows))),
        )
    ids = [key(row) for row in rows]
    anchor = _anchor(p.cursor) if p.cursor else 0
    if anchor and anchor not in ids:
        raise ApiError("Cursor no longer matches this search; restart from the first page")
    start = ids.index(anchor) + 1 if anchor else 0
    end = min(start + p.limit, len(rows))
    previous_start = max(0, start - p.limit)
    return Page(
        data=list(rows[start:end]),
        meta=PageMeta(
            pagination=CursorMeta(
                cursor=p.cursor,
                limit=p.limit,
                next_cursor=_token(ids[end - 1]) if p.limit and end < len(rows) and end else None,
                previous_cursor=(
                    _token(ids[previous_start - 1] if previous_start else None)
                    if start and p.limit
                    else None
                ),
            )
        ),
    )


def sort_rows(rows: list[T], fields: list[str], allowed: set[str], default: list[str]) -> list[T]:
    order = list(fields or default)
    if not any(f.lstrip("-") == "id" for f in order):
        order.append("id")
    for field in reversed(order):
        name = field.lstrip("-")
        if name not in allowed:
            raise ApiError(f"Unsupported sort field: {name}")

        def sort_key(item: T, field_name: str = name) -> tuple[bool, Any]:
            return getattr(item, field_name) is None, getattr(item, field_name)

        rows.sort(key=sort_key, reverse=field.startswith("-"))
    return rows


def error_response(
    status: int, code: ErrorCode, message: str, meta: dict[str, object] | None = None
) -> JSONResponse:
    payload = ErrorResponse(errors=[ErrorItem(code=code, message=message, meta=meta)])
    return JSONResponse(
        status_code=status,
        content={
            "data": None,
            "errors": [e.model_dump(mode="json", exclude_none=True) for e in payload.errors],
        },
    )


ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": ErrorResponse, "description": "Invalid request or canon conflict"},
    404: {"model": ErrorResponse, "description": "Resource not found"},
    500: {"model": ErrorResponse, "description": "Internal or upstream failure"},
}


def install_contract(app: FastAPI) -> None:
    # OpenTelemetry implements distributed spans and W3C propagation; TraceId
    # is additionally exposed using the header required by ENSI.
    provider = TracerProvider(resource=Resource.create({"service.name": app.title}))
    if os.getenv("CANON_TRACE_CONSOLE") == "1":
        provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))
    tracer = provider.get_tracer("canon.api")

    @app.middleware("http")
    async def tracing(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        context = propagator.extract(dict(request.headers))
        incoming = request.headers.get("TraceId", "")
        if (
            not trace.get_current_span(context).get_span_context().is_valid
            and re.fullmatch(r"[a-fA-F0-9]{32}", incoming)
            and int(incoming, 16)
        ):
            context = trace.set_span_in_context(
                NonRecordingSpan(
                    SpanContext(
                        trace_id=int(incoming, 16),
                        span_id=int(uuid4().hex[:16], 16) or 1,
                        is_remote=True,
                        trace_flags=TraceFlags(1),
                        trace_state=TraceState(),
                    )
                )
            )
        with tracer.start_as_current_span(
            request.method + " " + request.url.path, context=context, kind=SpanKind.SERVER
        ) as span:
            identifier = format(span.get_span_context().trace_id, "032x")
            token = trace_id.set(identifier)
            try:
                try:
                    response = await call_next(request)
                except Exception:
                    log.exception("Unhandled API error trace=%s", identifier)
                    response = error_response(500, ErrorCode.INTERNAL, "Internal service error")
                span.set_attribute("http.request.method", request.method)
                span.set_attribute("http.response.status_code", response.status_code)
                if response.status_code >= 500:
                    span.set_status(Status(StatusCode.ERROR))
                response.headers["TraceId"] = identifier
                log.info(
                    "%s %s %s trace=%s",
                    request.method,
                    request.url.path,
                    response.status_code,
                    identifier,
                )
                return response
            finally:
                trace_id.reset(token)

    @app.exception_handler(ApiError)
    async def domain_error(_request: Request, exc: ApiError) -> JSONResponse:
        return error_response(exc.status, exc.code, str(exc), exc.meta)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        fields = [{"loc": list(e["loc"]), "message": e["msg"]} for e in exc.errors()]
        return error_response(
            400, ErrorCode.VALIDATION, "Request validation failed", {"fields": fields}
        )

    @app.exception_handler(HTTPException)
    async def http_error(_request: Request, exc: HTTPException) -> JSONResponse:
        status = exc.status_code if exc.status_code in (400, 401, 403, 404, 500) else 400
        code = {
            401: ErrorCode.UNAUTHORIZED,
            403: ErrorCode.FORBIDDEN,
            404: ErrorCode.NOT_FOUND,
            500: ErrorCode.INTERNAL,
        }.get(status, ErrorCode.BAD_REQUEST)
        return error_response(status, code, str(exc.detail))

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception) -> JSONResponse:
        log.exception("Unexpected error on %s", request.url.path, exc_info=exc)
        result = error_response(500, ErrorCode.INTERNAL, "Internal service error")
        result.headers["TraceId"] = request.headers.get("TraceId", "") or uuid4().hex
        return result

    # FastAPI emits JSON Schema 2020-12; convert the nullable/const forms used by
    # our DTOs to OpenAPI 3.0 schemas and document the actual validation status.
    def openapi() -> dict:  # type: ignore[type-arg]
        if app.openapi_schema:
            return app.openapi_schema
        schema = get_openapi(
            title=app.title,
            version=app.version,
            description=app.description,
            routes=app.routes,
            openapi_version="3.0.3",
        )

        def convert(node: object) -> None:
            if isinstance(node, dict):
                if "const" in node:
                    node["enum"] = [node.pop("const")]
                if node.get("type") == "null":
                    node["type"] = "object"
                    node["nullable"] = True
                    node["enum"] = [None]
                if isinstance(node.get("anyOf"), list):
                    branches = node["anyOf"]
                    nonnull = [b for b in branches if b.get("type") != "null"]
                    if len(nonnull) != len(branches):
                        node.pop("anyOf")
                        node["nullable"] = True
                        if len(nonnull) == 1:
                            branch = nonnull[0]
                            if "$ref" in branch:
                                node["allOf"] = [branch]
                            else:
                                node.update(branch)
                        elif nonnull:
                            node["anyOf"] = nonnull
                for exclusive, inclusive in (
                    ("exclusiveMinimum", "minimum"),
                    ("exclusiveMaximum", "maximum"),
                ):
                    if isinstance(node.get(exclusive), int | float) and not isinstance(
                        node[exclusive], bool
                    ):
                        node[inclusive] = node[exclusive]
                        node[exclusive] = True
                for value in list(node.values()):
                    convert(value)
            elif isinstance(node, list):
                for value in node:
                    convert(value)

        convert(schema)
        for paths in schema.get("paths", {}).values():
            for operation in paths.values():
                if isinstance(operation, dict):
                    responses = operation.get("responses", {})
                    responses.pop("422", None)
                    operation.setdefault("parameters", []).append(
                        {
                            "name": "TraceId",
                            "in": "header",
                            "required": False,
                            "schema": {"type": "string", "pattern": "^[a-fA-F0-9]{32}$"},
                            "description": "Optional propagated trace identifier",
                        }
                    )
                    for response in responses.values():
                        response.setdefault("headers", {})["TraceId"] = {
                            "schema": {"type": "string"},
                            "description": "Distributed trace identifier",
                        }
        app.openapi_schema = schema
        return schema

    app.openapi = openapi  # type: ignore[method-assign]

    @app.get("/reference", include_in_schema=False)
    async def reference() -> HTMLResponse:
        return HTMLResponse(
            """<!doctype html><html><head><meta charset="utf-8">
<title>API reference</title><link rel="stylesheet" href="https://unpkg.com/@stoplight/elements/styles.min.css">
<script src="https://unpkg.com/@stoplight/elements/web-components.min.js"></script></head>
<body><elements-api apiDescriptionUrl="/openapi.json" router="hash" layout="sidebar"></elements-api></body></html>"""
        )
