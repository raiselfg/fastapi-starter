"""Run against a dedicated PostgreSQL database via AUTH_TEST_DATABASE_URL."""

import asyncio
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import delete, make_url, select, update
from sqlalchemy.exc import IntegrityError

import app.services.auth as auth_module
from app.core.security import token_hash
from app.db.redis import create_redis
from app.db.s3 import S3Client
from app.db.session import create_database
from app.models.media import Media
from app.models.session import Session
from app.models.user import User
from app.repository.media import MediaRepository
from app.services.auth import (
    SESSION_CACHE_TTL_SECONDS,
    AuthenticationRequiredError,
    AuthService,
    InvalidCredentialsError,
    InvalidCurrentPasswordError,
    LoginAlreadyExistsError,
)
from tests.fakes import make_settings, settings_to_env

pytestmark = pytest.mark.skipif(
    not os.getenv("AUTH_TEST_DATABASE_URL"),
    reason="Set AUTH_TEST_DATABASE_URL to a dedicated test database",
)


@pytest.fixture(scope="module")
def settings():
    url = make_url(os.environ["AUTH_TEST_DATABASE_URL"])
    return make_settings(
        postgres_host=url.host or "localhost",
        postgres_port=url.port or 5432,
        postgres_user=url.username or "",
        postgres_password=url.password or "",
        postgres_db=url.database or "",
        redis_host=os.getenv("AUTH_TEST_REDIS_HOST", "127.0.0.1"),
        redis_port=int(os.getenv("AUTH_TEST_REDIS_PORT", "6379")),
        redis_password=os.getenv("AUTH_TEST_REDIS_PASSWORD", "auth"),
    )


@pytest.fixture(scope="module", autouse=True)
def migrate_database(settings):
    env = {**os.environ, **settings_to_env(settings)}
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], env=env, check=True)


@pytest.fixture
async def database(settings):
    database = create_database(settings)
    try:
        yield database
    finally:
        await database.engine.dispose()


@pytest.fixture
async def redis_client(settings):
    client = create_redis(settings)
    try:
        yield client
    finally:
        await client.close()


@pytest.fixture
async def register(database, redis_client, settings):
    ids = []

    async def create(login):
        async with database.session_factory() as db:
            user = await AuthService(db, redis_client, settings).register(login, "secret12")
            ids.append(user.id)
            return user

    try:
        yield create
    finally:
        async with database.session_factory() as db:
            stmt = delete(User).where(User.id.in_(ids))
            await db.execute(stmt)
            await db.commit()


@pytest.fixture
async def account(register):
    return await register("test_" + uuid4().hex[:20])


async def test_full_http_flow_with_postgresql(settings, database, redis_client, monkeypatch):
    from app.main import app

    monkeypatch.setattr(app.state, "settings", settings)
    body = {"login": "Test_" + uuid4().hex[:20], "password": "secret12"}
    user_id = None
    token = None
    try:
        async with app.router.lifespan_context(app):
            monkeypatch.setattr(app.state, "s3", AsyncMock(spec=S3Client))
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="https://api.example.com"
            ) as client:
                health_response = await client.get("/health")
                assert health_response.status_code == 200
                assert health_response.json() == {
                    "status": "ok",
                    "checks": {"database": "ok", "redis": "ok", "s3": "ok"},
                }
                response = await client.post("/api/v1/auth/register", json=body)
                assert response.status_code == 201
                assert response.json()["login"] == body["login"]
                user_id = response.json()["id"]
                assert not client.cookies
                assert (await client.get("/api/v1/auth/me")).status_code == 401
                assert (await client.post("/api/v1/auth/register", json=body)).status_code == 409
                assert (await client.post("/api/v1/auth/login", json=body)).status_code == 200
                token = client.cookies.get("__Host-session")
                response = await client.get("/api/v1/auth/me")
                assert response.json()["id"] == user_id
                response = await client.post("/api/v1/auth/logout")
                assert response.status_code == 204
                assert response.content == b""
                assert len(response.headers.get_list("set-cookie")) == 1
                assert client.cookies.get("__Host-session") is None
                # Repeating logout with no cookie stays idempotent 204.
                assert (await client.post("/api/v1/auth/logout")).status_code == 204
                response = await client.get(
                    "/api/v1/auth/me", headers={"Cookie": f"__Host-session={token}"}
                )
                assert response.status_code == 401
    finally:
        if token is not None:
            await redis_client.delete(f"session:{token_hash(token)}")
        if user_id is not None:
            async with database.session_factory() as db:
                stmt = delete(User).where(User.id == UUID(user_id))
                await db.execute(stmt)
                await db.commit()


