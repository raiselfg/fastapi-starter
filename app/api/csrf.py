from starlette.datastructures import URL, Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core import config

UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def is_csrf_valid(
    method: str,
    headers: Headers,
    request_origin: str,
    allowed_origins: list[str],
) -> bool:
    if method not in UNSAFE_METHODS:
        return True

    raw_fetch_site = headers.get("sec-fetch-site")
    origin = headers.get("origin")

    if raw_fetch_site is not None:
        sec_fetch_site = raw_fetch_site.strip().lower()
        if sec_fetch_site in {"same-origin", "none"}:
            return origin is None or origin == request_origin or origin in allowed_origins
        if sec_fetch_site == "same-site":
            return origin is not None and (origin == request_origin or origin in allowed_origins)
        return False

    if origin is not None:
        return origin == request_origin or origin in allowed_origins

    return True


class CsrfMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        url = URL(scope=scope)
        request_origin = f"{url.scheme}://{url.netloc}" if url.netloc else ""
        allowed_origins = config.get_settings().allowed_origins

        if not is_csrf_valid(scope["method"], headers, request_origin, allowed_origins):
            response = JSONResponse({"detail": "CSRF check failed"}, status_code=403)
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)
