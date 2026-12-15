from typing import Any

from httpx import AsyncClient
from openapi_spec_validator import validate

from conftest import Clients
from lore_app.main import app


async def post(client: AsyncClient, path: str, payload: dict[str, Any]) -> Any:
    response = await client.post("/api/v1/" + path, json=payload)
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def make_event(client: AsyncClient, title: str, **fields: Any) -> dict[str, Any]:
    result = await post(client, "world-events", {"title": title, **fields})
    return dict(result)


async def test_health_and_contract(clients: Clients) -> None:
    trace = "1" * 32
    response = await clients.lore.get("/health", headers={"TraceId": trace})
    assert response.json()["data"]["status"] == "ok"
    assert response.headers["TraceId"] == trace
    missing = await clients.lore.get("/api/v1/not-found")
    assert missing.status_code == 404
    assert missing.json()["errors"][0]["code"] == "NotFoundHttpException"
    invalid = await clients.lore.post("/api/v1/characters", json={})
    assert invalid.status_code == 400
    assert invalid.json()["errors"][0]["code"] == "ValidationError"


def test_openapi() -> None:
    schema = app.openapi()
    assert schema["openapi"] == "3.0.3"
    validate(schema)


async def test_character_crud_profile_and_relationships(clients: Clients) -> None:
    a = await post(
        clients.lore, "characters", {"name": "Aster", "biography": "Explorer", "faction": "Guild"}
    )
    b = await post(clients.lore, "characters", {"name": "Mira", "type": "NPC"})
    result = await clients.lore.patch(
        f"/api/v1/characters/{a['id']}",
        json={
            "portrait_url": "https://example.com/portrait.png",
            "relationships": [{"target_id": b["id"], "label": "Ally"}],
        },
    )
    assert result.status_code == 200
    assert result.json()["data"]["relationships"][0]["target_id"] == b["id"]
    detail = (await clients.lore.get(f"/api/v1/characters/{a['id']}")).json()["data"]
    assert detail["biography"] == "Explorer" and detail["created_at"].endswith("Z")
    duplicate = await clients.lore.post("/api/v1/characters", json={"name": "Aster"})
    assert duplicate.status_code == 400
    assert (await clients.lore.delete(f"/api/v1/characters/{b['id']}")).json() == {"data": None}
    assert (await clients.lore.get(f"/api/v1/characters/{a['id']}")).json()["data"][
        "relationships"
    ] == []


async def test_pagination_cursor_and_offset(clients: Clients) -> None:
    for name in ("C", "A", "B"):
        await post(clients.lore, "characters", {"name": name})
    r = await clients.lore.post(
        "/api/v1/characters:search",
        json={"sort": ["name"], "pagination": {"type": "offset", "offset": 1, "limit": 1}},
    )
    assert r.json()["data"][0]["name"] == "B"
    assert r.json()["meta"]["pagination"]["total"] == 3
    r = await clients.lore.post(
        "/api/v1/characters:search",
        json={"pagination": {"type": "cursor", "limit": 1}, "sort": ["name"]},
    )
    assert r.json()["data"][0]["name"] == "A"
    cursor = r.json()["meta"]["pagination"]["next_cursor"]
    next_page = await clients.lore.post(
        "/api/v1/characters:search",
        json={"pagination": {"type": "cursor", "limit": 1, "cursor": cursor}, "sort": ["name"]},
    )
    assert next_page.json()["data"][0]["name"] == "B"


async def test_event_crud_cycles_and_invalid_participants(clients: Clients) -> None:
    a = await make_event(clients.lore, "A")
    b = await make_event(clients.lore, "B", parent_ids=[a["id"]])
    assert a["sort_order"] < b["sort_order"]
    url = f"/api/v1/world-events/{a['id']}"
    assert (await clients.lore.patch(url, json={"parent_ids": [b["id"]]})).status_code == 400
    assert (await clients.lore.patch(url, json={"parent_ids": [a["id"]]})).status_code == 400
    assert (
        await clients.lore.patch(url, json={"participants": [{"character_id": 999}]})
    ).status_code == 404
    updated = await clients.lore.patch(url, json={"description": "Description"})
    assert updated.json()["data"]["description"] == "Description"
    cleared = await clients.lore.patch(url, json={"description": None})
    assert cleared.json()["data"]["description"] is None
    assert (await clients.lore.delete(f"/api/v1/world-events/{b['id']}")).status_code == 200
    assert (await clients.lore.delete(f"/api/v1/world-events/{b['id']}")).status_code == 200


