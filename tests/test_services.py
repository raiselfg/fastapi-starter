from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.engine import Result
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

import app.services.auth as auth_module
from app.core.security import new_token, token_hash
from app.db.redis import RedisClient
from app.models.session import Session
from app.models.user import User
from app.schemas.user import UserRead
from app.services.auth import (
    SESSION_CACHE_TTL_SECONDS,
    AuthenticationRequiredError,
    AuthService,
    CachedSession,
    InvalidCredentialsError,
    InvalidCurrentPasswordError,
    LoginAlreadyExistsError,
    RegistrationDisabledError,
)
from tests.fakes import make_settings

PASSWORD = "long secure password"


@pytest.fixture
def auth():
    redis = AsyncMock(spec=RedisClient)
    redis.get.return_value = None
    return AuthService(AsyncMock(spec=AsyncSession), redis, make_settings())


@pytest.fixture
def db_result(auth):
    result = Mock(spec=Result)
    auth.db.execute.return_value = result
    return result


async def test_registration_does_not_create_session(auth, db_result):
    db_result.scalar_one_or_none.return_value = None
    user = await auth.register("User", PASSWORD)
    auth.db.add.assert_called_once_with(user)
    auth.db.commit.assert_awaited_once()
    assert user.login == "User"
    assert user.created_at is not None
    assert user.updated_at is not None
    assert await auth_module.verify_password(user.password, PASSWORD)


async def test_registration_disabled_raises():
    auth = AuthService(
        AsyncMock(spec=AsyncSession),
        AsyncMock(spec=RedisClient),
        make_settings(is_registration_disabled=True),
    )

    with pytest.raises(RegistrationDisabledError):
        await auth.register("User", PASSWORD)
    auth.db.execute.assert_not_awaited()
    auth.db.add.assert_not_called()
    auth.db.commit.assert_not_awaited()


async def test_duplicate_registration(auth, db_result):
    db_result.scalar_one_or_none.return_value = Mock(spec=User)
    with pytest.raises(LoginAlreadyExistsError):
        await auth.register("User", PASSWORD)
    auth.db.add.assert_not_called()
    auth.db.commit.assert_not_awaited()


@pytest.mark.parametrize("constraint", ["uq_users_login", "other_constraint"])
async def test_registration_conflict_rolls_back(auth, db_result, constraint):
    db_result.scalar_one_or_none.return_value = None
    original = Exception()
    original.__cause__ = Exception()
    original.__cause__.constraint_name = constraint
    error = IntegrityError("insert", {}, original)
    auth.db.commit.side_effect = error
    expected = LoginAlreadyExistsError if constraint == "uq_users_login" else IntegrityError
    with pytest.raises(expected):
        await auth.register("User", PASSWORD)
    auth.db.rollback.assert_awaited_once()


async def test_login_preserves_case(auth, db_result):
    user = User(
        id=uuid4(),
        login="Admin",
        password=await auth_module.hash_password(PASSWORD),
        created_at=datetime.now(UTC),
    )
    db_result.scalar_one_or_none.return_value = user

    result, _ = await auth.login("Admin", PASSWORD)

    assert result is user
    stmt = auth.db.execute.call_args.args[0]
    compiled = stmt.compile()
    assert compiled.params["login_1"] == "Admin"


async def test_invalid_credentials_same_response_skips_verify_for_missing_user(
    auth, db_result, monkeypatch
):
    user = User(password=await auth_module.hash_password(PASSWORD))
    db_result.scalar_one_or_none.side_effect = [user, None]
    verify = AsyncMock(wraps=auth_module.verify_password)
    monkeypatch.setattr(auth_module, "verify_password", verify)
    errors = []
    for login, password in [("User", "incorrect password"), ("Missing", PASSWORD)]:
        with pytest.raises(InvalidCredentialsError) as exc:
            await auth.login(login, password)
        errors.append((type(exc.value), str(exc.value)))
    assert errors[0] == errors[1]
    verify.assert_awaited_once_with(user.password, "incorrect password")
    auth.db.add.assert_not_called()
    auth.redis.set.assert_not_awaited()


async def test_only_token_hash_stored(auth, db_result):
    user = User(
        id=uuid4(),
        login="User",
        password=await auth_module.hash_password(PASSWORD),
        created_at=datetime.now(UTC),
    )
    db_result.scalar_one_or_none.return_value = user
    result, token = await auth.login("User", PASSWORD)
    session = auth.db.add.call_args.args[0]
    assert result is user
    assert isinstance(session, Session)
    assert session.token == token_hash(token)
    assert session.created_at is not None
    assert token not in vars(session).values()
    auth.db.commit.assert_awaited_once()
    auth.redis.set.assert_awaited_once()
    cache_call = auth.redis.set.await_args
    assert cache_call.args[0] == f"session:{token_hash(token)}"
    assert "password" not in cache_call.args[1]
    assert cache_call.kwargs == {"ttl": SESSION_CACHE_TTL_SECONDS}


