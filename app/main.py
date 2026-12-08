from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware

from app.api.csrf import CsrfMiddleware
from app.api.middleware import RequestIdMiddleware, SecurityHeadersMiddleware
from app.api.router import api_router, validation_error
from app.api.routers.health import router as health_router
from app.core import config
from app.core.logging import configure_logging
from app.lifespan import lifespan

settings = config.get_settings()
is_production = settings.app_env == "production"
configure_logging(settings.log_level, is_production=is_production)

app = FastAPI(
    lifespan=lifespan,
    exception_handlers={RequestValidationError: validation_error},
    docs_url=None if is_production else "/docs",
    redoc_url=None if is_production else "/redoc",
    openapi_url=None if is_production else "/openapi.json",
)

app.include_router(api_router)
app.include_router(health_router)

app.add_middleware(GZipMiddleware, minimum_size=500)
app.add_middleware(CsrfMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"],
    allow_headers=["Content-Type"],
    expose_headers=["X-Request-ID"],
)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(RequestIdMiddleware)
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=settings.allowed_hosts,
)