async def test_reorder_confirmation_and_dependency_removal(clients: Clients) -> None:
    a = await make_event(clients.lore, "A")
    b = await make_event(clients.lore, "B", parent_ids=[a["id"]])
    payload = {
        "items": [{"event_id": b["id"], "sort_order": 1}, {"event_id": a["id"], "sort_order": 2}]
    }
    r = await clients.lore.post("/api/v1/world-events:reorder", json=payload)
    assert r.status_code == 400
    error = r.json()["errors"][0]
    assert error["code"] == "DependencyRemovalConfirmationRequired"
    unchanged = await post(clients.lore, "world-events:timeline", {"limit": 100})
    assert [e["id"] for e in unchanged] == [a["id"], b["id"]]
    confirmed = {**payload, "confirmed_dependency_ids": error["meta"]["required_confirmation_ids"]}
    reorder = await post(clients.lore, "world-events:reorder", confirmed)
    assert reorder["ordered_event_ids"] == [b["id"], a["id"]]
    ordered = await post(clients.lore, "world-events:timeline", {"limit": 100})
    assert ordered[0]["parent_ids"] == []
    edge = await post(
        clients.lore, "event-dependencies", {"parent_id": b["id"], "child_id": a["id"]}
    )
    assert (await clients.lore.delete(f"/api/v1/event-dependencies/{edge['id']}")).json() == {
        "data": None
    }
    await post(
        clients.lore, "event-dependencies:remove", {"parent_id": b["id"], "child_id": a["id"]}
    )


async def test_consistency_missing_and_empty_participants(clients: Clients) -> None:
    c = await post(clients.lore, "characters", {"name": "Mira"})
    a = await make_event(
        clients.lore, "Appears", type="NPC_APPEAR", participants=[{"character_id": c["id"]}]
    )
    b = await make_event(
        clients.lore, "Quest", parent_ids=[a["id"]], participants=[{"character_id": c["id"]}]
    )
    result = await post(clients.lore, "world-events:check-consistency", {"creates": [b["id"]]})
    codes = {w["code"] for w in result["warnings"]}
    assert {"MISSING_PREREQUISITES", "UNMENTIONED_EVENT_PARTICIPANT"} <= codes
    result = await post(
        clients.lore,
        "world-events:check-consistency",
        {"creates": [a["id"], b["id"]], "participating_character_ids": [c["id"]]},
    )
    assert result["valid"]


async def test_transitive_requirements_and_unknown_reference(clients: Clients) -> None:
    a = await make_event(clients.lore, "A")
    b = await make_event(clients.lore, "B", parent_ids=[a["id"]])
    c = await make_event(clients.lore, "C", parent_ids=[b["id"]])
    result = await post(
        clients.lore,
        "world-events:check-consistency",
        {"requires": [b["id"]], "creates": [c["id"]]},
    )
    assert result["valid"]
    missing = await post(clients.lore, "world-events:check-consistency", {"references": [999]})
    assert missing["warnings"][0]["code"] == "UNKNOWN_REFERENCED_EVENT"


async def test_character_life_roles(clients: Clients) -> None:
    a = await post(clients.lore, "characters", {"name": "Aster"})
    b = await post(clients.lore, "characters", {"name": "Witness"})
    before = await make_event(clients.lore, "Before introduction")
    intro = await make_event(
        clients.lore, "Introduction", type="NPC_APPEAR", participants=[{"character_id": a["id"]}]
    )
    death = await make_event(
        clients.lore,
        "Death",
        type="CHARACTER_DEATH",
        parent_ids=[intro["id"]],
        participants=[
            {"character_id": a["id"], "role": "TARGET"},
            {"character_id": b["id"], "role": "WITNESS"},
        ],
    )
    result = await post(
        clients.lore,
        "world-events:check-consistency",
        {
            "requires": [death["id"]],
            "participating_character_ids": [a["id"], b["id"]],
        },
    )
    assert {w["code"] for w in result["warnings"]} == {"CHARACTER_ALREADY_DEAD"}
    assert [
        w["character_id"] for w in result["warnings"] if w["code"] == "CHARACTER_ALREADY_DEAD"
    ] == [a["id"]]
    early = await post(
        clients.lore,
        "world-events:check-consistency",
        {"requires": [before["id"]], "participating_character_ids": [a["id"]]},
    )
    assert early["warnings"][0]["code"] == "CHARACTER_NOT_YET_PRESENT"

    unplaced = await post(
        clients.lore, "world-events:check-consistency", {"participating_character_ids": [a["id"]]}
    )
    assert unplaced["valid"]


async def test_backstory_before_companion_join(clients: Clients) -> None:
    person = await post(clients.lore, "characters", {"name": "Companion"})
    past = await make_event(clients.lore, "Childhood", type="CHARACTER_BACKSTORY")
    await make_event(
        clients.lore,
        "Joins party",
        type="COMPANION_JOIN",
        participants=[{"character_id": person["id"], "role": "TARGET"}],
    )
    result = await post(
        clients.lore,
        "world-events:check-consistency",
        {"requires": [past["id"]], "participating_character_ids": [person["id"]]},
    )
    assert result["valid"]
