from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from argon2 import PasswordHasher
from sqlalchemy.engine import Result
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

import app.services.auth as auth_module
from app.core.security import new_token, token_hash
from app.models.session import Session
from app.models.user import User
from app.services.auth import (
    AuthenticationRequiredError,
    AuthService,
    InvalidCredentialsError,
    InvalidCurrentPasswordError,
    LoginAlreadyExistsError,
)
from app.services.session_cache import CachedSession, SessionCache
from tests.fakes import make_settings

PASSWORD = "long secure password"


@pytest.fixture
def auth():
    return AuthService(AsyncMock(spec=AsyncSession), make_settings())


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
    assert await auth_module.verify_password(user.password_hash, PASSWORD)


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


async def test_invalid_credentials_same_response_and_dummy_check(auth, db_result, monkeypatch):
    user = User(password_hash=await auth_module.hash_password(PASSWORD))
    db_result.scalar_one_or_none.side_effect = [user, None]
    verify = AsyncMock(wraps=auth_module.verify_password)
    monkeypatch.setattr(auth_module, "verify_password", verify)
    errors = []
    for login, password in [("User", "incorrect password"), ("Missing", PASSWORD)]:
        with pytest.raises(InvalidCredentialsError) as exc:
            await auth.login(login, password)
        errors.append((type(exc.value), str(exc.value)))
    assert errors[0] == errors[1]
    assert verify.await_args_list[-1].args == (None, PASSWORD)
    auth.db.add.assert_not_called()


async def test_only_token_hash_stored(auth, db_result):
    user = User(id=uuid4(), password_hash=await auth_module.hash_password(PASSWORD))
    db_result.scalar_one_or_none.return_value = user
    result, token = await auth.login("User", PASSWORD)
    session = auth.db.add.call_args.args[0]
    assert result is user
    assert isinstance(session, Session)
    assert session.token_hash == token_hash(token)
    assert token not in vars(session).values()
    auth.db.commit.assert_awaited_once()


@pytest.mark.parametrize("method", ["verify_session", "logout", "logout_all"])
@pytest.mark.parametrize("token", [None, "", "invalid", "я" * 43])
async def test_malformed_token_never_reaches_database(auth, method, token):
    with pytest.raises(AuthenticationRequiredError):
        await getattr(auth, method)(token)
    auth.db.execute.assert_not_awaited()
    auth.db.get.assert_not_awaited()


@pytest.mark.parametrize("token", [None, "", "invalid", "я" * 43])
async def test_change_password_malformed_token_never_reaches_database(auth, token):
    with pytest.raises(AuthenticationRequiredError):
        await auth.change_password(token, PASSWORD, "new long secure password")
    auth.db.execute.assert_not_awaited()
    auth.db.get.assert_not_awaited()


async def test_password_rehash_is_saved_on_login(auth, db_result):
    old_hash = PasswordHasher(time_cost=1, memory_cost=19456, parallelism=1).hash(PASSWORD)
    user = User(id=uuid4(), password_hash=old_hash)
    db_result.scalar_one_or_none.return_value = user
    await auth.login("User", PASSWORD)
    assert user.password_hash != old_hash
    assert await auth_module.verify_password(user.password_hash, PASSWORD)
    assert not auth_module.needs_rehash(user.password_hash)
    auth.db.commit.assert_awaited_once()


async def test_revoked_session_is_not_restored_during_refresh(auth, db_result):
    expiring = datetime.now(UTC) + timedelta(days=5)
    db_result.scalar_one_or_none.side_effect = [
        Session(id=uuid4(), user_id=uuid4(), expires_at=expiring),
        None,
    ]
    auth.db.get.return_value = User()
    with pytest.raises(AuthenticationRequiredError):
        await auth.verify_session(new_token())
    auth.db.commit.assert_not_awaited()


async def test_failed_commit_does_not_return_current_session(auth, db_result):
    now = datetime.now(UTC)
    db_result.scalar_one_or_none.side_effect = [
        Session(id=uuid4(), user_id=uuid4(), expires_at=now + timedelta(days=5)),
        Session(expires_at=now + timedelta(days=30)),
    ]
    auth.db.get.return_value = User()
    auth.db.commit.side_effect = ConnectionError("commit failed")
    with pytest.raises(ConnectionError):
        await auth.verify_session(new_token())


