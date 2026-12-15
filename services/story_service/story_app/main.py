import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import Connection, func, select

from story_app.api.v1.stories import router as stories_router
from story_app.core.config import settings
from story_app.core.contract import DataResponse, install_contract
from story_app.core.database import Base, async_session_maker, engine
from story_app.models.entities import SOURCE_INDEX, EventRole, StoryEvent
from story_app.services.story_order import lock_story_order, normalize_story_order


def ensure_source_index(conn: Connection) -> None:
    """Install the partial unique index on existing databases without touching stories."""
    if conn.dialect.name not in {"sqlite", "postgresql"}:
        return
    duplicates = (
        conn.execute(
            select(StoryEvent.event_id)
            .where(StoryEvent.role == EventRole.CREATES)
            .group_by(StoryEvent.event_id)
            .having(func.count() > 1)
        )
        .scalars()
        .all()
    )
    if duplicates:
        logging.getLogger(__name__).warning(
            "Multiple legacy source stories for milestones %s; no data changed. "
            "New duplicate links are rejected by the API. Resolve the old links and restart.",
            duplicates,
        )
        return
    SOURCE_INDEX.create(conn, checkfirst=True)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(ensure_source_index)
    async with async_session_maker() as session:
        await lock_story_order(session)
        await normalize_story_order(session)
        await session.commit()
    yield
    await engine.dispose()


app = FastAPI(
    title="Story Service",
    description="Microservice managing story texts, file storage, indexing, and lore consistency integration.",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs",
    openapi_url="/openapi.json",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:3000", "http://localhost:3000"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["TraceId"],
)

install_contract(app)

# Register API v1 router
app.include_router(stories_router, prefix=settings.API_V1_STR)


@app.get("/health", tags=["Health"])
async def health_check() -> DataResponse[dict[str, str]]:
    return DataResponse(data={"status": "ok", "service": "story_service"})