@pytest.mark.parametrize("method", ["verify_session", "logout_all"])
@pytest.mark.parametrize("token", [None, "", "invalid", "я" * 43])
async def test_malformed_token_never_reaches_database(auth, method, token):
    with pytest.raises(AuthenticationRequiredError):
        await getattr(auth, method)(token)
    auth.db.execute.assert_not_awaited()
    auth.db.get.assert_not_awaited()
    auth.redis.get.assert_not_awaited()
    auth.redis.set.assert_not_awaited()
    auth.redis.delete.assert_not_awaited()


@pytest.mark.parametrize("token", [None, "", "invalid", "я" * 43])
async def test_logout_malformed_token_is_idempotent(auth, token):
    await auth.logout(token)
    auth.db.execute.assert_not_awaited()
    auth.db.get.assert_not_awaited()
    auth.db.commit.assert_not_awaited()
    auth.redis.get.assert_not_awaited()
    auth.redis.set.assert_not_awaited()
    auth.redis.delete.assert_not_awaited()


@pytest.mark.parametrize("token", [None, "", "invalid", "я" * 43])
async def test_change_password_malformed_token_never_reaches_database(auth, token):
    with pytest.raises(AuthenticationRequiredError):
        await auth.change_password(token, PASSWORD, "new long secure password")
    auth.db.execute.assert_not_awaited()
    auth.db.get.assert_not_awaited()
    auth.redis.get.assert_not_awaited()
    auth.redis.set.assert_not_awaited()
    auth.redis.delete.assert_not_awaited()


async def test_revoked_session_is_not_restored_during_refresh(auth, db_result):
    expiring = datetime.now(UTC) + timedelta(days=5)
    db_result.one_or_none.return_value = (
        Session(id=uuid4(), user_id=uuid4(), expires_at=expiring),
        User(),
    )
    db_result.scalar_one_or_none.return_value = None
    with pytest.raises(AuthenticationRequiredError):
        await auth.verify_session(new_token())
    auth.db.commit.assert_not_awaited()


async def test_failed_commit_does_not_return_current_session(auth, db_result):
    now = datetime.now(UTC)
    db_result.one_or_none.return_value = (
        Session(id=uuid4(), user_id=uuid4(), expires_at=now + timedelta(days=5)),
        User(),
    )
    db_result.scalar_one_or_none.return_value = now + timedelta(days=30)
    auth.db.commit.side_effect = ConnectionError("commit failed")
    with pytest.raises(ConnectionError):
        await auth.verify_session(new_token())


async def test_verification_returns_session_with_its_user(auth, db_result):
    now = datetime.now(UTC)
    user = User(id=uuid4(), login="User", created_at=now)
    expiring_session = Session(id=uuid4(), user_id=user.id, expires_at=now + timedelta(days=5))
    refreshed_expires_at = now + timedelta(days=30)
    db_result.one_or_none.return_value = (expiring_session, user)
    db_result.scalar_one_or_none.return_value = refreshed_expires_at

    token = new_token()
    current_session = await auth.verify_session(token)

    assert current_session.user == UserRead.model_validate(user)
    assert current_session.user.id == user.id
    assert current_session.user.login == "User"
    assert not hasattr(current_session.user, "password")
    assert current_session.refreshed is True
    auth.db.get.assert_not_awaited()
    assert auth.db.execute.await_count == 2
    auth.db.commit.assert_awaited_once()
    auth.redis.set.assert_not_awaited()


async def test_fresh_session_skips_refresh_and_commit(auth, db_result):
    now = datetime.now(UTC)
    user = User(id=uuid4(), login="User", created_at=now)
    session = Session(id=uuid4(), user_id=user.id, expires_at=now + timedelta(days=20))
    db_result.one_or_none.return_value = (session, user)

    token = new_token()
    current_session = await auth.verify_session(token)

    assert current_session.user == UserRead.model_validate(user)
    assert current_session.user.id == user.id
    assert current_session.refreshed is False
    auth.db.get.assert_not_awaited()
    auth.db.execute.assert_awaited_once()
    auth.db.commit.assert_not_awaited()
    auth.redis.set.assert_awaited_once()
    cache_call = auth.redis.set.await_args
    assert cache_call.args[0] == f"session:{token_hash(token)}"
    assert "password" not in cache_call.args[1]
    assert cache_call.kwargs == {"ttl": SESSION_CACHE_TTL_SECONDS}


async def test_verify_session_returns_cached_session_without_db_query(auth):
    now = datetime.now(UTC)
    user_id = uuid4()
    expires_at = now + timedelta(days=20)
    auth.redis.get.return_value = CachedSession(
        user=UserRead(id=user_id, login="CachedUser", created_at=now),
        expires_at=expires_at,
    ).model_dump_json()

    current_session = await auth.verify_session(new_token())

    assert isinstance(current_session.user, UserRead)
    assert current_session.user.id == user_id
    assert current_session.user.login == "CachedUser"
    assert current_session.user.created_at == now
    assert not hasattr(current_session.user, "password")
    assert current_session.refreshed is False
    auth.db.execute.assert_not_awaited()
    auth.db.commit.assert_not_awaited()
    auth.redis.set.assert_not_awaited()


