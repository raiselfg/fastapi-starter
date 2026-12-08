from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    app_env: Literal["development", "production"]

    is_registration_disabled: bool

    postgres_host: str
    postgres_port: int
    postgres_user: str
    postgres_password: str
    postgres_db: str

    rustfs_access_key: str
    rustfs_secret_key: str
    rustfs_region: str
    s3_bucket: str
    s3_endpoint_url: str

    allowed_origins: list[str]
    allowed_hosts: list[str]
    session_ttl_seconds: int
    allow_insecure_cookies: bool
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    web_revalidate_url: str | None = None
    web_revalidate_secret: str | None = None

    @field_validator("web_revalidate_url", "web_revalidate_secret", mode="before")
    @classmethod
    def blank_optional_as_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator(
        "postgres_host",
        "postgres_port",
        "postgres_user",
        "postgres_password",
        "postgres_db",
        "rustfs_access_key",
        "rustfs_secret_key",
        "rustfs_region",
        "s3_bucket",
        "s3_endpoint_url",
    )
    @classmethod
    def validate_req_fields(cls, value):
        if not value or (isinstance(value, str) and not value.strip()):
            raise ValueError("Must not be blank")
        return value

    @model_validator(mode="after")
    def validate_security(self):
        if not self.allowed_hosts:
            raise ValueError("ALLOWED_HOSTS must not be empty")
        if (self.web_revalidate_url is None) != (self.web_revalidate_secret is None):
            raise ValueError(
                "WEB_REVALIDATE_URL and WEB_REVALIDATE_SECRET must be set together"
            )
        if self.web_revalidate_url is not None:
            parsed = urlsplit(self.web_revalidate_url)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError("WEB_REVALIDATE_URL must be an absolute HTTP(S) URL")
        if self.app_env == "production":
            if self.allow_insecure_cookies:
                raise ValueError("Insecure cookies are forbidden in production")
            if not self.allowed_origins:
                raise ValueError("Production requires explicit ALLOWED_ORIGINS")
            if "*" in self.allowed_hosts:
                raise ValueError("Production forbids wildcard in ALLOWED_HOSTS")
        if self.session_ttl_seconds <= 0:
            raise ValueError("Session TTL must be positive")
        return self

    @property
    def cookie_name(self) -> str:
        return "session" if self.allow_insecure_cookies else "__Host-session"

@lru_cache
def get_database_url() -> URL:
    settings =  get_settings()
    return URL.create(
            "postgresql+asyncpg",
            username=settings.postgres_user,
            password=settings.postgres_password,
            host=settings.postgres_host,
            port=settings.postgres_port,
            database=settings.postgres_db,
        )

@lru_cache
def get_settings() -> Settings:
    return Settings()  # pyright: ignore[reportCallIssue]