async def test_verification_returns_session_with_its_user(auth, db_result):
    now = datetime.now(UTC)
    user = User(id=uuid4(), login="User", created_at=now)
    expiring_session = Session(id=uuid4(), user_id=user.id, expires_at=now + timedelta(days=5))
    refreshed_session = Session(
        id=expiring_session.id, user_id=user.id, expires_at=now + timedelta(days=30)
    )
    db_result.scalar_one_or_none.side_effect = [expiring_session, refreshed_session]
    auth.db.get.return_value = user

    current_session = await auth.verify_session(new_token())

    assert current_session.user.id == user.id
    assert current_session.user.login == "User"
    assert current_session.session_expires_at == refreshed_session.expires_at
    assert current_session.refreshed is True
    auth.db.get.assert_awaited_once_with(User, user.id)
    assert auth.db.execute.await_count == 2
    auth.db.commit.assert_awaited_once()


async def test_fresh_session_skips_refresh_and_commit(auth, db_result):
    now = datetime.now(UTC)
    user = User(id=uuid4(), login="User", created_at=now)
    session = Session(id=uuid4(), user_id=user.id, expires_at=now + timedelta(days=20))
    db_result.scalar_one_or_none.return_value = session
    auth.db.get.return_value = user

    current_session = await auth.verify_session(new_token())

    assert current_session.user.id == user.id
    assert current_session.session_expires_at == session.expires_at
    assert current_session.refreshed is False
    auth.db.execute.assert_awaited_once()
    auth.db.commit.assert_not_awaited()


@pytest.mark.parametrize("missing", ["session", "user"])
async def test_verification_rejects_missing_session_or_user(auth, db_result, missing):
    session = Session(id=uuid4(), user_id=uuid4())
    db_result.scalar_one_or_none.return_value = None if missing == "session" else session
    auth.db.get.return_value = None

    with pytest.raises(AuthenticationRequiredError):
        await auth.verify_session(new_token())

    auth.db.commit.assert_not_awaited()


async def test_logout_does_not_refresh_session(auth, db_result):
    db_result.scalar_one_or_none.return_value = uuid4()
    await auth.logout(new_token())
    auth.db.execute.assert_awaited_once()
    auth.db.get.assert_not_awaited()
    auth.db.commit.assert_awaited_once()


async def test_missing_session_cannot_logout(auth, db_result):
    db_result.scalar_one_or_none.return_value = None
    with pytest.raises(AuthenticationRequiredError):
        await auth.logout(new_token())
    auth.db.commit.assert_not_awaited()


async def test_logout_all_deletes_user_sessions_without_user_lookup(auth, db_result):
    db_result.scalar_one_or_none.return_value = Session(id=uuid4(), user_id=uuid4())
    await auth.logout_all(new_token())
    assert auth.db.execute.await_count == 2
    auth.db.get.assert_not_awaited()
    auth.db.commit.assert_awaited_once()


async def test_missing_session_cannot_logout_all(auth, db_result):
    db_result.scalar_one_or_none.return_value = None
    with pytest.raises(AuthenticationRequiredError):
        await auth.logout_all(new_token())
    auth.db.execute.assert_awaited_once()
    auth.db.commit.assert_not_awaited()


async def test_change_password_updates_hash_and_revokes_all_sessions(auth, db_result):
    old_hash = await auth_module.hash_password(PASSWORD)
    user = User(id=uuid4(), login="User", password_hash=old_hash)
    db_result.scalar_one_or_none.return_value = Session(id=uuid4(), user_id=user.id)
    auth.db.get.return_value = user
    new_password = "brand new secure password"

    await auth.change_password(new_token(), PASSWORD, new_password)

    assert user.password_hash != old_hash
    assert await auth_module.verify_password(user.password_hash, new_password)
    assert not await auth_module.verify_password(user.password_hash, PASSWORD)
    assert auth.db.execute.await_count == 2
    auth.db.commit.assert_awaited_once()


async def test_change_password_rejects_wrong_current_password(auth, db_result):
    old_hash = await auth_module.hash_password(PASSWORD)
    user = User(id=uuid4(), login="User", password_hash=old_hash)
    db_result.scalar_one_or_none.return_value = Session(id=uuid4(), user_id=user.id)
    auth.db.get.return_value = user

    with pytest.raises(InvalidCurrentPasswordError):
        await auth.change_password(new_token(), "wrong current password", "brand new password")

    assert user.password_hash == old_hash
    auth.db.execute.assert_awaited_once()
    auth.db.commit.assert_not_awaited()


@pytest.mark.parametrize("missing", ["session", "user"])
async def test_change_password_rejects_missing_session_or_user(auth, db_result, missing):
    session = Session(id=uuid4(), user_id=uuid4())
    db_result.scalar_one_or_none.return_value = None if missing == "session" else session
    auth.db.get.return_value = None

    with pytest.raises(AuthenticationRequiredError):
        await auth.change_password(new_token(), PASSWORD, "brand new password")

    auth.db.commit.assert_not_awaited()


