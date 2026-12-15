from pydantic import BaseModel, ConfigDict, Field

from story_app.core.contract import Timestamped
from story_app.models.entities import EventRole


class StoryEventInput(BaseModel):
    event_id: int = Field(gt=0)
    role: EventRole = EventRole.REFERENCES


class StoryEventResponse(StoryEventInput):
    model_config = ConfigDict(from_attributes=True)


class StoryBase(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    summary: str | None = None


class StoryCreate(StoryBase):
    character_ids: list[int] = Field(default_factory=list)
    events: list[StoryEventInput] = Field(default_factory=list)
    primary_event_id: int | None = Field(default=None, gt=0)
    content: str | None = None


class StoryUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    summary: str | None = None
    content: str | None = None
    primary_event_id: int | None = Field(default=None, gt=0)
    character_ids: list[int] | None = None
    events: list[StoryEventInput] | None = None


class StoryFilter(BaseModel):
    character_id: int | None = None
    event_id: int | None = None
    role: EventRole | None = None
    query: str | None = None
    id: list[int] | None = None


class ConsistencyWarningDTO(BaseModel):
    code: str
    event_id: int | None = None
    event_title: str | None = None
    character_id: int | None = None
    message: str
    missing_prerequisites: list[str] = Field(default_factory=list)


class StoryResponse(StoryBase, Timestamped):
    id: int
    file_path: str | None = None
    primary_event_id: int | None = None
    sort_order: int = Field(
        default=0, description="Server-managed position within the Chronicle milestone."
    )
    chronicle_event_ids: list[int] = Field(
        default_factory=list, description="Milestones where this story appears in the Chronicle."
    )
    character_ids: list[int] = Field(default_factory=list)
    events: list[StoryEventResponse] = Field(default_factory=list)
    search_excerpt: str | None = None
    warnings: list[ConsistencyWarningDTO] = Field(default_factory=list)
    canon_checked: bool = False


class StoryDetailResponse(StoryResponse):
    content: str | None = None


class StoryCheckRequest(BaseModel):
    character_ids: list[int] = Field(default_factory=list)
    events: list[StoryEventInput] = Field(default_factory=list)
    primary_event_id: int | None = None


class StoryCheckResponse(BaseModel):
    valid: bool
    canon_checked: bool
    warnings: list[ConsistencyWarningDTO] = Field(default_factory=list)


class UsageRequest(BaseModel):
    character_id: int | None = None
    event_id: int | None = None


class UsageResponse(BaseModel):
    story_ids: list[int]


class StoryReorderRequest(BaseModel):
    event_id: int = Field(gt=0)
    story_id: int = Field(gt=0)
    neighbor_id: int = Field(gt=0, description="Adjacent ordinary story to swap with.")


class StoryOrderItem(BaseModel):
    id: int
    sort_order: int
