from fastapi import APIRouter, Depends
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from lore_app.core.contract import (
    ERROR_RESPONSES,
    ApiError,
    ConflictException,
    DataResponse,
    ErrorCode,
    Page,
    ResourceNotFoundException,
    SearchRequest,
    paginate,
    sort_rows,
)
from lore_app.core.database import get_db
from lore_app.models.entities import (
    Character,
    EventDependency,
    EventParticipant,
    WorldEvent,
)
from lore_app.schemas.dto import (
    DependencyCreate,
    DependencyResponse,
    ParticipantInput,
    ParticipantResponse,
    ReorderEventsRequest,
    ReorderResponse,
    WorldEventCreate,
    WorldEventFilter,
    WorldEventResponse,
    WorldEventUpdate,
)
from lore_app.services.graph_manager import DependencyGraphManager
from lore_app.services.story_usage import ensure_unused

router = APIRouter(tags=["World Events"], responses=ERROR_RESPONSES)


def _to_event_response(event: WorldEvent) -> WorldEventResponse:
    return WorldEventResponse(
        id=event.id,
        title=event.title,
        type=event.type,
        description=event.description,
        sort_order=event.sort_order,
        created_at=event.created_at,
        parent_ids=sorted(e.parent_id for e in event.parent_edges),
        child_ids=sorted(e.child_id for e in event.child_edges),
        participants=[
            ParticipantResponse(
                character_id=p.character_id,
                character_name=p.character.name if p.character else "",
                role=p.role,
            )
            for p in event.participants
        ],
    )


async def _all(db: AsyncSession) -> list[WorldEvent]:
    result = await db.scalars(
        select(WorldEvent)
        .options(
            selectinload(WorldEvent.participants).selectinload(EventParticipant.character),
            selectinload(WorldEvent.parent_edges),
            selectinload(WorldEvent.child_edges),
        )
        .execution_options(populate_existing=True)
    )
    return list(result.all())


async def _graph(
    db: AsyncSession,
) -> tuple[list[WorldEvent], list[EventDependency], DependencyGraphManager]:
    rows = list((await db.scalars(select(WorldEvent).order_by(WorldEvent.id))).all())
    deps = list((await db.scalars(select(EventDependency))).all())
    manager = DependencyGraphManager()
    manager.build_from_dependencies([r.id for r in rows], [(d.parent_id, d.child_id) for d in deps])
    return rows, deps, manager


async def canonical_responses(db: AsyncSession) -> list[WorldEventResponse]:
    rows, _, graph = await _graph(db)
    order = graph.topological_sort(sort_keys={r.id: r.sort_order for r in rows})
    lookup = {r.id: r for r in await _all(db)}
    # Canonical rank is the single ordering displayed by all clients, including legacy data.
    output = []
    for rank, eid in enumerate(order, 1):
        if eid in lookup:
            item = _to_event_response(lookup[eid])
            item.sort_order = rank
            output.append(item)
    return output


async def _normalize(db: AsyncSession) -> None:
    rows, _, graph = await _graph(db)
    lookup = {r.id: r for r in rows}
    for rank, eid in enumerate(
        graph.topological_sort(sort_keys={r.id: r.sort_order for r in rows}), 1
    ):
        if eid in lookup:
            lookup[eid].sort_order = rank
    await db.flush()


async def _get(db: AsyncSession, event_id: int) -> WorldEvent:
    item = await db.get(WorldEvent, event_id)
    if item is None:
        raise ResourceNotFoundException("WorldEvent", event_id)
    return item


async def _validate_participants(db: AsyncSession, participants: list[ParticipantInput]) -> None:
    ids = [p.character_id for p in participants]
    if len(ids) != len(set(ids)):
        raise ApiError("A character can participate in an event only once")
    for cid in ids:
        if await db.get(Character, cid) is None:
            raise ResourceNotFoundException("Character", cid)


async def _validate_parents(
    db: AsyncSession, parents: list[int], event_id: int | None = None
) -> None:
    if len(parents) != len(set(parents)):
        raise ApiError("Duplicate prerequisite events")
    if event_id in parents:
        raise ConflictException("An event cannot depend on itself")
    for parent in parents:
        await _get(db, parent)


async def _response(db: AsyncSession, event_id: int) -> WorldEventResponse:
    for item in await canonical_responses(db):
        if item.id == event_id:
            return item
    raise ResourceNotFoundException("WorldEvent", event_id)


