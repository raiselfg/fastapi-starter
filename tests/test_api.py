import importlib
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware

import app.core.config as config_module
from app.api.dependencies import get_auth_service
from app.core.security import new_token
from app.schemas.user import UserRead
from app.services.auth import (
    AuthenticationRequiredError,
    AuthService,
    CurrentSession,
    InvalidCredentialsError,
    InvalidCurrentPasswordError,
    LoginAlreadyExistsError,
    RegistrationDisabledError,
)
from tests.fakes import make_settings

ORIGIN = "https://app.example.com"
HEADERS = {"Origin": ORIGIN}
BODY = {"login": "User", "password": "secret12"}


@pytest.fixture
def settings():
    return make_settings(allowed_origins=[ORIGIN])


@pytest.fixture
def auth_service():
    service = AsyncMock(spec=AuthService)
    user = UserRead(id=uuid4(), login="User", created_at=datetime.now(UTC))
    service.register.return_value = user
    service.login.return_value = (user, new_token())
    return service


@pytest.fixture
def application(settings, auth_service, monkeypatch):
    from app.main import app

    monkeypatch.setattr(app.state, "settings", settings)
    cors = next(item for item in app.user_middleware if item.cls is CORSMiddleware)
    trusted_host = next(item for item in app.user_middleware if item.cls is TrustedHostMiddleware)
    monkeypatch.setitem(cors.kwargs, "allow_origins", settings.allowed_origins)
    monkeypatch.setitem(trusted_host.kwargs, "allowed_hosts", settings.allowed_hosts)
    monkeypatch.setattr(app, "middleware_stack", None)
    monkeypatch.setattr(app, "dependency_overrides", {get_auth_service: lambda: auth_service})
    return app


@pytest.fixture
async def client(application):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application), base_url="https://api.example.com"
    ) as client:
        yield client


async def test_registration_does_not_automatically_login(client, auth_service):
    response = await client.post("/api/v1/auth/register", json=BODY, headers=HEADERS)
    assert response.status_code == 201
    assert set(response.json()) == {"id", "login", "created_at"}
    assert not client.cookies
    auth_service.register.assert_awaited_once_with("User", "secret12")
    auth_service.login.assert_not_awaited()


async def test_registration_disabled_returns_403(client, auth_service):
    auth_service.register.side_effect = RegistrationDisabledError()
    response = await client.post("/api/v1/auth/register", json=BODY, headers=HEADERS)
    assert response.status_code == 403
    assert response.json() == {"detail": "Registration is disabled"}


async def test_login_sets_cookie(client, auth_service):
    response = await client.post("/api/v1/auth/login", json=BODY, headers=HEADERS)
    assert response.status_code == 200
    assert "HttpOnly" in response.headers["set-cookie"]
    assert response.headers["access-control-allow-origin"] == ORIGIN
    assert response.headers["access-control-allow-credentials"] == "true"
    assert client.cookies.get("__Host-session") == auth_service.login.return_value[1]
    auth_service.login.assert_awaited_once_with("User", "secret12")


async def test_invalid_body_uses_fastapi_validation(client, auth_service):
    response = await client.post("/api/v1/auth/register", data=BODY, headers=HEADERS)
    assert response.status_code == 422
    auth_service.register.assert_not_awaited()


async def test_validation_does_not_echo_password(client):
    response = await client.post(
        "/api/v1/auth/register",
        json={"login": "User", "password": "s3cr!"},
        headers=HEADERS,
    )
    assert response.status_code == 422
    assert "s3cr!" not in response.text