async def test_verify_session_falls_back_to_db_when_redis_fails(auth, db_result):
    now = datetime.now(UTC)
    user = User(id=uuid4(), login="User", created_at=now)
    session = Session(id=uuid4(), user_id=user.id, expires_at=now + timedelta(days=20))
    db_result.one_or_none.return_value = (session, user)
    broken_raw = Mock(spec=Redis)
    broken_raw.get = AsyncMock(side_effect=RedisError("redis down"))
    broken_raw.set = AsyncMock(side_effect=RedisError("redis down"))
    service = AuthService(auth.db, RedisClient(broken_raw), auth.settings)

    current_session = await service.verify_session(new_token())

    assert current_session.user == UserRead.model_validate(user)
    broken_raw.get.assert_awaited_once()
    broken_raw.set.assert_awaited_once()
    auth.db.execute.assert_awaited_once()


async def test_verify_session_ignores_corrupted_cache_payload_and_uses_db(auth, db_result):
    now = datetime.now(UTC)
    user = User(id=uuid4(), login="User", created_at=now)
    session = Session(id=uuid4(), user_id=user.id, expires_at=now + timedelta(days=20))
    db_result.one_or_none.return_value = (session, user)
    auth.redis.get.return_value = "{not-json"

    current_session = await auth.verify_session(new_token())

    assert current_session.user == UserRead.model_validate(user)
    auth.db.execute.assert_awaited_once()
    auth.redis.set.assert_awaited_once()


async def test_verification_rejects_missing_session_or_user(auth, db_result):
    db_result.one_or_none.return_value = None

    with pytest.raises(AuthenticationRequiredError):
        await auth.verify_session(new_token())

    auth.db.get.assert_not_awaited()
    auth.db.commit.assert_not_awaited()


async def test_logout_does_not_refresh_session(auth, db_result):
    token = new_token()
    db_result.scalar_one_or_none.return_value = uuid4()
    await auth.logout(token)
    auth.db.execute.assert_awaited_once()
    auth.db.get.assert_not_awaited()
    auth.db.commit.assert_awaited_once()
    auth.redis.delete.assert_awaited_once_with(f"session:{token_hash(token)}")


async def test_missing_session_logout_is_idempotent(auth, db_result):
    token = new_token()
    db_result.scalar_one_or_none.return_value = None
    await auth.logout(token)
    auth.db.execute.assert_awaited_once()
    auth.db.commit.assert_not_awaited()
    auth.redis.delete.assert_awaited_once_with(f"session:{token_hash(token)}")


async def test_logout_all_deletes_user_sessions_without_user_lookup(auth, db_result):
    token = new_token()
    digest = token_hash(token)
    db_result.one_or_none.return_value = (Session(id=uuid4(), user_id=uuid4()), User())
    db_result.scalars.return_value.all.return_value = [digest]
    await auth.logout_all(token)
    assert auth.db.execute.await_count == 2
    auth.db.get.assert_not_awaited()
    auth.db.commit.assert_awaited_once()
    auth.redis.delete.assert_awaited_once_with(f"session:{digest}")


async def test_missing_session_cannot_logout_all(auth, db_result):
    db_result.one_or_none.return_value = None
    with pytest.raises(AuthenticationRequiredError):
        await auth.logout_all(new_token())
    auth.db.execute.assert_awaited_once()
    auth.db.commit.assert_not_awaited()


async def test_change_password_updates_hash_and_revokes_all_sessions(auth, db_result):
    token = new_token()
    digest = token_hash(token)
    old_hash = await auth_module.hash_password(PASSWORD)
    user = User(id=uuid4(), login="User", password=old_hash)
    db_result.one_or_none.return_value = (Session(id=uuid4(), user_id=user.id), user)
    db_result.scalars.return_value.all.return_value = [digest]
    new_password = "brand new secure password"

    await auth.change_password(token, PASSWORD, new_password)

    assert user.password != old_hash
    assert await auth_module.verify_password(user.password, new_password)
    assert not await auth_module.verify_password(user.password, PASSWORD)
    auth.db.get.assert_not_awaited()
    assert auth.db.execute.await_count == 2
    auth.db.commit.assert_awaited_once()
    auth.redis.delete.assert_awaited_once_with(f"session:{digest}")


async def test_change_password_rejects_wrong_current_password(auth, db_result):
    old_hash = await auth_module.hash_password(PASSWORD)
    user = User(id=uuid4(), login="User", password=old_hash)
    db_result.one_or_none.return_value = (Session(id=uuid4(), user_id=user.id), user)

    with pytest.raises(InvalidCurrentPasswordError):
        await auth.change_password(new_token(), "wrong current password", "brand new password")

    assert user.password == old_hash
    auth.db.get.assert_not_awaited()
    auth.db.execute.assert_awaited_once()
    auth.db.commit.assert_not_awaited()


async def test_change_password_rejects_missing_session_or_user(auth, db_result):
    db_result.one_or_none.return_value = None

    with pytest.raises(AuthenticationRequiredError):
        await auth.change_password(new_token(), PASSWORD, "brand new password")

    auth.db.get.assert_not_awaited()
    auth.db.commit.assert_not_awaited()
