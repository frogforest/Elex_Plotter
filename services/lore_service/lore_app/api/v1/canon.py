from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from lore_app.api.v1.world_events import canonical_responses
from lore_app.core.contract import ERROR_RESPONSES, DataResponse, Page, Pagination, paginate
from lore_app.core.database import get_db
from lore_app.schemas.dto import (
    ConsistencyCheckRequest,
    ConsistencyCheckResponse,
    WorldEventResponse,
)
from lore_app.services.consistency_checker import ConsistencyChecker

router = APIRouter(tags=["Canon Engine"], responses=ERROR_RESPONSES)


@router.post(
    "/world-events:check-consistency", response_model=DataResponse[ConsistencyCheckResponse]
)
async def check_consistency(
    payload: ConsistencyCheckRequest, db: AsyncSession = Depends(get_db)
) -> DataResponse[ConsistencyCheckResponse]:
    return DataResponse(data=await ConsistencyChecker(db).check(payload))


@router.post("/world-events:timeline", response_model=Page[WorldEventResponse])
async def get_chronological_timeline(
    pagination: Pagination, db: AsyncSession = Depends(get_db)
) -> Page[WorldEventResponse]:
    return paginate(await canonical_responses(db), pagination, lambda e: e.id)
