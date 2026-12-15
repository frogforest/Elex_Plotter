from collections.abc import AsyncGenerator
from pathlib import Path
from typing import NamedTuple

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from lore_app.api.v1 import characters, world_events
from lore_app.core import database as lore_db
from lore_app.core.contract import ApiError as LoreApiError
from lore_app.core.contract import ErrorCode
from lore_app.main import app as lore_app
from story_app.api.v1.stories import get_story_manager
from story_app.clients.lore_client import LoreResult, LoreServiceClient
from story_app.core import database as story_db
from story_app.core.config import settings
from story_app.core.contract import UpstreamServiceException
from story_app.main import app as story_app
from story_app.services.story_manager import StoryManager


class Clients(NamedTuple):
    lore: AsyncClient
    story: AsyncClient
    storage: Path


class DirectLoreClient(LoreServiceClient):
    def __init__(self, client: AsyncClient) -> None:
        super().__init__()
        self.client = client

    async def check_consistency(
        self,
        requires: list[int],
        creates: list[int],
        character_ids: list[int],
        references: list[int] | None = None,
    ) -> LoreResult:
        response = await self.client.post(
            "/api/v1/world-events:check-consistency",
            json={
                "requires": requires,
                "creates": creates,
                "participating_character_ids": character_ids,
                "references": references or [],
            },
        )
        if not response.is_success:
            raise UpstreamServiceException("Lore Service", response.text)
        return LoreResult.model_validate(response.json()["data"])


@pytest.fixture
async def clients(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncGenerator[Clients, None]:
    le = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    se = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    for engine in (le, se):

        @event.listens_for(engine.sync_engine, "connect")
        def enable_fk(dbapi_connection: object, _record: object) -> None:
            cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    async with le.begin() as c:
        await c.run_sync(lore_db.Base.metadata.create_all)
    async with se.begin() as c:
        await c.run_sync(story_db.Base.metadata.create_all)
    ls = async_sessionmaker(le, expire_on_commit=False)
    ss = async_sessionmaker(se, expire_on_commit=False)
    storage = tmp_path / "texts"
    monkeypatch.setattr(settings, "STORAGE_DIR", str(storage))

    async def get_lore_db() -> AsyncGenerator[AsyncSession, None]:
        async with ls() as session:
            try:
                yield session
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    async def get_story_db() -> AsyncGenerator[AsyncSession, None]:
        async with ss() as session:
            try:
                yield session
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    async with (
        AsyncClient(transport=ASGITransport(app=lore_app), base_url="http://lore") as lc,
        AsyncClient(transport=ASGITransport(app=story_app), base_url="http://story") as sc,
    ):
        direct = DirectLoreClient(lc)

        async def manager() -> AsyncGenerator[StoryManager, None]:
            async for session in get_story_db():
                yield StoryManager(session, lore_client=direct)

        async def guard(
            *,
            event_id: int | None = None,
            character_id: int | None = None,
        ) -> None:
            response = await sc.post(
                "/api/v1/stories:usage",
                json={
                    "event_id": event_id,
                    "character_id": character_id,
                },
            )
            assert response.status_code == 200
            ids = response.json()["data"]["story_ids"]
            if ids:
                raise LoreApiError(
                    "Resource in use", ErrorCode.RESOURCE_IN_USE, meta={"story_ids": ids}
                )

        for module in (characters, world_events):
            monkeypatch.setattr(module, "ensure_unused", guard)
        lore_app.dependency_overrides[lore_db.get_db] = get_lore_db
        story_app.dependency_overrides[story_db.get_db] = get_story_db
        story_app.dependency_overrides[get_story_manager] = manager
        try:
            yield Clients(lc, sc, storage)
        finally:
            lore_app.dependency_overrides.clear()
            story_app.dependency_overrides.clear()
            await le.dispose()
            await se.dispose()
