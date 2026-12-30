from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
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

    redis_host: str
    redis_port: int = Field(ge=1, le=65535)
    redis_password: str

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