@router.post("/world-events", response_model=DataResponse[WorldEventResponse])
async def create_world_event(
    payload: WorldEventCreate, db: AsyncSession = Depends(get_db)
) -> DataResponse[WorldEventResponse]:
    if await db.scalar(select(WorldEvent.id).where(WorldEvent.title == payload.title)) is not None:
        raise ConflictException("World event with this title already exists")
    await _validate_parents(db, payload.parent_ids)
    await _validate_participants(db, payload.participants)
    await _normalize(db)
    rows = list((await db.scalars(select(WorldEvent))).all())
    event = WorldEvent(
        title=payload.title,
        type=payload.type,
        description=payload.description,
        sort_order=max((r.sort_order for r in rows), default=0) + 1,
    )
    db.add(event)
    await db.flush()
    db.add_all([EventDependency(parent_id=pid, child_id=event.id) for pid in payload.parent_ids])
    db.add_all(
        [
            EventParticipant(event_id=event.id, character_id=p.character_id, role=p.role)
            for p in payload.participants
        ]
    )
    await db.flush()
    result = await _response(db, event.id)
    await db.commit()
    return DataResponse(data=result)


@router.post("/world-events:search", response_model=Page[WorldEventResponse])
async def search_world_events(
    payload: SearchRequest[WorldEventFilter], db: AsyncSession = Depends(get_db)
) -> Page[WorldEventResponse]:
    f = payload.filter or WorldEventFilter()
    rows = await canonical_responses(db)
    if f.type is not None:
        rows = [e for e in rows if e.type == f.type]
    if f.character_id is not None:
        rows = [e for e in rows if any(p.character_id == f.character_id for p in e.participants)]
    if f.id is not None:
        rows = [e for e in rows if e.id in f.id]
    if f.query:
        rows = [
            e for e in rows if f.query.casefold() in f"{e.title} {e.description or ''}".casefold()
        ]
    sort_rows(
        rows,
        payload.sort,
        {"id", "title", "type", "sort_order", "created_at"},
        ["sort_order", "id"],
    )
    return paginate(rows, payload.pagination, lambda e: e.id)


@router.get("/world-events/{event_id}", response_model=DataResponse[WorldEventResponse])
async def get_world_event(
    event_id: int, db: AsyncSession = Depends(get_db)
) -> DataResponse[WorldEventResponse]:
    return DataResponse(data=await _response(db, event_id))


@router.patch("/world-events/{event_id}", response_model=DataResponse[WorldEventResponse])
async def update_world_event(
    event_id: int, payload: WorldEventUpdate, db: AsyncSession = Depends(get_db)
) -> DataResponse[WorldEventResponse]:
    event = await _get(db, event_id)
    if payload.title is not None:
        existing = await db.scalar(
            select(WorldEvent.id).where(
                WorldEvent.title == payload.title, WorldEvent.id != event_id
            )
        )
        if existing is not None:
            raise ConflictException("World event with this title already exists")
        event.title = payload.title
    if payload.type is not None:
        event.type = payload.type
    if "description" in payload.model_fields_set:
        event.description = payload.description
    if payload.participants is not None:
        await _validate_participants(db, payload.participants)
        await db.execute(delete(EventParticipant).where(EventParticipant.event_id == event_id))
        db.add_all(
            [
                EventParticipant(event_id=event_id, character_id=p.character_id, role=p.role)
                for p in payload.participants
            ]
        )
    if payload.parent_ids is not None:
        await _validate_parents(db, payload.parent_ids, event_id)
        rows, deps, _ = await _graph(db)
        graph = DependencyGraphManager()
        graph.build_from_dependencies(
            [e.id for e in rows],
            [(d.parent_id, d.child_id) for d in deps if d.child_id != event_id]
            + [(pid, event_id) for pid in payload.parent_ids],
        )
        await db.execute(delete(EventDependency).where(EventDependency.child_id == event_id))
        db.add_all(
            [EventDependency(parent_id=pid, child_id=event_id) for pid in payload.parent_ids]
        )
    await db.flush()
    await _normalize(db)
    result = await _response(db, event_id)
    await db.commit()
    return DataResponse(data=result)


