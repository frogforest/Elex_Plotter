from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from lore_app.api.v1.canon import router as canon_router
from lore_app.api.v1.characters import router as characters_router
from lore_app.api.v1.world_events import router as events_router
from lore_app.core.config import settings
from lore_app.core.contract import DataResponse, install_contract
from lore_app.core.database import Base, engine


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    # Initialize DB tables on startup
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    await engine.dispose()


app = FastAPI(
    title="Lore Service (Canon Engine)",
    description="Microservice managing world canon, characters, events DAG, and narrative consistency.",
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

# Register API v1 routers
app.include_router(characters_router, prefix=settings.API_V1_STR)
app.include_router(events_router, prefix=settings.API_V1_STR)
app.include_router(canon_router, prefix=settings.API_V1_STR)


@app.get("/health", tags=["Health"])
async def health_check() -> DataResponse[dict[str, str]]:
    return DataResponse(data={"status": "ok", "service": "lore_service"})
