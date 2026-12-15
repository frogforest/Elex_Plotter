from fastapi import APIRouter, Depends
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from story_app.core.contract import (
    ERROR_RESPONSES,
    ApiError,
    DataResponse,
    Page,
    Pagination,
    ResourceNotFoundException,
    SearchRequest,
    paginate,
)
from story_app.core.database import get_db
from story_app.models.entities import Story, StoryCharacter, StoryEvent
from story_app.schemas.dto import (
    StoryCheckRequest,
    StoryCheckResponse,
    StoryCreate,
    StoryDetailResponse,
    StoryFilter,
    StoryOrderItem,
    StoryReorderRequest,
    StoryResponse,
    StoryUpdate,
    UsageRequest,
    UsageResponse,
)
from story_app.services.search_engine import SearchEngine
from story_app.services.story_manager import StoryManager
from story_app.services.story_order import reorder_story

router = APIRouter(tags=["Stories"], responses=ERROR_RESPONSES)


def get_story_manager(db: AsyncSession = Depends(get_db)) -> StoryManager:
    return StoryManager(session=db)


@router.post(
    "/stories",
    response_model=DataResponse[StoryResponse],
    description="Each milestone accepts at most one source story (CREATES). A duplicate is rejected with Conflict (400). Ordinary stories are appended, while a source is fixed at position zero.",
)
async def create_story(
    payload: StoryCreate, manager: StoryManager = Depends(get_story_manager)
) -> DataResponse[StoryResponse]:
    return DataResponse(data=await manager.create_story(payload))


@router.post("/stories:search", response_model=Page[StoryResponse])
async def list_stories(
    payload: SearchRequest[StoryFilter], db: AsyncSession = Depends(get_db)
) -> Page[StoryResponse]:
    return await SearchEngine(db).search_stories(payload)


@router.post(
    "/stories:reorder",
    response_model=DataResponse[list[StoryOrderItem]],
    description="Atomically swap two adjacent ordinary stories in the same Chronicle milestone. Source stories remain pinned at position zero.",
)
async def reorder_stories(
    payload: StoryReorderRequest, db: AsyncSession = Depends(get_db)
) -> DataResponse[list[StoryOrderItem]]:
    return DataResponse(data=await reorder_story(db, payload))


@router.post("/stories:check", response_model=DataResponse[StoryCheckResponse])
async def check_story(
    payload: StoryCheckRequest, manager: StoryManager = Depends(get_story_manager)
) -> DataResponse[StoryCheckResponse]:
    return DataResponse(data=await manager.check(payload))


@router.post("/stories:check-all", response_model=Page[StoryResponse])
async def check_all_stories(
    pagination: Pagination, manager: StoryManager = Depends(get_story_manager)
) -> Page[StoryResponse]:
    stories = list(
        (
            await manager.session.scalars(
                select(Story)
                .options(selectinload(Story.characters), selectinload(Story.events))
                .order_by(Story.sort_order, Story.id)
            )
        ).all()
    )
    rows = [await manager.to_response(story) for story in stories]
    page = paginate(rows, pagination, lambda s: s.id)
    page.data = await manager.check_many(page.data)
    return page


@router.post("/stories:usage", response_model=DataResponse[UsageResponse])
async def story_usage(
    payload: UsageRequest, db: AsyncSession = Depends(get_db)
) -> DataResponse[UsageResponse]:
    predicates = []
    if payload.character_id is not None:
        predicates.append(Story.characters.any(StoryCharacter.character_id == payload.character_id))
    if payload.event_id is not None:
        predicates.extend(
            [
                Story.primary_event_id == payload.event_id,
                Story.events.any(StoryEvent.event_id == payload.event_id),
            ]
        )
    if not predicates:
        raise ApiError("At least one resource id is required")
    ids = list(
        (await db.scalars(select(Story.id).where(or_(*predicates)).order_by(Story.id))).all()
    )
    return DataResponse(data=UsageResponse(story_ids=ids))


@router.get("/stories/{story_id}", response_model=DataResponse[StoryDetailResponse])
async def get_story_by_id(
    story_id: int, manager: StoryManager = Depends(get_story_manager)
) -> DataResponse[StoryDetailResponse]:
    story = await manager.get_story_detail(story_id)
    if story is None:
        raise ResourceNotFoundException("Story", story_id)
    return DataResponse(data=story)


@router.patch(
    "/stories/{story_id}",
    response_model=DataResponse[StoryResponse],
    description="An existing source may be edited; a new CREATES link to an occupied milestone is rejected with Conflict (400). Removing CREATES frees that milestone. The server manages story positions.",
)
async def update_story_by_id(
    story_id: int, payload: StoryUpdate, manager: StoryManager = Depends(get_story_manager)
) -> DataResponse[StoryResponse]:
    updated = await manager.update_story(story_id, payload)
    if updated is None:
        raise ResourceNotFoundException("Story", story_id)
    return DataResponse(data=updated)


@router.delete("/stories/{story_id}", response_model=DataResponse[None])
async def delete_story_by_id(
    story_id: int, manager: StoryManager = Depends(get_story_manager)
) -> DataResponse[None]:
    await manager.delete_story(story_id)
    return DataResponse(data=None)
