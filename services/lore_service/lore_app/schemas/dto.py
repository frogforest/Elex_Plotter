from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, HttpUrl

from lore_app.core.contract import Timestamped
from lore_app.models.entities import CharacterType, EventType, ParticipantRole


class RelationshipInput(BaseModel):
    target_id: int = Field(gt=0)
    label: str = Field(min_length=1, max_length=200)


class CharacterBase(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    type: CharacterType = CharacterType.COMPANION
    description: str | None = Field(default=None, max_length=500)
    biography: str | None = Field(default=None, max_length=8000)
    faction: str | None = Field(default=None, max_length=200)
    portrait_url: HttpUrl | None = None
    relationships: list[RelationshipInput] = Field(default_factory=list)


class CharacterCreate(CharacterBase):
    pass


class CharacterUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    type: CharacterType | None = None
    description: str | None = Field(default=None, max_length=500)
    biography: str | None = Field(default=None, max_length=8000)
    faction: str | None = Field(default=None, max_length=200)
    portrait_url: HttpUrl | None = None
    relationships: list[RelationshipInput] | None = None


class CharacterResponse(CharacterBase, Timestamped):
    id: int


class CharacterFilter(BaseModel):
    type: CharacterType | None = None
    query: str | None = None
    id: list[int] | None = None


class ParticipantInput(BaseModel):
    character_id: int = Field(gt=0)
    role: ParticipantRole = ParticipantRole.PARTICIPANT


class ParticipantResponse(ParticipantInput):
    character_name: str


class WorldEventBase(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    type: EventType = EventType.PLOT_MILESTONE
    description: str | None = Field(default=None, max_length=1000)


class WorldEventCreate(WorldEventBase):
    parent_ids: list[int] = Field(default_factory=list)
    participants: list[ParticipantInput] = Field(default_factory=list)


class WorldEventUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    type: EventType | None = None
    description: str | None = Field(default=None, max_length=1000)
    parent_ids: list[int] | None = None
    participants: list[ParticipantInput] | None = None


class WorldEventResponse(WorldEventBase, Timestamped):
    id: int
    sort_order: int = 0
    parent_ids: list[int] = Field(default_factory=list)
    child_ids: list[int] = Field(default_factory=list)
    participants: list[ParticipantResponse] = Field(default_factory=list)


class WorldEventFilter(BaseModel):
    type: EventType | None = None
    character_id: int | None = None
    id: list[int] | None = None
    query: str | None = None


class EventReorderItem(BaseModel):
    event_id: int = Field(gt=0)
    sort_order: int = Field(ge=0)


class ReorderEventsRequest(BaseModel):
    items: list[EventReorderItem] = Field(min_length=1)
    confirmed_dependency_ids: list[int] = Field(default_factory=list)


class ReorderResponse(BaseModel):
    ordered_event_ids: list[int]
    removed_dependency_ids: list[int]


class DependencyCreate(BaseModel):
    parent_id: int = Field(gt=0)
    child_id: int = Field(gt=0)


class DependencyResponse(DependencyCreate):
    id: int
    model_config = ConfigDict(from_attributes=True)


class ConsistencyCheckRequest(BaseModel):
    requires: list[int] = Field(default_factory=list)
    creates: list[int] = Field(default_factory=list)
    references: list[int] = Field(default_factory=list)
    participating_character_ids: list[int] = Field(default_factory=list)


class WarningCode(StrEnum):
    MISSING_REQUIRE_EVENT = "MISSING_REQUIRE_EVENT"
    UNKNOWN_CREATED_EVENT = "UNKNOWN_CREATED_EVENT"
    UNKNOWN_REFERENCED_EVENT = "UNKNOWN_REFERENCED_EVENT"
    UNKNOWN_CHARACTER = "UNKNOWN_CHARACTER"
    MISSING_PREREQUISITES = "MISSING_PREREQUISITES"
    CHARACTER_NOT_YET_PRESENT = "CHARACTER_NOT_YET_PRESENT"
    CHARACTER_ALREADY_DEAD = "CHARACTER_ALREADY_DEAD"
    UNMENTIONED_EVENT_PARTICIPANT = "UNMENTIONED_EVENT_PARTICIPANT"
    CONFLICTING_EVENT_ROLES = "CONFLICTING_EVENT_ROLES"
    EVENT_BEFORE_STORY = "EVENT_BEFORE_STORY"


class ConsistencyWarning(BaseModel):
    code: WarningCode
    event_id: int | None = None
    event_title: str | None = None
    character_id: int | None = None
    message: str
    missing_prerequisites: list[str] = Field(default_factory=list)


class ConsistencyCheckResponse(BaseModel):
    valid: bool
    warnings: list[ConsistencyWarning] = Field(default_factory=list)
    timeline_order: list[int] = Field(default_factory=list)
