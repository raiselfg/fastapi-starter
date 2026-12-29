from unittest.mock import patch

import pytest

from tests.fakes import make_settings

# app.main reads settings at import time. Never load local credentials in tests.
with patch("app.core.config.get_settings", return_value=make_settings()):
    import app.main  # noqa: F401

SETTINGS_ENV_VARS = (
    "APP_ENV",
    "POSTGRES_HOST",
    "POSTGRES_PORT",
    "POSTGRES_USER",
    "POSTGRES_PASSWORD",
    "POSTGRES_DB",
    "S3_ACCESS_KEY",
    "S3_SECRET_KEY",
    "S3_REGION",
    "S3_BUCKET",
    "S3_ENDPOINT_URL",
    "ALLOWED_ORIGINS",
    "ALLOWED_HOSTS",
    "ALLOW_INSECURE_COOKIES",
    "SESSION_TTL_SECONDS",
    "IS_REGISTRATION_DISABLED",
)


@pytest.fixture(autouse=True)
def clean_settings_env(monkeypatch):
    """Keep Settings construction hermetic: tests pass every field explicitly."""
    for name in SETTINGS_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