@router.delete("/world-events/{event_id}", response_model=DataResponse[None])
async def delete_world_event(
    event_id: int, db: AsyncSession = Depends(get_db)
) -> DataResponse[None]:
    event = await db.get(WorldEvent, event_id)
    if event is not None:
        await ensure_unused(event_id=event_id)
        await db.delete(event)
        await db.flush()
        await _normalize(db)
        await db.commit()
    return DataResponse(data=None)


@router.post("/event-dependencies", response_model=DataResponse[DependencyResponse])
async def add_dependency(
    payload: DependencyCreate, db: AsyncSession = Depends(get_db)
) -> DataResponse[DependencyResponse]:
    await _validate_parents(db, [payload.parent_id], payload.child_id)
    await _get(db, payload.child_id)
    existing = await db.scalar(
        select(EventDependency).where(
            EventDependency.parent_id == payload.parent_id,
            EventDependency.child_id == payload.child_id,
        )
    )
    if existing is None:
        _, _, graph = await _graph(db)
        graph.validate_new_edge(payload.parent_id, payload.child_id)
        existing = EventDependency(parent_id=payload.parent_id, child_id=payload.child_id)
        db.add(existing)
        await db.flush()
        await _normalize(db)
    result = DependencyResponse.model_validate(existing)
    await db.commit()
    return DataResponse(data=result)


@router.post("/event-dependencies:remove", response_model=DataResponse[None])
async def delete_dependency(
    payload: DependencyCreate, db: AsyncSession = Depends(get_db)
) -> DataResponse[None]:
    await db.execute(
        delete(EventDependency).where(
            EventDependency.parent_id == payload.parent_id,
            EventDependency.child_id == payload.child_id,
        )
    )
    await _normalize(db)
    await db.commit()
    return DataResponse(data=None)


@router.delete("/event-dependencies/{dependency_id}", response_model=DataResponse[None])
async def delete_dependency_by_id(
    dependency_id: int, db: AsyncSession = Depends(get_db)
) -> DataResponse[None]:
    dep = await db.get(EventDependency, dependency_id)
    if dep is not None:
        await db.delete(dep)
        await db.flush()
        await _normalize(db)
        await db.commit()
    return DataResponse(data=None)


@router.post("/world-events:reorder", response_model=DataResponse[ReorderResponse])
async def reorder_world_events(
    payload: ReorderEventsRequest, db: AsyncSession = Depends(get_db)
) -> DataResponse[ReorderResponse]:
    rows, deps, graph = await _graph(db)
    by_id = {e.id: e for e in rows}
    ids = [item.event_id for item in payload.items]
    confirmed = set(payload.confirmed_dependency_ids)
    if len(ids) != len(set(ids)) or len(confirmed) != len(payload.confirmed_dependency_ids):
        raise ApiError("Duplicate event IDs or confirmation IDs")
    for eid in ids:
        if eid not in by_id:
            raise ResourceNotFoundException("WorldEvent", eid)
    order = graph.topological_sort(sort_keys={e.id: e.sort_order for e in rows})
    proposed = {eid: i for i, eid in enumerate(order, 1)}
    proposed.update({i.event_id: i.sort_order for i in payload.items})
    sorted_ids = sorted(proposed, key=lambda eid: (proposed[eid], eid))
    rank = {eid: i for i, eid in enumerate(sorted_ids, 1)}
    conflicts = [d for d in deps if rank[d.parent_id] >= rank[d.child_id]]
    conflict_ids = {d.id for d in conflicts}
    if confirmed != conflict_ids:
        raise ApiError(
            "Proposed order conflicts with dependencies. Confirm the exact links to remove.",
            ErrorCode.STALE_CONFIRMATION if confirmed else ErrorCode.CONFIRMATION,
            meta={
                "dependencies": [
                    {
                        "dependency_id": d.id,
                        "parent_id": d.parent_id,
                        "child_id": d.child_id,
                        "parent_title": by_id[d.parent_id].title,
                        "child_title": by_id[d.child_id].title,
                    }
                    for d in conflicts
                ],
                "required_confirmation_ids": sorted(conflict_ids),
            },
        )
    for d in conflicts:
        await db.delete(d)
    for eid, position in rank.items():
        by_id[eid].sort_order = position
    await db.flush()
    result = ReorderResponse(
        ordered_event_ids=sorted_ids, removed_dependency_ids=sorted(conflict_ids)
    )
    await db.commit()
    return DataResponse(data=result)
