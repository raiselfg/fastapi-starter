from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    app_env: Literal["development", "production"]

    is_registration_disabled: bool

    postgres_host: str
    postgres_port: int = Field(ge=1, le=65535)
    postgres_user: str
    postgres_password: str
    postgres_db: str

    s3_access_key: str
    s3_secret_key: str
    s3_region: str
    s3_bucket: str
    s3_endpoint_url: str

    allowed_origins: list[str]
    allowed_hosts: list[str]
    session_ttl_seconds: int = Field(gt=0)
    allow_insecure_cookies: bool

    @field_validator("*", mode="before")
    @classmethod
    def reject_missing_value(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            raise ValueError("Value must not be empty")
        return value

    @model_validator(mode="after")
    def validate_security(self):
        if not self.allowed_hosts:
            raise ValueError("ALLOWED_HOSTS must not be empty")
        parsed = urlsplit(self.s3_endpoint_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("S3_ENDPOINT_URL must be an absolute HTTP(S) URL")
        if self.app_env == "production":
            if self.allow_insecure_cookies:
                raise ValueError("Insecure cookies are forbidden in production")
            if not self.allowed_origins:
                raise ValueError("Production requires explicit ALLOWED_ORIGINS")
            if "*" in self.allowed_hosts:
                raise ValueError("Production forbids wildcard in ALLOWED_HOSTS")
        return self

    @property
    def cookie_name(self) -> str:
        return "session" if self.allow_insecure_cookies else "__Host-session"

    @property
    def database_url(self) -> URL:
        return URL.create(
            "postgresql+asyncpg",
            username=self.postgres_user,
            password=self.postgres_password,
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()  # pyright: ignore[reportCallIssue]
