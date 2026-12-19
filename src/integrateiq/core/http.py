from time import perf_counter
from uuid import uuid4

import structlog
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException
from starlette.middleware.base import RequestResponseEndpoint

from integrateiq.infrastructure import telemetry

log = structlog.wrap_logger(
    None,
    processors=[
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.add_log_level,
        structlog.processors.JSONRenderer(),
    ],
)

ERROR_CODES = {
    401: "authentication_required",
    403: "permission_denied",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "payload_too_large",
    415: "unsupported_media_type",
    422: "validation_error",
    429: "rate_limited",
    503: "unavailable",
}


def install_http_handlers(app: FastAPI) -> None:
    @app.middleware("http")
    async def log_request(
        request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        correlation_id = uuid4()
        request.state.correlation_id = correlation_id
        started = perf_counter()
        status = 500
        try:
            with telemetry.span("http.request") as span:
                span.set_attribute("correlation.id", str(correlation_id))
                response = await call_next(request)
                span.set_attribute("http.response.status_code", response.status_code)
                span.set_attribute(
                    "http.route",
                    getattr(request.scope.get("route"), "path", "unmatched"),
                )
            status = response.status_code
            response.headers["X-Correlation-ID"] = str(correlation_id)
            return response
        finally:
            # Never log raw URLs, headers, payloads or submitted identifiers.
            route = request.scope.get("route")
            log.info(
                "http.request",
                method=request.method,
                route=getattr(route, "path", "unmatched"),
                status=status,
                correlation_id=str(correlation_id),
                duration_ms=round((perf_counter() - started) * 1000, 2),
            )

    @app.exception_handler(HTTPException)
    @app.exception_handler(RequestValidationError)
    async def error_response(request: Request, exc: Exception) -> JSONResponse:
        status, message, headers = 422, "Invalid request", None
        if isinstance(exc, HTTPException):
            status, message, headers = exc.status_code, exc.detail, exc.headers
        return JSONResponse(
            status_code=status,
            headers=headers,
            content={
                "code": ERROR_CODES.get(status, "request_error"),
                "message": message,
                "correlation_id": str(request.state.correlation_id),
            },
        )