async def test_session_cache_hit_skips_database():
    cache = SessionCache(ttl_seconds=30)
    auth = AuthService(AsyncMock(spec=AsyncSession), make_settings(), session_cache=cache)
    result = Mock(spec=Result)
    auth.db.execute.return_value = result

    now = datetime.now(UTC)
    user = User(id=uuid4(), login="User", created_at=now)
    session = Session(id=uuid4(), user_id=user.id, expires_at=now + timedelta(days=20))
    result.scalar_one_or_none.return_value = session
    auth.db.get.return_value = user
    token = new_token()

    first = await auth.verify_session(token)
    second = await auth.verify_session(token)

    assert first == second
    assert first.refreshed is False
    auth.db.execute.assert_awaited_once()
    auth.db.get.assert_awaited_once()


async def test_session_cache_misses_when_entering_refresh_window():
    cache = SessionCache(ttl_seconds=30)
    auth = AuthService(AsyncMock(spec=AsyncSession), make_settings(), session_cache=cache)
    result = Mock(spec=Result)
    auth.db.execute.return_value = result

    now = datetime.now(UTC)
    user = User(id=uuid4(), login="User", created_at=now)
    token = new_token()
    digest = token_hash(token)
    expiring_session = Session(id=uuid4(), user_id=user.id, expires_at=now + timedelta(days=5))
    refreshed_session = Session(
        id=expiring_session.id, user_id=user.id, expires_at=now + timedelta(days=30)
    )
    cache.set(
        digest,
        CachedSession(
            user=auth_module.UserRead.model_validate(user),
            session_expires_at=expiring_session.expires_at,
        ),
    )
    result.scalar_one_or_none.side_effect = [expiring_session, refreshed_session]
    auth.db.get.return_value = user

    current = await auth.verify_session(token)

    assert current.refreshed is True
    assert current.session_expires_at == refreshed_session.expires_at
    assert auth.db.execute.await_count == 2
    auth.db.commit.assert_awaited_once()


async def test_logout_and_user_invalidation_clear_session_cache():
    cache = SessionCache(ttl_seconds=30)
    auth = AuthService(AsyncMock(spec=AsyncSession), make_settings(), session_cache=cache)
    result = Mock(spec=Result)
    auth.db.execute.return_value = result

    now = datetime.now(UTC)
    user = User(id=uuid4(), login="User", password_hash=await auth_module.hash_password(PASSWORD))
    user.created_at = now
    token_one = new_token()
    token_two = new_token()
    session_one = Session(id=uuid4(), user_id=user.id, expires_at=now + timedelta(days=20))
    session_two = Session(id=uuid4(), user_id=user.id, expires_at=now + timedelta(days=20))

    result.scalar_one_or_none.return_value = session_one
    auth.db.get.return_value = user
    await auth.verify_session(token_one)

    result.scalar_one_or_none.return_value = session_two
    await auth.verify_session(token_two)

    result.scalar_one_or_none.return_value = session_one.id
    await auth.logout(token_one)
    assert cache.get(token_hash(token_one), now) is None
    assert cache.get(token_hash(token_two), now) is not None

    result.scalar_one_or_none.return_value = session_two
    await auth.logout_all(token_two)
    assert cache.get(token_hash(token_two), now) is None

    result.scalar_one_or_none.return_value = session_two
    await auth.verify_session(token_two)
    assert cache.get(token_hash(token_two), now) is not None

    result.scalar_one_or_none.return_value = session_two
    await auth.change_password(token_two, PASSWORD, "brand new secure password")
    assert cache.get(token_hash(token_two), now) is None


async def test_concurrent_invalidation_prevents_stale_cache_write():
    cache = SessionCache(ttl_seconds=30)
    auth = AuthService(AsyncMock(spec=AsyncSession), make_settings(), session_cache=cache)
    result = Mock(spec=Result)
    auth.db.execute.return_value = result

    now = datetime.now(UTC)
    user = User(id=uuid4(), login="User", created_at=now)
    token = new_token()
    session = Session(id=uuid4(), user_id=user.id, expires_at=now + timedelta(days=20))
    result.scalar_one_or_none.return_value = session

    async def get_user_with_concurrent_logout(model, uid):
        cache.invalidate_token(token_hash(token))
        return user

    auth.db.get.side_effect = get_user_with_concurrent_logout

    await auth.verify_session(token)

    assert cache.get(token_hash(token), now) is None
