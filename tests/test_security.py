from http.cookies import SimpleCookie

import pytest
from fastapi import Response
from pydantic import ValidationError

import app.core.config as config_module
from app.api.cookies import clear_session_cookie, set_session_cookie
from app.core.security import (
    has_session_token_format,
    hash_password,
    needs_rehash,
    new_token,
    password_hasher,
    token_hash,
    verify_password,
)
from app.schemas.auth import Credentials, PasswordChange
from tests.fakes import make_settings


@pytest.mark.parametrize("login", ["User", "user", "ABC", "123", "a-b_c.d", "A" * 32])
def test_login_preserves_case(login):
    assert Credentials(login=login, password="long secure password").login == login


@pytest.mark.parametrize(
    "login",
    [
        "ab",
        "A" * 33,
        " User",
        "User ",
        "a b",
        "_abc",
        "-abc",
        ".abc",
        "юзер",
        "abc\n",
    ],
)
def test_invalid_login(login):
    with pytest.raises(ValidationError):
        Credentials(login=login, password="long secure password")


@pytest.mark.parametrize("password", ["x" * 7, "x" * 129])
def test_password_length(password):
    with pytest.raises(ValidationError):
        Credentials(login="User", password=password)


def test_password_preserves_spaces():
    data = Credentials(login="User", password="  long password  ")
    assert data.password == "  long password  "


async def test_password_hashing_and_dummy_verification():
    secret = "long secure password"
    first = await hash_password(secret)
    second = await hash_password(secret)
    assert first != second
    assert first.startswith("$argon2id$")
    assert await verify_password(first, secret)
    assert not await verify_password(first, secret + "wrong")
    assert not await verify_password(None, secret)
    assert not await verify_password("broken hash", secret)
    assert not needs_rehash(first)
    assert password_hasher.memory_cost >= 19456
    assert password_hasher.time_cost >= 2


def test_tokens():
    token = new_token()
    assert token != new_token()
    assert has_session_token_format(token)
    assert len(token_hash(token)) == 64
    assert token_hash(token) == token_hash(token)
    assert token not in token_hash(token)
    for invalid in ["", "abc", "x" * 44, "я" * 43, " " * 43]:
        assert not has_session_token_format(invalid)


def test_production_cookie_and_deletion(monkeypatch):
    settings = make_settings(
        app_env="production",
        allowed_origins=["https://app.example.com"],
        allow_insecure_cookies=False,
    )
    monkeypatch.setattr(config_module, "get_settings", lambda: settings)
    response = Response()
    set_session_cookie(response, new_token())
    cookie = SimpleCookie()
    cookie.load(response.headers["set-cookie"])
    item = cookie["__Host-session"]
    assert item["secure"] and item["httponly"]
    assert item["samesite"] == "lax"
    assert item["path"] == "/"
    assert not item["domain"]
    assert int(item["max-age"]) == 2592000
    response = Response()
    clear_session_cookie(response)
    cookie.load(response.headers["set-cookie"])
    assert cookie["__Host-session"]["max-age"] == "0"


def test_insecure_cookie_requires_explicit_setting():
    assert make_settings().cookie_name == "__Host-session"
    assert make_settings(allow_insecure_cookies=True).cookie_name == "session"


@pytest.mark.parametrize("bad_value", ["", "   "])
@pytest.mark.parametrize(
    "field",
    [
        "postgres_host",
        "postgres_user",
        "postgres_password",
        "postgres_db",
        "rustfs_access_key",
        "rustfs_secret_key",
        "rustfs_region",
        "s3_bucket",
        "s3_endpoint_url",
    ],
)
def test_blank_required_setting_is_rejected(field, bad_value):
    with pytest.raises(ValidationError, match="Must not be blank") as exc:
        make_settings(**{field: bad_value})
    assert exc.value.errors()[0]["loc"] == (field,)


@pytest.mark.parametrize(
    "values",
    [
        {"app_env": "production", "allowed_origins": []},
        {"allowed_hosts": []},
        {"app_env": "production", "allowed_hosts": ["*"]},
        {
            "app_env": "production",
            "allowed_origins": ["https://app.example.com"],
            "allow_insecure_cookies": True,
        },
        {"session_ttl_seconds": 0},
    ],
)
def test_invalid_settings(values):
    with pytest.raises(ValidationError):
        make_settings(**values)


def test_database_url_built_from_postgres_environment(monkeypatch):
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("IS_REGISTRATION_DISABLED", "false")
    monkeypatch.setenv("POSTGRES_HOST", "db")
    monkeypatch.setenv("POSTGRES_PORT", "5434")
    monkeypatch.setenv("POSTGRES_USER", "demo")
    monkeypatch.setenv("POSTGRES_PASSWORD", "example@pass:/word")
    monkeypatch.setenv("POSTGRES_DB", "postgres")
    monkeypatch.setenv("RUSTFS_ACCESS_KEY", "test-access-key")
    monkeypatch.setenv("RUSTFS_SECRET_KEY", "test-secret-key")
    monkeypatch.setenv("RUSTFS_REGION", "eu-central-1")
    monkeypatch.setenv("S3_BUCKET", "test-bucket")
    monkeypatch.setenv("S3_ENDPOINT_URL", "http://127.0.0.1:9000")
    monkeypatch.setenv("ALLOWED_ORIGINS", '["https://app.example.com"]')
    monkeypatch.setenv("ALLOWED_HOSTS", '["api.example.com"]')
    monkeypatch.setenv("SESSION_TTL_SECONDS", "2592000")
    monkeypatch.setenv("ALLOW_INSECURE_COOKIES", "false")

    config_module.get_settings.cache_clear()
    config_module.get_database_url.cache_clear()
    try:
        url = config_module.get_database_url()
        assert url.render_as_string(hide_password=False) == (
            "postgresql+asyncpg://demo:example%40pass%3A%2Fword@db:5434/postgres"
        )
        assert "example@pass:/word" not in repr(url)
        assert "example%40pass%3A%2Fword" not in repr(url)
    finally:
        config_module.get_database_url.cache_clear()
        config_module.get_settings.cache_clear()


@pytest.mark.parametrize("length", [8, 128])
def test_password_accepts_boundary_lengths(length):
    password = "x" * length
    assert Credentials(login="User", password=password).password == password
    changed = PasswordChange(current_password=password, new_password=password)
    assert changed.current_password == password
    assert changed.new_password == password


@pytest.mark.parametrize("field", ["current_password", "new_password"])
@pytest.mark.parametrize("bad_password", ["x" * 7, "x" * 129])
def test_password_change_validates_lengths(field, bad_password):
    payload = {"current_password": "long secure password", "new_password": "new secure password"}
    payload[field] = bad_password
    with pytest.raises(ValidationError):
        PasswordChange(**payload)


def test_password_change_forbids_extra_fields():
    with pytest.raises(ValidationError):
        PasswordChange(
            current_password="long secure password",
            new_password="new secure password",
            extra="forbidden",
        )
