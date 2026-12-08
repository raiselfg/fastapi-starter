import json
import logging
import urllib.request

from fastapi import BackgroundTasks
from starlette.concurrency import run_in_threadpool

from app.core.config import Settings

logger = logging.getLogger(__name__)


def _post_revalidation(url: str, secret: str, tags: tuple[str, ...]) -> None:
    payload = json.dumps({"tags": list(tags)}).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-Revalidate-Secret": secret,
        },
    )
    with urllib.request.urlopen(request, timeout=3):
        return


async def revalidate_web_tags(url: str, secret: str, tags: tuple[str, ...]) -> None:
    try:
        await run_in_threadpool(_post_revalidation, url, secret, tags)
    except Exception as exc:
        logger.warning("Web cache revalidation failed for %s: %s", tags, exc)


def schedule_revalidation(
    background_tasks: BackgroundTasks, settings: Settings, *tags: str
) -> None:
    if not tags or not settings.web_revalidate_url or not settings.web_revalidate_secret:
        return
    background_tasks.add_task(
        revalidate_web_tags,
        settings.web_revalidate_url,
        settings.web_revalidate_secret,
        tags,
    )
