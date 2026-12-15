from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from lore_app.models.entities import (
    Character,
    EventDependency,
    EventParticipant,
    EventType,
    ParticipantRole,
    WorldEvent,
)
from lore_app.schemas.dto import (
    ConsistencyCheckRequest,
    ConsistencyCheckResponse,
    ConsistencyWarning,
    WarningCode,
)
from lore_app.services.graph_manager import DependencyGraphManager


class ConsistencyChecker:
    """Check structured canon metadata, not the semantic meaning of prose."""

    INTRODUCTION_TYPES = (EventType.COMPANION_JOIN, EventType.NPC_APPEAR)

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def check(self, request: ConsistencyCheckRequest) -> ConsistencyCheckResponse:
        result = await self.session.scalars(
            select(WorldEvent).options(
                selectinload(WorldEvent.participants).selectinload(EventParticipant.character)
            )
        )
        events = {e.id: e for e in result.all()}
        deps = (await self.session.scalars(select(EventDependency))).all()
        graph = DependencyGraphManager()
        graph.build_from_dependencies(list(events), [(d.parent_id, d.child_id) for d in deps])
        timeline = graph.topological_sort(
            sort_keys={eid: e.sort_order for eid, e in events.items()}
        )
        position = {eid: i for i, eid in enumerate(timeline)}
        requires, creates, references = (
            set(request.requires),
            set(request.creates),
            set(request.references),
        )
        chars = set(request.participating_character_ids)
        warnings: list[ConsistencyWarning] = []

        for ids, code, label in (
            (requires, WarningCode.MISSING_REQUIRE_EVENT, "Предшествующая веха"),
            (creates, WarningCode.UNKNOWN_CREATED_EVENT, "Создаваемая веха"),
            (references, WarningCode.UNKNOWN_REFERENCED_EVENT, "Упоминаемая веха"),
        ):
            for eid in sorted(ids - events.keys()):
                warnings.append(
                    ConsistencyWarning(
                        code=code, event_id=eid, message=f"{label} #{eid} не существует."
                    )
                )

        completed = requires & events.keys()
        for eid in list(completed):
            completed |= graph.get_prerequisites(eid)
        story_start = max((position[eid] for eid in completed if eid in position), default=-1)
        # A scene with no chronological anchor is not automatically set before
        # every event in the world. If it creates a milestone, that gives a time.
        known_creates = creates & events.keys()
        character_start = story_start
        if character_start == -1 and known_creates:
            character_start = min(position[eid] for eid in known_creates) - 1
        anchored = bool(completed or known_creates)
        anchors = (requires | creates) & events.keys()
        backstory = bool(anchors) and all(
            events[eid].type == EventType.CHARACTER_BACKSTORY for eid in anchors
        )
        for eid in sorted(creates & requires):
            warnings.append(
                ConsistencyWarning(
                    code=WarningCode.CONFLICTING_EVENT_ROLES,
                    event_id=eid,
                    message=f"Веха #{eid} не может одновременно предшествовать и создаваться этой сценой.",
                )
            )
        for eid in sorted(creates & events.keys()):
            event = events[eid]
            missing = graph.get_prerequisites(eid) - completed - creates
            if missing:
                titles = [events[x].title for x in sorted(missing) if x in events]
                warnings.append(
                    ConsistencyWarning(
                        code=WarningCode.MISSING_PREREQUISITES,
                        event_id=eid,
                        event_title=event.title,
                        missing_prerequisites=titles,
                        message=f"Для вехи «{event.title}» не указаны предпосылки: {', '.join(titles)}.",
                    )
                )
            if position[eid] <= story_start and eid not in requires:
                warnings.append(
                    ConsistencyWarning(
                        code=WarningCode.EVENT_BEFORE_STORY,
                        event_id=eid,
                        event_title=event.title,
                        message=f"Веха «{event.title}» уже расположена до начала сцены.",
                    )
                )
            # Run even when the story lists no characters at all.
            for p in event.participants:
                if p.character_id not in chars:
                    name = p.character.name if p.character else f"#{p.character_id}"
                    warnings.append(
                        ConsistencyWarning(
                            code=WarningCode.UNMENTIONED_EVENT_PARTICIPANT,
                            event_id=eid,
                            event_title=event.title,
                            character_id=p.character_id,
                            message=f"В событии «{event.title}» участвует {name}, но в сцене этот персонаж не указан.",
                        )
                    )

        actual_chars = {
            c.id: c
            for c in (
                await self.session.scalars(select(Character).where(Character.id.in_(chars)))
            ).all()
        }
        for cid in sorted(chars):
            char = actual_chars.get(cid)
            if char is None:
                warnings.append(
                    ConsistencyWarning(
                        code=WarningCode.UNKNOWN_CHARACTER,
                        character_id=cid,
                        message=f"Персонаж #{cid} не существует.",
                    )
                )
                continue

            def affected(e: WorldEvent, character_id: int = cid) -> bool:
                # A TARGET is explicitly affected; existing projects predominantly
                # use PARTICIPANT, so retain that as fallback. Witnesses are not victims.
                targets = [p for p in e.participants if p.role == ParticipantRole.TARGET]
                relevant = targets or [
                    p for p in e.participants if p.role == ParticipantRole.PARTICIPANT
                ]
                return any(p.character_id == character_id for p in relevant)

            introductions = [
                e
                for e in events.values()
                if e.type in self.INTRODUCTION_TYPES
                and affected(e)
                and not (backstory and e.type == EventType.COMPANION_JOIN)
            ]
            if anchored and introductions:
                first = min(introductions, key=lambda e: position[e.id])
                if position[first.id] > character_start and first.id not in creates:
                    warnings.append(
                        ConsistencyWarning(
                            code=WarningCode.CHARACTER_NOT_YET_PRESENT,
                            character_id=cid,
                            event_id=first.id,
                            event_title=first.title,
                            message=f"Персонаж «{char.name}» ещё не появился: «{first.title}».",
                        )
                    )
            prior_deaths = [
                e
                for e in events.values()
                if e.type == EventType.CHARACTER_DEATH
                and affected(e)
                and position[e.id] <= character_start
            ]
            if prior_deaths:
                death = max(prior_deaths, key=lambda e: position[e.id])
                warnings.append(
                    ConsistencyWarning(
                        code=WarningCode.CHARACTER_ALREADY_DEAD,
                        character_id=cid,
                        event_id=death.id,
                        event_title=death.title,
                        message=f"Персонаж «{char.name}» уже погиб в вехе «{death.title}».",
                    )
                )

        relevant = requires | creates | references
        return ConsistencyCheckResponse(
            valid=not warnings,
            warnings=warnings,
            timeline_order=[eid for eid in timeline if eid in relevant],
        )