async def test_case_sensitive_registration_and_login(
    database, redis_client, settings, account, register
):
    upper = await register(account.login.upper())
    assert upper.id != account.id
    tokens: list[str] = []
    try:
        async with database.session_factory() as db:
            service = AuthService(db, redis_client, settings)
            for user in (account, upper):
                _, token = await service.login(user.login, "secret12")
                tokens.append(token)
                assert (await service.verify_session(token)).user.id == user.id
            with pytest.raises(LoginAlreadyExistsError):
                await service.register(account.login, "secret12")
            for login, password in [(account.login, "incorrect"), ("Missing", "secret12")]:
                with pytest.raises(InvalidCredentialsError):
                    await service.login(login, password)
    finally:
        if tokens:
            await redis_client.delete(*(f"session:{token_hash(token)}" for token in tokens))


async def test_concurrent_registration_has_one_winner(account, register, monkeypatch):
    barrier = asyncio.Barrier(2)
    original_hash = auth_module.hash_password

    async def synchronized_hash(password):
        await asyncio.wait_for(barrier.wait(), timeout=5)
        return await original_hash(password)

    monkeypatch.setattr(auth_module, "hash_password", synchronized_hash)
    results = await asyncio.gather(
        register(account.login.upper()), register(account.login.upper()), return_exceptions=True
    )
    assert sum(isinstance(result, User) for result in results) == 1
    assert sum(isinstance(result, LoginAlreadyExistsError) for result in results) == 1


@pytest.mark.parametrize("phase", ["selected", "updated", "committed"])
async def test_logout_cannot_be_undone_by_inflight_session_refresh(
    database, redis_client, settings, account, phase
):
    async with database.session_factory() as db:
        _, token = await AuthService(db, redis_client, settings).login(account.login, "secret12")
        stmt = (
            update(Session)
            .where(Session.token == token_hash(token))
            .values(expires_at=datetime.now(UTC) + timedelta(days=5))
        )
        await db.execute(stmt)
        await db.commit()
        await redis_client.delete(f"session:{token_hash(token)}")
    try:
        async with database.session_factory() as fill_db, database.session_factory() as logout_db:
            fill = AuthService(fill_db, redis_client, settings)
            logout = AuthService(logout_db, redis_client, settings)
            fill_started, resume_fill, logout_started = (
                asyncio.Event(), asyncio.Event(), asyncio.Event()
            )
            if phase == "selected":
                target, method = fill.sessions, "get_active_with_user"
            elif phase == "updated":
                target, method = fill.sessions, "refresh"
            else:
                target, method = fill_db, "commit"
            original_fill = getattr(target, method)
            original_delete = logout.sessions.delete_by_token

            async def delayed_fill(*args, **kwargs):
                result = await original_fill(*args, **kwargs)
                fill_started.set()
                await resume_fill.wait()
                return result

            async def observed_delete(*args, **kwargs):
                logout_started.set()
                return await original_delete(*args, **kwargs)

            setattr(target, method, delayed_fill)
            logout.sessions.delete_by_token = observed_delete
            pending_fill = asyncio.create_task(fill.verify_session(token))
            pending_logout = None
            try:
                await asyncio.wait_for(fill_started.wait(), timeout=5)
                pending_logout = asyncio.create_task(logout.logout(token))
                await asyncio.wait_for(logout_started.wait(), timeout=5)
                if phase == "updated":
                    # Logout waits for the row lock held by the session refresh.
                    done, _ = await asyncio.wait({pending_logout}, timeout=0.2)
                    assert not done
                else:
                    await asyncio.wait_for(pending_logout, timeout=5)
                resume_fill.set()
                if phase == "selected":
                    with pytest.raises(AuthenticationRequiredError):
                        await asyncio.wait_for(pending_fill, timeout=5)
                else:
                    await asyncio.wait_for(pending_fill, timeout=5)
                await asyncio.wait_for(pending_logout, timeout=5)
            finally:
                resume_fill.set()
                tasks = [task for task in (pending_fill, pending_logout) if task is not None]
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        async with database.session_factory() as db:
            stmt = select(Session).where(Session.token == token_hash(token))
            result = await db.execute(stmt)
            session = result.scalar_one_or_none()
            assert session is None
            with pytest.raises(AuthenticationRequiredError):
                await AuthService(db, redis_client, settings).verify_session(token)
    finally:
        await redis_client.delete(f"session:{token_hash(token)}")


async def test_logout_all_and_change_password_isolate_users(
    database, redis_client, settings, account, register
):
    other = await register("other_" + uuid4().hex[:20])
    tokens: list[str] = []
    try:
        async with database.session_factory() as db:
            service = AuthService(db, redis_client, settings)
            _, first_token = await service.login(account.login, "secret12")
            _, second_token = await service.login(account.login, "secret12")
            _, other_token = await service.login(other.login, "secret12")
            tokens.extend([first_token, second_token, other_token])

            await service.logout_all(first_token)

            for token in (first_token, second_token):
                with pytest.raises(AuthenticationRequiredError):
                    await service.verify_session(token)
            assert (await service.verify_session(other_token)).user.id == other.id

            _, active_token = await service.login(account.login, "secret12")
            tokens.append(active_token)
            with pytest.raises(InvalidCurrentPasswordError):
                await service.change_password(active_token, "wrong-secret", "new-secret")
            assert (await service.verify_session(active_token)).user.id == account.id

            await service.change_password(active_token, "secret12", "new-secret")
            with pytest.raises(AuthenticationRequiredError):
                await service.verify_session(active_token)
            with pytest.raises(InvalidCredentialsError):
                await service.login(account.login, "secret12")
            _, new_token_value = await service.login(account.login, "new-secret")
            tokens.append(new_token_value)
            assert (await service.verify_session(new_token_value)).user.id == account.id
            assert (await service.verify_session(other_token)).user.id == other.id
    finally:
        if tokens:
            await redis_client.delete(*(f"session:{token_hash(token)}" for token in tokens))


