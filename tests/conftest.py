import pytest

SETTINGS_ENV_VARS = (
    "APP_ENV",
    "DATABASE_URL",
    "POSTGRES_HOST",
    "POSTGRES_PORT",
    "POSTGRES_USER",
    "POSTGRES_PASSWORD",
    "POSTGRES_DB",
    "RUSTFS_ACCESS_KEY",
    "RUSTFS_SECRET_KEY",
    "RUSTFS_REGION",
    "S3_BUCKET",
    "S3_ENDPOINT_URL",
    "ALLOWED_ORIGINS",
    "ALLOWED_HOSTS",
    "LOG_LEVEL",
    "ALLOW_INSECURE_COOKIES",
    "SESSION_TTL_SECONDS",
    "IS_REGISTRATION_DISABLED",
    "WEB_REVALIDATE_URL",
    "WEB_REVALIDATE_SECRET",
)


@pytest.fixture(autouse=True)
def clean_settings_env(monkeypatch):
    """Keep Settings construction hermetic: tests pass every field explicitly."""
    for name in SETTINGS_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
