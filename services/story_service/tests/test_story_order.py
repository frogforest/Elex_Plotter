from pathlib import Path
from typing import Any

from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from conftest import Clients
from story_app.core.database import Base
from story_app.services.story_order import lock_story_order, normalize_story_order


async def post(client: AsyncClient, path: str, payload: dict[str, Any]) -> Any:
    response = await client.post("/api/v1/" + path, json=payload)
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def test_order_is_per_milestone_and_sources_are_pinned(clients: Clients) -> None:
    first = await post(clients.lore, "world-events", {"title": "First"})
    second = await post(clients.lore, "world-events", {"title": "Second"})
    e, f = first["id"], second["id"]
    a = await post(
        clients.story,
        "stories",
        {"title": "A", "primary_event_id": e, "content": "A", "sort_order": 0},
    )
    b = await post(
        clients.story,
        "stories",
        {"title": "B", "events": [{"event_id": e, "role": "REFERENCES"}], "sort_order": 0},
    )
    c = await post(clients.story, "stories", {"title": "C", "primary_event_id": e, "sort_order": 0})
    other = await post(clients.story, "stories", {"title": "Other", "primary_event_id": f})
    source = await post(
        clients.story,
        "stories",
        {
            "title": "Source",
            "events": [{"event_id": e, "role": "CREATES"}, {"event_id": f, "role": "CREATES"}],
            "sort_order": 56,
        },
    )
    assert [
        a["sort_order"],
        b["sort_order"],
        c["sort_order"],
        other["sort_order"],
        source["sort_order"],
    ] == [1, 2, 3, 1, 0]
    assert b["chronicle_event_ids"] == [e]
    assert source["chronicle_event_ids"] == [e, f]

    async def positions() -> dict[int, int]:
        rows = await post(clients.story, "stories:search", {})
        return {row["id"]: row["sort_order"] for row in rows}

    before = await positions()
    for sid, nid in [
        (a["id"], c["id"]),
        (a["id"], other["id"]),
        (a["id"], source["id"]),
        (source["id"], b["id"]),
    ]:
        response = await clients.story.post(
            "/api/v1/stories:reorder", json={"event_id": e, "story_id": sid, "neighbor_id": nid}
        )
        assert response.status_code == 400
        assert response.json()["errors"][0]["code"] == "Conflict"
    assert await positions() == before

    swapped = await post(
        clients.story,
        "stories:reorder",
        {"event_id": e, "story_id": b["id"], "neighbor_id": a["id"]},
    )
    assert [(row["id"], row["sort_order"]) for row in swapped] == [
        (b["id"], 1),
        (a["id"], 2),
        (c["id"], 3),
    ]
    assert await positions() == {
        b["id"]: 1,
        a["id"]: 2,
        c["id"]: 3,
        other["id"]: 1,
        source["id"]: 0,
    }
    assert Path(a["file_path"]).read_text(encoding="utf-8") == "A"

    # Edits to ordinary metadata, including obsolete manual order, leave order alone.
    r = await clients.story.patch(
        f"/api/v1/stories/{a['id']}", json={"title": "A edited", "sort_order": 0}
    )
    assert r.status_code == 200
    assert r.json()["data"]["sort_order"] == 2
    new = await post(clients.story, "stories", {"title": "D", "primary_event_id": e})
    assert new["sort_order"] == 4
    # Transferring a story appends it to its new group, and compacts the old one.
    r = await clients.story.patch(f"/api/v1/stories/{a['id']}", json={"primary_event_id": f})
    assert r.status_code == 200 and r.json()["data"]["sort_order"] == 2
    assert await positions() == {
        b["id"]: 1,
        c["id"]: 2,
        new["id"]: 3,
        other["id"]: 1,
        a["id"]: 2,
        source["id"]: 0,
    }
    assert (await clients.story.delete(f"/api/v1/stories/{c['id']}")).status_code == 200
    assert (await positions())[new["id"]] == 2
    # Making a normal story a source after removing the old source pins it at zero.
    assert (await clients.story.delete(f"/api/v1/stories/{source['id']}")).status_code == 200
    r = await clients.story.patch(
        f"/api/v1/stories/{new['id']}", json={"events": [{"event_id": e, "role": "CREATES"}]}
    )
    assert r.status_code == 200 and r.json()["data"]["sort_order"] == 0
    r = await clients.story.patch(f"/api/v1/stories/{new['id']}", json={"events": []})
    assert r.status_code == 200 and r.json()["data"]["sort_order"] == 2


async def test_order_migration_is_idempotent_and_keeps_old_relative_order(tmp_path: Path) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'legacy.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(
            text(
                "INSERT INTO stories(id,title,primary_event_id,sort_order) VALUES "
                "(1,'first',1,0),(2,'second',1,0),(3,'source',1,9),(4,'other',2,0),(5,'last',1,9)"
            )
        )
        await conn.execute(
            text("INSERT INTO story_events(story_id,event_id,role) VALUES (3,1,'CREATES')")
        )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    for _ in range(2):
        async with maker() as session:
            await lock_story_order(session)
            await normalize_story_order(session)
            await session.commit()
            result = (
                await session.execute(text("SELECT id,title,sort_order FROM stories ORDER BY id"))
            ).all()
            assert list(result) == [
                (1, "first", 1),
                (2, "second", 2),
                (3, "source", 0),
                (4, "other", 1),
                (5, "last", 3),
            ]
    await engine.dispose()
