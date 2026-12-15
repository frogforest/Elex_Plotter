import asyncio
from collections.abc import Sequence

from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from story_app.clients.lore_client import LoreServiceClient
from story_app.core.contract import ApiError, ConflictException, UpstreamServiceException
from story_app.models.entities import (
    EventRole,
    Story,
    StoryCharacter,
    StoryEvent,
    StorySearchDocument,
)
from story_app.schemas.dto import (
    ConsistencyWarningDTO,
    StoryCheckRequest,
    StoryCheckResponse,
    StoryCreate,
    StoryDetailResponse,
    StoryEventInput,
    StoryEventResponse,
    StoryResponse,
    StoryUpdate,
)
from story_app.services.file_storage import FileStorageManager
from story_app.services.story_order import (
    chronicle_event_ids,
    lock_story_order,
    membership,
    normalize_story_order,
)


class StoryManager:
    def __init__(
        self,
        session: AsyncSession,
        lore_client: LoreServiceClient | None = None,
        storage: FileStorageManager | None = None,
    ) -> None:
        self.session = session
        self.lore_client = lore_client or LoreServiceClient()
        self.storage = storage or FileStorageManager()

    async def check(self, payload: StoryCheckRequest) -> StoryCheckResponse:
        requires = {e.event_id for e in payload.events if e.role == EventRole.REQUIRES}
        creates = {e.event_id for e in payload.events if e.role == EventRole.CREATES}
        references = {e.event_id for e in payload.events if e.role == EventRole.REFERENCES}
        if payload.primary_event_id is not None and payload.primary_event_id not in creates:
            # A primary period marks an already completed event, even if also referenced.
            requires.add(payload.primary_event_id)
        try:
            result = await self.lore_client.check_consistency(
                sorted(requires),
                sorted(creates),
                sorted(set(payload.character_ids)),
                sorted(references),
            )
            return StoryCheckResponse(
                valid=result.valid, canon_checked=True, warnings=result.warnings
            )
        except UpstreamServiceException:
            return StoryCheckResponse(
                valid=False,
                canon_checked=False,
                warnings=[
                    ConsistencyWarningDTO(
                        code="LORE_SERVICE_OFFLINE",
                        message="Lore Service недоступен; канон не проверен. Черновик можно сохранить.",
                    )
                ],
            )

    @staticmethod
    def _validate_links(character_ids: list[int], events: Sequence[StoryEventInput]) -> None:
        if any(cid <= 0 for cid in character_ids):
            raise ApiError("Character IDs must be positive")
        if len({(e.event_id, e.role) for e in events}) != len(events):
            raise ApiError("Duplicate event link")

    async def _validate_unique_sources(
        self, events: Sequence[StoryEventInput], existing: StoryResponse | None = None
    ) -> None:
        # Retain legacy data; allow an existing source to be edited or removed.
        old = (
            {e.event_id for e in existing.events if e.role == EventRole.CREATES}
            if existing
            else set()
        )
        added = {e.event_id for e in events if e.role == EventRole.CREATES} - old
        if not added:
            return
        occupied = (
            await self.session.execute(
                select(StoryEvent.event_id, StoryEvent.story_id).where(
                    StoryEvent.role == EventRole.CREATES, StoryEvent.event_id.in_(added)
                )
            )
        ).all()
        if occupied:
            raise ConflictException(
                "У выбранной вехи уже есть текст-первоисточник. "
                "Укажи другую роль или освободи веху.",
                meta={
                    "event_ids": sorted({event_id for event_id, _ in occupied}),
                    "source_story_ids": sorted({story_id for _, story_id in occupied}),
                },
            )

    @staticmethod
    def _is_source_conflict(exc: BaseException) -> bool:
        # The partial unique index also closes the race between concurrent writes.
        return isinstance(exc, IntegrityError) and (
            "uq_story_event_source" in str(exc.orig)
            or "UNIQUE constraint failed: story_events.event_id" in str(exc.orig)
        )

    async def _load(self, story_id: int) -> Story | None:
        return await self.session.scalar(
            select(Story)
            .where(Story.id == story_id)
            .options(selectinload(Story.characters), selectinload(Story.events))
            .execution_options(populate_existing=True)
        )

    async def to_response(self, story: Story) -> StoryResponse:
        return StoryResponse(
            id=story.id,
            title=story.title,
            summary=story.summary,
            created_at=story.created_at,
            file_path=story.file_path,
            primary_event_id=story.primary_event_id,
            sort_order=story.sort_order,
            chronicle_event_ids=chronicle_event_ids(story),
            character_ids=sorted(c.character_id for c in story.characters),
            events=[
                StoryEventResponse(event_id=e.event_id, role=e.role)
                for e in sorted(story.events, key=lambda link: link.id)
            ],
        )

    async def checked_response(self, story: StoryResponse) -> StoryResponse:
        check = await self.check(
            StoryCheckRequest(
                character_ids=story.character_ids,
                events=list(story.events),
                primary_event_id=story.primary_event_id,
            )
        )
        story.warnings = check.warnings
        story.canon_checked = check.canon_checked
        if story.file_path:
            try:
                path = self.storage.resolve(story.file_path)
                if path is None or not path.is_file():
                    story.warnings.append(
                        ConsistencyWarningDTO(
                            code="STORY_FILE_MISSING", message="Файл текста не найден."
                        )
                    )
            except OSError:
                story.warnings.append(
                    ConsistencyWarningDTO(
                        code="STORY_FILE_MISSING", message="Файл текста недоступен."
                    )
                )
        return story

    async def check_many(self, stories: list[StoryResponse]) -> list[StoryResponse]:
        # Bounded concurrency; no SQLAlchemy session is used inside this gather.
        semaphore = asyncio.Semaphore(8)

        async def checked(story: StoryResponse) -> StoryResponse:
            async with semaphore:
                return await self.checked_response(story)

        return list(await asyncio.gather(*(checked(s) for s in stories)))

    async def _replace_links(
        self,
        story: Story,
        character_ids: list[int],
        events: Sequence[StoryEventInput],
    ) -> None:
        self._validate_links(character_ids, events)
        for model in (StoryCharacter, StoryEvent, StorySearchDocument):
            await self.session.execute(delete(model).where(model.story_id == story.id))
        self.session.add_all(
            [
                StoryCharacter(story_id=story.id, character_id=cid)
                for cid in sorted(set(character_ids))
            ]
        )
        self.session.add_all(
            [StoryEvent(story_id=story.id, event_id=e.event_id, role=e.role) for e in events]
        )

    async def _invalidate_search(self, story_id: int) -> None:
        await self.session.execute(
            delete(StorySearchDocument).where(StorySearchDocument.story_id == story_id)
        )
        if self.session.bind is not None and self.session.bind.dialect.name == "sqlite":
            exists = await self.session.scalar(
                text("SELECT name FROM sqlite_master WHERE name='story_text_fts'")
            )
            if exists:
                await self.session.execute(
                    text("DELETE FROM story_text_fts WHERE story_id=:id"), {"id": story_id}
                )

    async def _validate_new_references(
        self, payload: StoryCheckRequest, existing: StoryResponse | None = None
    ) -> StoryCheckResponse:
        check = await self.check(payload)
        old_events = {e.event_id for e in existing.events} if existing else set()
        if existing and existing.primary_event_id is not None:
            old_events.add(existing.primary_event_id)
        old_chars = set(existing.character_ids) if existing else set()
        invalid = [
            w
            for w in check.warnings
            if (
                w.code
                in {"MISSING_REQUIRE_EVENT", "UNKNOWN_CREATED_EVENT", "UNKNOWN_REFERENCED_EVENT"}
                and w.event_id not in old_events
            )
            or (w.code == "UNKNOWN_CHARACTER" and w.character_id not in old_chars)
        ]
        if invalid:
            raise ApiError(
                "Cannot link unknown canon resources",
                meta={"warnings": [w.model_dump() for w in invalid]},
            )
        return check

    async def create_story(self, payload: StoryCreate) -> StoryResponse:
        await lock_story_order(self.session)
        self._validate_links(payload.character_ids, payload.events)
        await self._validate_unique_sources(payload.events)
        await self._validate_new_references(
            StoryCheckRequest(
                character_ids=payload.character_ids,
                events=payload.events,
                primary_event_id=payload.primary_event_id,
            )
        )
        story = Story(
            title=payload.title,
            summary=payload.summary,
            primary_event_id=payload.primary_event_id,
            sort_order=0,
            characters=[],
            events=[],
        )
        self.session.add(story)
        new_file = None
        try:
            await self.session.flush()
            if payload.content is not None:
                new_file = await self.storage.save_story_text(story.id, payload.content)
                story.file_path = new_file
            await self._replace_links(story, payload.character_ids, payload.events)
            await self.session.flush()
            sid = story.id
            await normalize_story_order(self.session, append_id=sid)
            await self.session.commit()
        except BaseException as exc:
            await self.session.rollback()
            await self.storage.cleanup(new_file)
            if self._is_source_conflict(exc):
                raise ConflictException("У выбранной вехи уже есть текст-первоисточник.") from exc
            raise
        loaded = await self._load(sid)
        assert loaded is not None
        return await self.checked_response(await self.to_response(loaded))

    async def get_story_detail(self, story_id: int) -> StoryDetailResponse | None:
        story = await self._load(story_id)
        if story is None:
            return None
        response = await self.checked_response(await self.to_response(story))
        content = None
        if story.file_path:
            try:
                content = await self.storage.read_story_text(story.file_path)
            except (OSError, UnicodeError):
                response.warnings.append(
                    ConsistencyWarningDTO(
                        code="STORY_FILE_UNREADABLE", message="Не удалось прочитать текст UTF-8."
                    )
                )
        return StoryDetailResponse(**response.model_dump(), content=content)

    async def update_story(self, story_id: int, payload: StoryUpdate) -> StoryResponse | None:
        await lock_story_order(self.session)
        story = await self._load(story_id)
        if story is None:
            return None
        old = await self.to_response(story)
        old_membership = membership(story)
        fields = payload.model_fields_set
        characters = (
            payload.character_ids if payload.character_ids is not None else old.character_ids
        )
        events: Sequence[StoryEventInput] = (
            payload.events if payload.events is not None else old.events
        )
        # Older releases materialized the implicit primary REQUIRES link.
        if (
            "primary_event_id" in fields
            and payload.primary_event_id != old.primary_event_id
            and payload.events is None
        ):
            events = [
                e
                for e in events
                if not (e.event_id == old.primary_event_id and e.role == EventRole.REQUIRES)
            ]
        self._validate_links(characters, events)
        await self._validate_unique_sources(events, old)
        await self._validate_new_references(
            StoryCheckRequest(
                character_ids=characters,
                events=list(events),
                primary_event_id=(
                    payload.primary_event_id
                    if "primary_event_id" in fields
                    else old.primary_event_id
                ),
            ),
            old,
        )
        old_file = story.file_path
        new_file: str | None = None
        content_changed = "content" in fields
        try:
            if payload.title is not None:
                story.title = payload.title
            if "summary" in fields:
                story.summary = payload.summary
            if "primary_event_id" in fields:
                story.primary_event_id = payload.primary_event_id
            if content_changed:
                if payload.content is not None:
                    new_file = await self.storage.save_story_text(story.id, payload.content)
                story.file_path = new_file
            if fields & {"character_ids", "events", "primary_event_id"}:
                await self._replace_links(story, characters, events)
            await self._invalidate_search(story.id)
            await self.session.flush()
            current = await self._load(story_id)
            assert current is not None
            await normalize_story_order(
                self.session, append_id=story_id if membership(current) != old_membership else None
            )
            await self.session.commit()
        except BaseException as exc:
            await self.session.rollback()
            await self.storage.cleanup(new_file)
            if self._is_source_conflict(exc):
                raise ConflictException("У выбранной вехи уже есть текст-первоисточник.") from exc
            raise
        if content_changed:
            await self.storage.cleanup(old_file)
        updated = await self._load(story_id)
        assert updated is not None
        return await self.checked_response(await self.to_response(updated))

    async def delete_story(self, story_id: int) -> None:
        await lock_story_order(self.session)
        story = await self._load(story_id)
        if story is None:
            return
        path = story.file_path
        await self._invalidate_search(story_id)
        await self.session.delete(story)
        await self.session.flush()
        await normalize_story_order(self.session)
        await self.session.commit()
        await self.storage.cleanup(path)
