from collections.abc import AsyncGenerator
from typing import Any

from httpx import AsyncClient

from conftest import Clients
from story_app.api.v1.stories import get_story_manager
from story_app.clients.lore_client import LoreResult, LoreServiceClient
from story_app.core.contract import UpstreamServiceException
from story_app.main import app
from story_app.services.story_manager import StoryManager


async def post(client: AsyncClient, path: str, payload: dict[str, Any]) -> Any:
    response = await client.post("/api/v1/" + path, json=payload)
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def test_cross_service_warnings_rechecked_and_delete_guard(clients: Clients) -> None:
    c = await post(clients.lore, "characters", {"name": "Aster"})
    a = await post(
        clients.lore,
        "world-events",
        {
            "title": "Introduction",
            "type": "NPC_APPEAR",
            "participants": [{"character_id": c["id"]}],
        },
    )
    b = await post(
        clients.lore,
        "world-events",
        {"title": "Reveal", "parent_ids": [a["id"]], "participants": [{"character_id": c["id"]}]},
    )
    s = await post(
        clients.story,
        "stories",
        {
            "title": "Draft",
            "events": [{"event_id": b["id"], "role": "CREATES"}],
            "content": "Draft",
        },
    )
    codes = {w["code"] for w in s["warnings"]}
    assert {"MISSING_PREREQUISITES", "UNMENTIONED_EVENT_PARTICIPANT"} <= codes
    detail = (await clients.story.get(f"/api/v1/stories/{s['id']}")).json()["data"]
    assert detail["warnings"] and detail["canon_checked"]
    checks = await post(clients.story, "stories:check-all", {"limit": 100})
    assert checks[0]["warnings"]
    blocked = await clients.lore.delete(f"/api/v1/world-events/{b['id']}")
    assert blocked.status_code == 400
    assert blocked.json()["errors"][0]["meta"]["story_ids"] == [s["id"]]
    fixed = await clients.story.patch(
        f"/api/v1/stories/{s['id']}",
        json={
            "character_ids": [c["id"]],
            "events": [
                {"event_id": a["id"], "role": "REQUIRES"},
                {"event_id": b["id"], "role": "CREATES"},
            ],
        },
    )
    assert fixed.json()["data"]["warnings"] == []
    assert (await clients.lore.delete(f"/api/v1/characters/{c['id']}")).status_code == 400
    # A canon change revalidates the previously clean draft at read time.
    d = await post(clients.lore, "world-events", {"title": "Additional event"})
    await clients.lore.patch(
        f"/api/v1/world-events/{b['id']}", json={"parent_ids": [a["id"], d["id"]]}
    )
    detail = (await clients.story.get(f"/api/v1/stories/{s['id']}")).json()["data"]
    assert "MISSING_PREREQUISITES" in {w["code"] for w in detail["warnings"]}
    await clients.story.delete(f"/api/v1/stories/{s['id']}")
    assert (await clients.lore.delete(f"/api/v1/world-events/{b['id']}")).status_code == 200


async def test_offline_is_not_false_success(clients: Clients) -> None:
    class OfflineClient(LoreServiceClient):
        async def check_consistency(
            self,
            requires: list[int],
            creates: list[int],
            character_ids: list[int],
            references: list[int] | None = None,
        ) -> LoreResult:
            del requires, creates, character_ids, references
            raise UpstreamServiceException("Lore", "offline")

    original = app.dependency_overrides[get_story_manager]

    async def offline_manager() -> AsyncGenerator[StoryManager, None]:
        async for manager in original():
            manager.lore_client = OfflineClient()
            yield manager

    app.dependency_overrides[get_story_manager] = offline_manager
    try:
        s = await post(clients.story, "stories", {"title": "Offline", "content": "Draft"})
        assert not s["canon_checked"]
        assert s["warnings"][0]["code"] == "LORE_SERVICE_OFFLINE"
    finally:
        app.dependency_overrides[get_story_manager] = original


async def test_failed_update_keeps_original_file(clients: Clients) -> None:
    from pathlib import Path

    story = await post(clients.story, "stories", {"title": "Rollback", "content": "old text"})
    old_file = Path(story["file_path"])
    original = app.dependency_overrides[get_story_manager]

    async def failing_manager() -> AsyncGenerator[StoryManager, None]:
        async for manager in original():

            async def fail_commit() -> None:
                raise RuntimeError("Simulated database commit failure")

            manager.session.commit = fail_commit  # type: ignore[method-assign]
            yield manager

    app.dependency_overrides[get_story_manager] = failing_manager
    try:
        response = await clients.story.patch(
            f"/api/v1/stories/{story['id']}", json={"content": "new text"}
        )
        assert response.status_code == 500
    finally:
        app.dependency_overrides[get_story_manager] = original
    assert old_file.read_text(encoding="utf-8") == "old text"
    assert list(clients.storage.glob("*.txt")) == [old_file]
    detail = (await clients.story.get(f"/api/v1/stories/{story['id']}")).json()["data"]
    assert detail["content"] == "old text"


async def test_world_state_milestone_retained_after_simplification(clients: Clients) -> None:
    a = await post(clients.lore, "world-events", {"title": "First event", "type": "WORLD_STATE"})
    b = await post(clients.lore, "world-events", {"title": "Next event", "parent_ids": [a["id"]]})
    assert a["type"] == "WORLD_STATE"
    s = await post(
        clients.story,
        "stories",
        {"title": "Scene", "events": [{"event_id": b["id"], "role": "CREATES"}]},
    )
    assert "MISSING_PREREQUISITES" in {w["code"] for w in s["warnings"]}
    assert "fact_requirements" not in s
    result = await clients.story.patch(
        f"/api/v1/stories/{s['id']}",
        json={
            "events": [
                {"event_id": a["id"], "role": "REQUIRES"},
                {"event_id": b["id"], "role": "CREATES"},
            ]
        },
    )
    assert result.status_code == 200
    assert not result.json()["data"]["warnings"]
    assert (await clients.lore.post("/api/v1/world-facts:search", json={})).status_code == 404
    lore_schema = (await clients.lore.get("/openapi.json")).json()
    story_schema = (await clients.story.get("/openapi.json")).json()
    assert not any("world-facts" in route for route in lore_schema["paths"])
    assert "FactRequirement" not in lore_schema["components"]["schemas"]
    assert "FactRequirement" not in story_schema["components"]["schemas"]
