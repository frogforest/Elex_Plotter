from pathlib import Path
from typing import Any

from httpx import AsyncClient
from openapi_spec_validator import validate

from conftest import Clients
from story_app.main import app
from story_app.services.file_storage import FileStorageManager


async def post(client: AsyncClient, path: str, payload: dict[str, Any]) -> Any:
    response = await client.post("/api/v1/" + path, json=payload)
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_openapi_story() -> None:
    schema = app.openapi()
    assert schema["openapi"] == "3.0.3"
    validate(schema)


async def test_file_storage_legacy_and_immutable_versions(tmp_path: Path) -> None:
    storage = FileStorageManager(str(tmp_path))
    legacy = tmp_path / "story_1.txt"
    legacy.write_text("Старый файл", encoding="utf-8")
    assert await storage.read_story_text(".\\storage\\texts\\story_1.txt") == "Старый файл"
    path = await storage.save_story_text(1, "Новая версия\n")
    assert path != str(legacy)
    assert await storage.read_story_text(path) == "Новая версия\n"
    assert legacy.read_text(encoding="utf-8") == "Старый файл"
    await storage.delete_story_text(path)
    assert await storage.read_story_text(path) is None


async def test_create_fetch_update_delete(clients: Clients) -> None:
    c = await post(clients.lore, "characters", {"name": "Mira"})
    e = await post(clients.lore, "world-events", {"title": "Milestone"})
    s = await post(
        clients.story,
        "stories",
        {
            "title": "Chapter",
            "summary": "Summary",
            "content": "  Текст\n",
            "primary_event_id": e["id"],
            "character_ids": [c["id"]],
        },
    )
    path = Path(s["file_path"])
    assert path.read_text(encoding="utf-8") == "  Текст\n"
    assert path.parent == clients.storage
    detail = (await clients.story.get(f"/api/v1/stories/{s['id']}")).json()["data"]
    assert detail["content"] == "  Текст\n" and detail["canon_checked"]
    update = await clients.story.patch(
        f"/api/v1/stories/{s['id']}",
        json={"content": "Other", "summary": None, "primary_event_id": None},
    )
    assert update.status_code == 200, update.text
    new_path = Path(update.json()["data"]["file_path"])
    assert update.json()["data"]["primary_event_id"] is None
    assert update.json()["data"]["summary"] is None
    assert new_path.read_text(encoding="utf-8") == "Other" and not path.exists()
    assert (await clients.story.delete(f"/api/v1/stories/{s['id']}")).json() == {"data": None}
    assert not new_path.exists()
    assert (await clients.story.delete(f"/api/v1/stories/{s['id']}")).status_code == 200
    assert (await clients.story.get(f"/api/v1/stories/{s['id']}")).status_code == 404


async def test_search_text_index_refresh_and_filters(clients: Clients) -> None:
    c = await post(clients.lore, "characters", {"name": "Mira"})
    e = await post(clients.lore, "world-events", {"title": "Event"})
    a = await post(
        clients.story,
        "stories",
        {
            "title": "Evening",
            "content": "ЭЛИАС нашёл древнюю карту.",
            "primary_event_id": e["id"],
            "character_ids": [c["id"]],
        },
    )
    await post(clients.story, "stories", {"title": "Other", "content": "Another text"})
    req = {
        "filter": {
            "query": "элиас древнюю",
            "character_id": c["id"],
            "event_id": e["id"],
            "role": "REQUIRES",
        },
        "pagination": {"type": "offset", "limit": 20},
    }
    r = await clients.story.post("/api/v1/stories:search", json=req)
    assert r.status_code == 200, r.text
    assert r.json()["meta"]["pagination"]["total"] == 1
    assert "ЭЛИАС" in r.json()["data"][0]["search_excerpt"]
    # Files edited directly on disk must be reindexed without a story PATCH.
    Path(a["file_path"]).write_text("Обновлённый текст: маяк", encoding="utf-8")
    assert (await post(clients.story, "stories:search", {"filter": {"query": "древнюю"}})) == []
    assert len(await post(clients.story, "stories:search", {"filter": {"query": "МАЯК"}})) == 1
    assert len(await post(clients.story, "stories:search", {"filter": {"query": "як"}})) == 1
    assert (
        len(
            await post(
                clients.story, "stories:search", {"filter": {"query": Path(a["file_path"]).name}}
            )
        )
        == 1
    )
    assert (await clients.story.delete(f"/api/v1/stories/{a['id']}")).status_code == 200
    assert (await post(clients.story, "stories:search", {"filter": {"query": "маяк"}})) == []


