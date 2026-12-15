import httpx

from lore_app.core.config import settings
from lore_app.core.contract import ApiError, ErrorCode, trace_headers


async def ensure_unused(*, event_id: int | None = None, character_id: int | None = None) -> None:
    """Do not delete referenced canon data; fail safely if Story is unavailable."""
    try:
        async with httpx.AsyncClient(timeout=3.0, trust_env=False) as client:
            response = await client.post(
                settings.STORY_SERVICE_URL.rstrip("/") + "/api/v1/stories:usage",
                json={"event_id": event_id, "character_id": character_id},
                headers=trace_headers(),
            )
            response.raise_for_status()
            ids = response.json()["data"]["story_ids"]
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise ApiError(
            "Story Service unavailable: cannot verify references. Delete cancelled.",
            ErrorCode.UPSTREAM,
            500,
        ) from exc
    if ids:
        raise ApiError(
            "Resource is used by stories. Remove their references before deleting it.",
            ErrorCode.RESOURCE_IN_USE,
            meta={"story_ids": ids},
        )
