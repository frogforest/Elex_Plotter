import enum
from datetime import datetime

from sqlalchemy import (
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from story_app.core.database import Base


class EventRole(enum.StrEnum):
    REQUIRES = "REQUIRES"
    CREATES = "CREATES"
    REFERENCES = "REFERENCES"


class Story(Base):
    __tablename__ = "stories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    file_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    primary_event_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    characters: Mapped[list["StoryCharacter"]] = relationship(
        "StoryCharacter", back_populates="story", cascade="all, delete-orphan"
    )
    events: Mapped[list["StoryEvent"]] = relationship(
        "StoryEvent", back_populates="story", cascade="all, delete-orphan"
    )


class StoryCharacter(Base):
    __tablename__ = "story_characters"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    story_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("stories.id", ondelete="CASCADE"), nullable=False, index=True
    )
    character_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)

    story: Mapped["Story"] = relationship("Story", back_populates="characters")

    __table_args__ = (UniqueConstraint("story_id", "character_id", name="uq_story_character"),)


class StoryEvent(Base):
    __tablename__ = "story_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    story_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("stories.id", ondelete="CASCADE"), nullable=False, index=True
    )
    event_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    role: Mapped[EventRole] = mapped_column(
        Enum(EventRole), default=EventRole.REFERENCES, nullable=False
    )

    story: Mapped["Story"] = relationship("Story", back_populates="events")

    __table_args__ = (UniqueConstraint("story_id", "event_id", "role", name="uq_story_event_role"),)


# SQLAlchemy accepts a dialect tuple at runtime (the 2.0 type stub is narrower).
SOURCE_INDEX = Index(
    "uq_story_event_source",
    StoryEvent.event_id,
    unique=True,
    sqlite_where=text("role = 'CREATES'"),
    postgresql_where=text("role = 'CREATES'"),
).ddl_if(
    dialect=("sqlite", "postgresql")  # type: ignore[arg-type]
)


class StorySearchDocument(Base):
    """Rebuildable search cache; the original UTF-8 file remains authoritative."""

    __tablename__ = "story_search_documents"
    story_id: Mapped[int] = mapped_column(
        ForeignKey("stories.id", ondelete="CASCADE"), primary_key=True
    )
    signature: Mapped[str] = mapped_column(String(128))
    content: Mapped[str] = mapped_column(Text)
    searchable: Mapped[str] = mapped_column(Text)
