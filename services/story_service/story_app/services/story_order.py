"""Persistent Chronicle order; a source is fixed at zero, ordinary texts start at one."""

from collections import defaultdict

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from story_app.core.contract import ConflictException
from story_app.models.entities import EventRole, Story
from story_app.schemas.dto import StoryOrderItem, StoryReorderRequest


def is_source(story: Story) -> bool:
    return any(link.role == EventRole.CREATES for link in story.events)


def chronicle_event_ids(story: Story) -> list[int]:
    """Source appears at all created milestones; other texts have one stable anchor."""
    created = sorted({e.event_id for e in story.events if e.role == EventRole.CREATES})
    if created:
        return created
    if story.primary_event_id is not None:
        return [story.primary_event_id]
    if story.events:
        return [min(story.events, key=lambda link: link.id).event_id]
    return []


def membership(story: Story) -> tuple[bool, tuple[int, ...]]:
    return is_source(story), tuple(chronicle_event_ids(story))


async def lock_story_order(session: AsyncSession) -> None:
    """Serialize story mutations at the database, including across browser windows."""
    if session.bind is not None:
        if session.bind.dialect.name == "sqlite":
            await session.execute(text("BEGIN IMMEDIATE"))
        elif session.bind.dialect.name == "postgresql":
            await session.execute(text("LOCK TABLE stories IN SHARE ROW EXCLUSIVE MODE"))


async def load_order_stories(session: AsyncSession) -> list[Story]:
    return list(
        (
            await session.scalars(
                select(Story)
                .options(selectinload(Story.events))
                .execution_options(populate_existing=True)
                .order_by(Story.sort_order, Story.id)
            )
        ).all()
    )


async def normalize_story_order(session: AsyncSession, append_id: int | None = None) -> None:
    """Preserve existing relative order, reserve 0 for sources, compact each group."""
    groups: dict[int | None, list[Story]] = defaultdict(list)
    for story in await load_order_stories(session):
        if is_source(story):
            story.sort_order = 0
        else:
            anchors = chronicle_event_ids(story)
            groups[anchors[0] if anchors else None].append(story)
    for stories in groups.values():
        if append_id is not None:
            stories.sort(key=lambda story: (story.id == append_id, story.sort_order, story.id))
        for position, story in enumerate(stories, 1):
            story.sort_order = position
    await session.flush()


async def reorder_story(
    session: AsyncSession, payload: StoryReorderRequest
) -> list[StoryOrderItem]:
    await lock_story_order(session)
    rows = [
        story
        for story in await load_order_stories(session)
        if not is_source(story) and chronicle_event_ids(story) == [payload.event_id]
    ]
    ids = [story.id for story in rows]
    if (
        payload.story_id not in ids
        or payload.neighbor_id not in ids
        or abs(ids.index(payload.story_id) - ids.index(payload.neighbor_id)) != 1
    ):
        raise ConflictException("Порядок изменился или тексты нельзя переместить. Обнови хронику.")
    a, b = ids.index(payload.story_id), ids.index(payload.neighbor_id)
    rows[a], rows[b] = rows[b], rows[a]
    for position, story in enumerate(rows, 1):
        story.sort_order = position
    result = [StoryOrderItem(id=story.id, sort_order=story.sort_order) for story in rows]
    await session.commit()
    return result
