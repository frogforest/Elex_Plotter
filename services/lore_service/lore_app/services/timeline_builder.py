from sqlalchemy.ext.asyncio import AsyncSession

from lore_app.api.v1.world_events import canonical_responses
from lore_app.schemas.dto import WorldEventResponse


class TimelineBuilder:
    """Compatibility component for callers of the timeline builder."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_chronological_events(self) -> list[WorldEventResponse]:
        return await canonical_responses(self.session)
