import json
from http.cookies import SimpleCookie

import pytest
from fastapi import Response
from pydantic import ValidationError
from pydantic_settings import SettingsError

from app.api.cookies import clear_session_cookie, set_session_cookie
from app.core.config import Settings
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

REQUIRED = {key.upper() for key, field in Settings.model_fields.items() if field.is_required()}


@pytest.fixture
def valid_env(monkeypatch):
    settings = make_settings()
    for key in REQUIRED:
        value = getattr(settings, key.lower())
        if isinstance(value, bool):
            raw = str(value).lower()
        elif isinstance(value, list):
            raw = json.dumps(value)
        else:
            raw = str(value)
        monkeypatch.setenv(key, raw)


def test_all_settings_fields_are_required():
    assert REQUIRED == {name.upper() for name in Settings.model_fields}


def test_valid_environment(valid_env):
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    assert settings.app_env == "development"


@pytest.mark.parametrize("name", sorted(REQUIRED))
@pytest.mark.parametrize("value", [None, "", "   "])
def test_missing_or_blank_variable(valid_env, monkeypatch, name, value):
    if value is None:
        monkeypatch.delenv(name)
    else:
        monkeypatch.setenv(name, value)
    if name in {"ALLOWED_HOSTS", "ALLOWED_ORIGINS"} and value is not None:
        with pytest.raises(SettingsError, match=name.lower()):
            Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
        return
    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    assert [error["loc"] for error in exc.value.errors()] == [(name.lower(),)]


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


def test_production_cookie_and_deletion():
    settings = make_settings(
        app_env="production",
        allowed_origins=["https://app.example.com"],
        allow_insecure_cookies=False,
    )
    response = Response()
    set_session_cookie(response, new_token(), settings)
    cookie = SimpleCookie()
    cookie.load(response.headers["set-cookie"])
    item = cookie["__Host-session"]
    assert item["secure"] and item["httponly"]
    assert item["samesite"] == "lax"
    assert item["path"] == "/"
    assert not item["domain"]
    assert int(item["max-age"]) == 2592000
    response = Response()
    clear_session_cookie(response, settings)
    cookie.load(response.headers["set-cookie"])
    assert cookie["__Host-session"]["max-age"] == "0"


def test_insecure_cookie_requires_explicit_setting():
    assert make_settings().cookie_name == "__Host-session"
    assert make_settings(allow_insecure_cookies=True).cookie_name == "session"


@pytest.mark.parametrize(
    "bad_url",
    [
        "not-a-url",
        "ftp://s3.example.com",
        "http://s3.example.com?foo=bar",
        "http://s3.example.com#frag",
    ],
)
def test_invalid_s3_endpoint_url_rejected(bad_url):
    with pytest.raises(ValidationError, match="S3_ENDPOINT_URL"):
        make_settings(s3_endpoint_url=bad_url)


@pytest.mark.parametrize(
    "values",
    [
        {"postgres_port": 0},
        {"postgres_port": 65536},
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


def test_database_url_property_escapes_and_hides_password():
    settings = make_settings(
        postgres_host="db",
        postgres_port=5434,
        postgres_user="demo",
        postgres_password="example@pass:/word",
        postgres_db="postgres",
    )
    url = settings.database_url
    assert url.render_as_string(hide_password=False) == (
        "postgresql+asyncpg://demo:example%40pass%3A%2Fword@db:5434/postgres"
    )
    assert "example@pass:/word" not in repr(url)
    assert "example%40pass%3A%2Fword" not in repr(url)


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
