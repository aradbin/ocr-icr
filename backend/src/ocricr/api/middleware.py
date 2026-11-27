"""Per-request context: request ID, security headers, metrics, access log, last-resort errors.

A pure ASGI middleware (not ``BaseHTTPMiddleware``), so the request ID context variable is visible
to routes, dependencies and exception handlers. It also turns unexpected exceptions into a 500
problem itself: Starlette's handler for ``Exception`` runs outside user middleware, where the
request ID and headers would be lost.
"""

from __future__ import annotations

import time
from typing import Final

from prometheus_client import CollectorRegistry, Histogram
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ocricr.api.problems import problem_response
from ocricr.core.audit import client_scope
from ocricr.core.log import get_logger, new_request_id, request_scope
from ocricr.core.safe import SafeStr

log = get_logger(__name__)

SECURITY_HEADERS: Final = {
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
}
"""API responses carry personal data: never cached, never framed, never sniffed. nginx adds HSTS."""
_METHODS: Final = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})


class ApiMetrics:
    def __init__(self, registry: CollectorRegistry) -> None:
        self.duration = Histogram(
            "ocricr_http_request_duration_seconds",
            "API request duration by route template and status.",
            ["method", "route", "status"],
            registry=registry,
            buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 1.0, 2.5, 5.0, 10.0),
        )


def route_template(scope: Scope) -> str:
    """The matched route's template (``/api/v1/documents/:document_id``), never the path."""
    route = scope.get("route")
    app = scope.get("app")
    templates = getattr(getattr(app, "state", None), "route_templates", None)
    if route is None or not isinstance(templates, dict):
        return "unmatched"
    template = templates.get(id(route))
    return template if isinstance(template, str) else "unmatched"


class RequestContext:
    def __init__(self, app: ASGIApp, metrics: ApiMetrics, framework_paths: frozenset[str]) -> None:
        self.app, self.metrics = app, metrics
        self.framework_paths = framework_paths
        """Development-only docs pages, which need scripts and so a looser CSP."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = new_request_id()
        started = time.perf_counter()
        status = 500
        response_started = False
        relaxed = scope.get("path") in self.framework_paths

        async def send_with_headers(message: Message) -> None:
            nonlocal status, response_started
            if message["type"] == "http.response.start":
                status, response_started = message["status"], True
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = request_id
                for name, value in SECURITY_HEADERS.items():
                    if relaxed and name == "Content-Security-Policy":
                        continue
                    if name not in headers:
                        headers[name] = value
            await send(message)

        client = scope.get("client")
        with request_scope(request_id), client_scope(client[0] if client else None):
            try:
                await self.app(scope, receive, send_with_headers)
            except Exception as exc:
                log.error("http.unhandled_error", exc=exc, route=SafeStr(route_template(scope)))
                if response_started:
                    raise
                await problem_response(500, "internal_error")(scope, receive, send_with_headers)
            finally:
                method = scope.get("method", "")
                method = method if method in _METHODS else "OTHER"
                route = route_template(scope)
                seconds = time.perf_counter() - started
                self.metrics.duration.labels(method, route, str(status)).observe(seconds)
                log.info(
                    "http.request",
                    method=SafeStr(method),
                    route=SafeStr(route),
                    status=status,
                    duration_ms=round(seconds * 1000, 1),
                )
