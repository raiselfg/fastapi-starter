from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware

from app.api.csrf import CsrfMiddleware
from app.api.router import api_router, validation_error
from app.api.routers.health import router as health_router
from app.core import config
from app.lifespan import lifespan

settings = config.get_settings()
is_production = settings.app_env == "production"

app = FastAPI(
    lifespan=lifespan,
    exception_handlers={RequestValidationError: validation_error},
    docs_url=None if is_production else "/docs",
    redoc_url=None if is_production else "/redoc",
    openapi_url=None if is_production else "/openapi.json",
)

app.include_router(api_router)
app.include_router(health_router)

# Keep CSRF inside CORS so OPTIONS preflights and allowed-origin responses receive CORS headers.
app.add_middleware(CsrfMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"],
    allow_headers=["Content-Type"],
)