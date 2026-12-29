from fastapi import APIRouter, HTTPException, Response

from app.api.cookies import clear_session_cookie, set_session_cookie
from app.api.dependencies import (
    AuthServiceDep,
    CurrentSessionDep,
    SessionTokenDep,
    SettingsDep,
)
from app.schemas.auth import Credentials, PasswordChange
from app.schemas.user import UserRead
from app.services.auth import (
    AuthenticationRequiredError,
    InvalidCredentialsError,
    InvalidCurrentPasswordError,
    LoginAlreadyExistsError,
    RegistrationDisabledError,
)

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/register", status_code=201, response_model=UserRead)
async def register(body: Credentials, auth: AuthServiceDep):
    try:
        return await auth.register(body.login, body.password)
    except LoginAlreadyExistsError:
        raise HTTPException(status_code=409, detail="Login already taken") from None
    except RegistrationDisabledError:
        raise HTTPException(status_code=403, detail="Registration is disabled") from None


@router.post("/login", response_model=UserRead)
async def login(
    body: Credentials,
    response: Response,
    auth: AuthServiceDep,
    settings: SettingsDep,
):
    try:
        user, token = await auth.login(body.login, body.password)
        set_session_cookie(response, token, settings)
    except InvalidCredentialsError:
        raise HTTPException(status_code=401, detail="Invalid login or password") from None
    return user


@router.post("/logout", status_code=204)
async def logout(
    response: Response,
    auth: AuthServiceDep,
    token: SessionTokenDep,
    settings: SettingsDep,
):
    await auth.logout(token)
    clear_session_cookie(response, settings)


@router.post("/logout-all", status_code=204)
async def logout_all(
    response: Response,
    auth: AuthServiceDep,
    token: SessionTokenDep,
    settings: SettingsDep,
):
    try:
        await auth.logout_all(token)
        clear_session_cookie(response, settings)
    except AuthenticationRequiredError:
        raise HTTPException(status_code=401, detail="Authentication required") from None


@router.post("/change-password", status_code=204)
async def change_password(
    body: PasswordChange,
    response: Response,
    auth: AuthServiceDep,
    token: SessionTokenDep,
    settings: SettingsDep,
):
    try:
        await auth.change_password(token, body.current_password, body.new_password)
        clear_session_cookie(response, settings)
    except AuthenticationRequiredError:
        raise HTTPException(status_code=401, detail="Authentication required") from None
    except InvalidCurrentPasswordError:
        raise HTTPException(status_code=400, detail="Current password is incorrect") from None


@router.get("/me", response_model=UserRead)
async def me(current_session: CurrentSessionDep):
    return current_session.user