async def test_redis_session_cache_hits_and_revocation(database, redis_client, settings, account):
    tokens: list[str] = []
    try:
        async with database.session_factory() as db:
            service = AuthService(db, redis_client, settings)
            _, cached_token = await service.login(account.login, "secret12")
            tokens.append(cached_token)
            cached_key = f"session:{token_hash(cached_token)}"

            raw = await redis_client.get(cached_key)
            assert raw is not None and "password" not in raw
            ttl = await redis_client._client.ttl(cached_key)
            assert 0 < ttl <= SESSION_CACHE_TTL_SECONDS

            await redis_client.delete(cached_key)
            verified = await service.verify_session(cached_token)
            assert verified.user.id == account.id
            raw = await redis_client.get(cached_key)
            assert raw is not None and "password" not in raw
            ttl = await redis_client._client.ttl(cached_key)
            assert 0 < ttl <= SESSION_CACHE_TTL_SECONDS

            # Delete row directly in PostgreSQL: cache hit must still succeed with 0 DB lookups.
            stmt = delete(Session).where(Session.token == token_hash(cached_token))
            await db.execute(stmt)
            await db.commit()
            assert (await service.verify_session(cached_token)).user.id == account.id

            # Real revocation via logout immediately deletes the cache entry.
            _, revoked_token = await service.login(account.login, "secret12")
            tokens.append(revoked_token)
            revoked_key = f"session:{token_hash(revoked_token)}"
            assert (await service.verify_session(revoked_token)).user.id == account.id

            await service.logout(revoked_token)
            assert await redis_client.get(revoked_key) is None
            with pytest.raises(AuthenticationRequiredError):
                await service.verify_session(revoked_token)
    finally:
        if tokens:
            await redis_client.delete(*(f"session:{token_hash(token)}" for token in tokens))


async def test_media_repository_and_check_constraints(database):
    first_id = uuid4()
    second_id = uuid4()
    now = datetime.now(UTC)
    created_ids: list[UUID] = []
    try:
        async with database.session_factory() as db:
            repo = MediaRepository(db)
            first = Media(
                id=first_id,
                bucket="test-bucket",
                key=f"{first_id}.webp",
                mime_type="image/webp",
                size_bytes=1024,
                width=800,
                height=600,
                created_at=now - timedelta(seconds=1),
            )
            second = Media(
                id=second_id,
                bucket="test-bucket",
                key=f"{second_id}.pdf",
                mime_type="application/pdf",
                size_bytes=2048,
                width=None,
                height=None,
                created_at=now,
            )
            repo.add(first)
            repo.add(second)
            await db.commit()
            created_ids.extend([first_id, second_id])

            loaded_first = await repo.by_id(first_id)
            loaded_second = await repo.by_id(second_id)
            assert loaded_first is not None and loaded_first.id == first_id
            assert loaded_second is not None and loaded_second.id == second_id

            deleted = await repo.delete_by_id(first_id)
            assert deleted is not None and deleted.id == first_id
            await db.commit()

        async with database.session_factory() as db:
            repo = MediaRepository(db)
            assert await repo.by_id(first_id) is None

        async with database.session_factory() as db:
            repo = MediaRepository(db)
            repo.add(
                Media(
                    id=uuid4(),
                    bucket="test-bucket",
                    key=f"bad-size-{uuid4()}.pdf",
                    mime_type="application/pdf",
                    size_bytes=0,
                )
            )
            with pytest.raises(IntegrityError):
                await db.commit()
            await db.rollback()

            for bad_width, bad_height in [(100, None), (None, 100), (0, 100), (100, -1)]:
                repo.add(
                    Media(
                        id=uuid4(),
                        bucket="test-bucket",
                        key=f"bad-dims-{uuid4()}.webp",
                        mime_type="image/webp",
                        size_bytes=100,
                        width=bad_width,
                        height=bad_height,
                    )
                )
                with pytest.raises(IntegrityError):
                    await db.commit()
                await db.rollback()
    finally:
        if created_ids:
            async with database.session_factory() as db:
                stmt = delete(Media).where(Media.id.in_(created_ids))
                await db.execute(stmt)
                await db.commit()