async def test_unknown_new_reference_rejected(clients: Clients) -> None:
    response = await clients.story.post(
        "/api/v1/stories",
        json={"title": "Invalid", "events": [{"event_id": 999, "role": "REFERENCES"}]},
    )
    assert response.status_code == 400
    assert response.json()["errors"][0]["meta"]["warnings"][0]["code"] == "UNKNOWN_REFERENCED_EVENT"
    assert not (await post(clients.story, "stories:search", {}))


async def test_duplicate_links_no_file_created(clients: Clients) -> None:
    e = await post(clients.lore, "world-events", {"title": "Event"})
    response = await clients.story.post(
        "/api/v1/stories",
        json={
            "title": "Invalid",
            "content": "not saved",
            "events": [{"event_id": e["id"]}, {"event_id": e["id"]}],
        },
    )
    assert response.status_code == 400
    assert not list(clients.storage.glob("*.txt"))


async def test_missing_text_warning(clients: Clients) -> None:
    s = await post(clients.story, "stories", {"title": "Missing", "content": "old"})
    Path(s["file_path"]).unlink()
    detail = (await clients.story.get(f"/api/v1/stories/{s['id']}")).json()["data"]
    assert detail["content"] is None
    assert any(w["code"] == "STORY_FILE_MISSING" for w in detail["warnings"])


async def test_only_one_source_per_milestone(clients: Clients) -> None:
    first = await post(clients.lore, "world-events", {"title": "First"})
    second = await post(clients.lore, "world-events", {"title": "Second"})
    source_link = {"event_id": first["id"], "role": "CREATES"}
    other_link = {"event_id": second["id"], "role": "CREATES"}
    source = await post(
        clients.story,
        "stories",
        {"title": "Source", "content": "Original", "events": [source_link, other_link]},
    )
    other = await post(
        clients.story,
        "stories",
        {"title": "Regular", "content": "Regular", "primary_event_id": first["id"]},
    )
    before = set(clients.storage.glob("*.txt"))
    duplicate = await clients.story.post(
        "/api/v1/stories",
        json={"title": "Duplicate", "content": "Not saved", "events": [other_link]},
    )
    assert duplicate.status_code == 400
    assert duplicate.json()["errors"][0]["code"] == "Conflict"
    assert duplicate.json()["errors"][0]["meta"]["source_story_ids"] == [source["id"]]
    assert set(clients.storage.glob("*.txt")) == before
    changed = await clients.story.patch(
        f"/api/v1/stories/{other['id']}", json={"events": [source_link], "content": "Not saved"}
    )
    assert changed.status_code == 400
    assert set(clients.storage.glob("*.txt")) == before
    assert (await clients.story.get(f"/api/v1/stories/{other['id']}")).json()["data"][
        "content"
    ] == "Regular"
    # Editing the original (including its unchanged links) remains legal.
    edited = await clients.story.patch(
        f"/api/v1/stories/{source['id']}",
        json={"title": "Edited", "events": [source_link, other_link]},
    )
    assert edited.status_code == 200
    # Removing CREATES frees only that milestone.
    assert (
        await clients.story.patch(f"/api/v1/stories/{source['id']}", json={"events": [other_link]})
    ).status_code == 200
    assert (
        await clients.story.patch(f"/api/v1/stories/{other['id']}", json={"events": [source_link]})
    ).status_code == 200
    assert (await clients.story.delete(f"/api/v1/stories/{source['id']}")).status_code == 200
    replacement = await post(
        clients.story, "stories", {"title": "Replacement", "events": [other_link]}
    )
    assert replacement["events"] == [other_link]


def test_source_index_upgrade_preserves_legacy_records() -> None:
    import pytest
    from sqlalchemy import create_engine, text
    from sqlalchemy.exc import IntegrityError

    from story_app.core.database import Base
    from story_app.main import ensure_source_index
    from story_app.models.entities import SOURCE_INDEX

    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        Base.metadata.create_all(conn)
        SOURCE_INDEX.drop(conn)
        conn.execute(
            text("INSERT INTO stories(id,title,sort_order) VALUES (1,'First',0),(2,'Second',0)")
        )
        conn.execute(
            text(
                "INSERT INTO story_events(story_id,event_id,role) VALUES (1,1,'CREATES'),(2,1,'CREATES')"
            )
        )
        ensure_source_index(conn)
        assert conn.execute(text("SELECT COUNT(*) FROM story_events")).scalar() == 2
        conn.execute(text("UPDATE story_events SET role='REFERENCES' WHERE story_id=2"))
        ensure_source_index(conn)
        ensure_source_index(conn)
        with pytest.raises(IntegrityError):
            conn.execute(text("UPDATE story_events SET role='CREATES' WHERE story_id=2"))
        assert conn.execute(text("SELECT COUNT(*) FROM story_events")).scalar() == 2
    engine.dispose()
