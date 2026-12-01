from fastapi import Response

from app.core import config


def set_session_cookie(
    response: Response, token: str, max_age: int | None = None
) -> None:
    settings = config.get_settings()

    response.set_cookie(
        key=settings.cookie_name,
        value=token,
        max_age=settings.session_ttl_seconds if max_age is None else max_age,
        secure=not settings.allow_insecure_cookies,
        httponly=True,
        samesite="lax",
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    settings = config.get_settings()

    response.delete_cookie(
        key=settings.cookie_name,
        path="/",
        secure=not settings.allow_insecure_cookies,
        httponly=True,
        samesite="lax",
    )