async def test_cors_preflight(client):
    response = await client.options(
        "/api/v1/auth/login",
        headers={
            "Origin": ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == ORIGIN
    response = await client.options(
        "/api/v1/auth/login",
        headers={"Origin": "https://evil.example.com", "Access-Control-Request-Method": "POST"},
    )
    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers


async def test_logout_clears_cookie_without_renewal(client, auth_service):
    token = new_token()
    response = await client.post(
        "/api/v1/auth/logout", headers={**HEADERS, "Cookie": f"__Host-session={token}"}
    )
    assert response.status_code == 204
    assert response.content == b""
    assert len(response.headers.get_list("set-cookie")) == 1
    assert "Max-Age=0" in response.headers["set-cookie"]
    auth_service.logout.assert_awaited_once_with(token)
    auth_service.verify_session.assert_not_awaited()


async def test_logout_is_idempotent_and_clears_cookie(client, auth_service):
    response = await client.post("/api/v1/auth/logout", headers=HEADERS)
    assert response.status_code == 204
    assert response.content == b""
    assert len(response.headers.get_list("set-cookie")) == 1
    assert "Max-Age=0" in response.headers["set-cookie"]
    auth_service.logout.assert_awaited_once_with(None)


async def test_health_without_database(client):
    assert (await client.get("/health")).json() == {"status": "ok"}


async def test_expired_session_does_not_refresh_cookie(client, auth_service):
    auth_service.verify_session.side_effect = AuthenticationRequiredError()
    response = await client.get("/api/v1/auth/me")
    assert response.status_code == 401
    assert "set-cookie" not in response.headers


async def test_service_errors_keep_http_contract(client, auth_service):
    auth_service.register.side_effect = LoginAlreadyExistsError()
    duplicate = await client.post("/api/v1/auth/register", json=BODY, headers=HEADERS)
    assert duplicate.status_code == 409
    assert duplicate.json() == {"detail": "Login already taken"}

    auth_service.login.side_effect = InvalidCredentialsError()
    result = await client.post("/api/v1/auth/login", json=BODY, headers=HEADERS)
    assert result.status_code == 401
    assert result.json() == {"detail": "Invalid login or password"}

    for response in [duplicate, result]:
        assert response.headers["access-control-allow-origin"] == ORIGIN


async def test_json_with_charset_accepted(client):
    result = await client.post(
        "/api/v1/auth/register",
        json=BODY,
        headers={**HEADERS, "Content-Type": "application/json; charset=utf-8"},
    )
    assert result.status_code == 201


async def test_logout_all_clears_cookie_without_renewal(client, auth_service):
    token = new_token()
    response = await client.post(
        "/api/v1/auth/logout-all", headers={**HEADERS, "Cookie": f"__Host-session={token}"}
    )
    assert response.status_code == 204
    assert response.content == b""
    assert len(response.headers.get_list("set-cookie")) == 1
    assert "Max-Age=0" in response.headers["set-cookie"]
    auth_service.logout_all.assert_awaited_once_with(token)
    auth_service.verify_session.assert_not_awaited()


async def test_logout_all_requires_authentication(client, auth_service):
    auth_service.logout_all.side_effect = AuthenticationRequiredError()
    response = await client.post("/api/v1/auth/logout-all", headers=HEADERS)
    assert response.status_code == 401
    assert response.json() == {"detail": "Authentication required"}
    assert "set-cookie" not in response.headers


async def test_change_password_clears_cookie_without_renewal(client, auth_service):
    token = new_token()
    payload = {"current_password": "old-secret", "new_password": "new-secret"}
    response = await client.post(
        "/api/v1/auth/change-password",
        json=payload,
        headers={**HEADERS, "Cookie": f"__Host-session={token}"},
    )
    assert response.status_code == 204
    assert response.content == b""
    assert len(response.headers.get_list("set-cookie")) == 1
    assert "Max-Age=0" in response.headers["set-cookie"]
    auth_service.change_password.assert_awaited_once_with(token, "old-secret", "new-secret")
    auth_service.verify_session.assert_not_awaited()


@pytest.mark.parametrize(
    ("error", "status_code", "detail"),
    [
        (AuthenticationRequiredError(), 401, "Authentication required"),
        (InvalidCurrentPasswordError(), 400, "Current password is incorrect"),
    ],
)
async def test_change_password_maps_errors_without_clearing_cookie(
    client, auth_service, error, status_code, detail
):
    auth_service.change_password.side_effect = error
    response = await client.post(
        "/api/v1/auth/change-password",
        json={"current_password": "old-secret", "new_password": "new-secret"},
        headers=HEADERS,
    )
    assert response.status_code == status_code
    assert response.json() == {"detail": detail}
    assert "set-cookie" not in response.headers


async def test_change_password_validation_does_not_echo_passwords(client, auth_service):
    response = await client.post(
        "/api/v1/auth/change-password",
        json={"current_password": "secret-old", "new_password": "bad"},
        headers=HEADERS,
    )
    assert response.status_code == 422
    assert "secret-old" not in response.text
    assert "bad" not in response.text
    auth_service.change_password.assert_not_awaited()


async def test_development_exposes_openapi_and_docs(client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert (await client.get(path)).status_code == 200


async def test_production_disables_openapi_and_docs():
    import app.main as main_module

    prod_settings = make_settings(app_env="production")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(config_module, "get_settings", lambda: prod_settings)
        importlib.reload(main_module)
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=main_module.app),
                base_url="https://api.example.com",
            ) as prod_client:
                for path in ("/docs", "/redoc", "/openapi.json"):
                    assert (await prod_client.get(path)).status_code == 404
                assert (await prod_client.get("/health")).status_code == 200
        finally:
            dev_settings = make_settings(app_env="development")
            mp.setattr(config_module, "get_settings", lambda: dev_settings)
            importlib.reload(main_module)


def test_api_has_only_basic_auth_routes(application):
    paths = {path for path in application.openapi()["paths"] if path.startswith("/api/v1/auth")}
    assert paths == {
        "/api/v1/auth/register",
        "/api/v1/auth/login",
        "/api/v1/auth/me",
        "/api/v1/auth/logout",
        "/api/v1/auth/logout-all",
        "/api/v1/auth/change-password",
    }


@pytest.mark.parametrize(
    "settings",
    [
        make_settings(
            allowed_origins=["http://localhost:3000"],
            allow_insecure_cookies=True,
            session_ttl_seconds=60,
        )
    ],
)
async def test_app_settings_control_cookies_and_cors(application):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application), base_url="http://localhost:8000"
    ) as client:
        response = await client.post(
            "/api/v1/auth/login", json=BODY, headers={"Origin": "http://localhost:3000"}
        )
    cookie = response.headers["set-cookie"]
    assert cookie.startswith("session=")
    assert "Max-Age=60" in cookie
    assert "Secure" not in cookie
    assert response.headers["access-control-allow-origin"] == "http://localhost:3000"


async def test_trusted_host_rejects_untrusted_host(client):
    response = await client.get("/health", headers={"Host": "evil.example.com"})
    assert response.status_code == 400


@pytest.mark.parametrize("refreshed", [False, True])
async def test_me_renews_cookie_only_when_refreshed(client, auth_service, refreshed):
    now = datetime.now(UTC)
    auth_service.verify_session.return_value = CurrentSession(
        user=UserRead(id=uuid4(), login="User", created_at=now),
        session_expires_at=now + timedelta(days=20),
        refreshed=refreshed,
    )
    response = await client.get(
        "/api/v1/auth/me", headers={"Cookie": f"__Host-session={new_token()}"}
    )
    assert response.status_code == 200
    assert ("set-cookie" in response.headers) is refreshed
