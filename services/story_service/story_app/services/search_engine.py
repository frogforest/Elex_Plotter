import hashlib
from collections.abc import Sequence

from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy.sql.elements import ColumnElement

from story_app.core.contract import Page, SearchRequest, paginate, sort_rows
from story_app.models.entities import (
    EventRole,
    Story,
    StoryCharacter,
    StoryEvent,
    StorySearchDocument,
)
from story_app.schemas.dto import StoryFilter, StoryResponse
from story_app.services.file_storage import FileStorageManager
from story_app.services.story_manager import StoryManager


class SearchEngine:
    """Casefolded substring search, with a rebuildable SQLite FTS5 trigram index."""

    def __init__(self, session: AsyncSession, storage: FileStorageManager | None = None) -> None:
        self.session = session
        self.storage = storage or FileStorageManager()

    @staticmethod
    def _make_excerpt(content: str, terms: list[str], radius: int = 90) -> str:
        folded = content.casefold()
        positions = [folded.find(term) for term in terms if term in folded]
        if not positions:
            return ""
        start = max(0, min(positions) - radius)
        end = min(len(content), max(positions) + radius + max(map(len, terms)))
        excerpt = content[start:end].replace("\r", " ").replace("\n", " ")
        return ("…" if start else "") + excerpt.strip() + ("…" if end < len(content) else "")

    def _signature(self, story: Story) -> str:
        name = story.file_path or ""
        path = self.storage.resolve(name) if name else None
        try:
            stat = path.stat() if path else None
        except OSError:
            stat = None
        source = (
            story.title,
            story.summary,
            name,
            stat.st_mtime_ns if stat else None,
            stat.st_size if stat else None,
        )
        return hashlib.sha256(repr(source).encode()).hexdigest()

    async def _documents(self, stories: list[Story]) -> tuple[dict[int, StorySearchDocument], bool]:
        docs = {
            d.story_id: d
            for d in (
                await self.session.scalars(
                    select(StorySearchDocument).where(
                        StorySearchDocument.story_id.in_([s.id for s in stories])
                    )
                )
            ).all()
        }
        use_fts = self.session.bind is not None and self.session.bind.dialect.name == "sqlite"
        if use_fts:
            try:
                await self.session.execute(
                    text(
                        "CREATE VIRTUAL TABLE IF NOT EXISTS story_text_fts USING fts5(story_id UNINDEXED, body, tokenize='trigram')"
                    )
                )
            except OperationalError:
                use_fts = False
        fts_ids: set[int] = set()
        if use_fts:
            fts_rows: Sequence[int | str] = (
                (await self.session.execute(text("SELECT story_id FROM story_text_fts")))
                .scalars()
                .all()
            )
            fts_ids = {int(story_id) for story_id in fts_rows}
        for story in stories:
            signature = self._signature(story)
            doc = docs.get(story.id)
            changed = doc is None or doc.signature != signature
            if changed:
                try:
                    content = (
                        await self.storage.read_story_text(story.file_path)
                        if story.file_path
                        else None
                    )
                except (OSError, UnicodeError):
                    content = None
                searchable = f"{story.title} {story.summary or ''} {story.file_path or ''} {content or ''}".casefold()
                if doc is None:
                    doc = StorySearchDocument(
                        story_id=story.id,
                        signature=signature,
                        content=content or "",
                        searchable=searchable,
                    )
                    self.session.add(doc)
                    docs[story.id] = doc
                else:
                    doc.signature, doc.content, doc.searchable = (
                        signature,
                        content or "",
                        searchable,
                    )
            assert doc is not None
            if use_fts and (changed or story.id not in fts_ids):
                await self.session.execute(
                    text("DELETE FROM story_text_fts WHERE story_id = :id"), {"id": story.id}
                )
                await self.session.execute(
                    text("INSERT INTO story_text_fts(story_id,body) VALUES (:id,:body)"),
                    {"id": story.id, "body": doc.searchable},
                )
        await self.session.flush()
        return docs, use_fts

    async def search_stories(self, payload: SearchRequest[StoryFilter]) -> Page[StoryResponse]:
        f = payload.filter or StoryFilter()
        query = select(Story).options(selectinload(Story.characters), selectinload(Story.events))
        if f.id is not None:
            query = query.where(Story.id.in_(f.id))
        if f.character_id is not None:
            query = query.where(Story.characters.any(StoryCharacter.character_id == f.character_id))
        if f.event_id is not None or f.role is not None:
            # Primary milestone also represents an implicit REQUIRES relationship.
            predicates = []
            if f.event_id is not None:
                predicates.append(StoryEvent.event_id == f.event_id)
            if f.role is not None:
                predicates.append(StoryEvent.role == f.role)
            related = (
                Story.events.any(predicates[0])
                if len(predicates) == 1
                else Story.events.any(predicates[0] & predicates[1])
            )
            if f.role in (None, EventRole.REQUIRES):
                implicit: ColumnElement[bool] = Story.primary_event_id.is_not(None)
                if f.event_id is not None:
                    implicit = implicit & (Story.primary_event_id == f.event_id)
                if f.role == EventRole.REQUIRES:
                    implicit = implicit & ~Story.events.any(
                        (StoryEvent.event_id == Story.primary_event_id)
                        & (StoryEvent.role == EventRole.CREATES)
                    )
                related = related | implicit
            query = query.where(related)
        stories = list((await self.session.scalars(query)).all())
        excerpts: dict[int, str] = {}
        if f.query and f.query.strip():
            terms = f.query.casefold().split()
            docs, use_fts = await self._documents(stories)
            # FTS trigram supports >=3-character substrings. Short or punctuation
            # queries use exact Python matching over the cached text instead.
            candidate_ids = set(docs)
            indexed_terms = [t for t in terms if len(t) >= 3 and t.isalnum()]
            if use_fts and indexed_terms:
                match = " AND ".join(f'"{t}"' for t in indexed_terms)
                matched_rows: Sequence[int | str] = (
                    (
                        await self.session.execute(
                            text(
                                "SELECT story_id FROM story_text_fts WHERE story_text_fts MATCH :query"
                            ),
                            {"query": match},
                        )
                    )
                    .scalars()
                    .all()
                )
                candidate_ids &= {int(story_id) for story_id in matched_rows}
            stories = [
                s
                for s in stories
                if s.id in candidate_ids and all(t in docs[s.id].searchable for t in terms)
            ]
            excerpts = {s.id: self._make_excerpt(docs[s.id].content, terms) for s in stories}
            await self.session.commit()
        manager = StoryManager(self.session, storage=self.storage)
        responses = []
        for story in stories:
            response = await manager.to_response(story)
            response.search_excerpt = excerpts.get(story.id)
            responses.append(response)
        sort_rows(
            responses,
            payload.sort,
            {"id", "sort_order", "title", "created_at"},
            ["sort_order", "id"],
        )
        return paginate(responses, payload.pagination, lambda s: s.id)
