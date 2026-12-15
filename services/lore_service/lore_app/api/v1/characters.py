from fastapi import APIRouter, Depends
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from lore_app.core.contract import (
    ERROR_RESPONSES,
    ApiError,
    ConflictException,
    DataResponse,
    Page,
    ResourceNotFoundException,
    SearchRequest,
    paginate,
    sort_rows,
)
from lore_app.core.database import get_db
from lore_app.models.entities import Character, CharacterProfile, CharacterRelationship
from lore_app.schemas.dto import (
    CharacterCreate,
    CharacterFilter,
    CharacterResponse,
    CharacterUpdate,
    RelationshipInput,
)
from lore_app.services.story_usage import ensure_unused

router = APIRouter(tags=["Characters"], responses=ERROR_RESPONSES)


async def _get(db: AsyncSession, character_id: int) -> Character:
    obj = await db.get(Character, character_id)
    if obj is None:
        raise ResourceNotFoundException("Character", character_id)
    return obj


async def _responses(db: AsyncSession, chars: list[Character]) -> list[CharacterResponse]:
    ids = [c.id for c in chars]
    profiles = {
        p.character_id: p
        for p in (
            await db.scalars(select(CharacterProfile).where(CharacterProfile.character_id.in_(ids)))
        ).all()
    }
    links: dict[int, list[RelationshipInput]] = {}
    for link in (
        await db.scalars(
            select(CharacterRelationship).where(CharacterRelationship.character_id.in_(ids))
        )
    ).all():
        links.setdefault(link.character_id, []).append(
            RelationshipInput(target_id=link.target_id, label=link.label)
        )
    result = []
    for c in chars:
        profile = profiles.get(c.id)
        result.append(
            CharacterResponse(
                id=c.id,
                name=c.name,
                type=c.type,
                description=c.description,
                created_at=c.created_at,
                biography=profile.biography if profile else None,
                faction=profile.faction if profile else None,
                portrait_url=profile.portrait_url if profile else None,  # type: ignore[arg-type]
                relationships=links.get(c.id, []),
            )
        )
    return result


async def _save_profile(
    db: AsyncSession, char: Character, payload: CharacterCreate | CharacterUpdate
) -> None:
    fields = payload.model_fields_set
    if fields & {"biography", "faction", "portrait_url"}:
        profile = await db.get(CharacterProfile, char.id)
        if profile is None:
            profile = CharacterProfile(character_id=char.id)
            db.add(profile)
        if "biography" in fields:
            profile.biography = payload.biography
        if "faction" in fields:
            profile.faction = payload.faction
        if "portrait_url" in fields:
            profile.portrait_url = str(payload.portrait_url) if payload.portrait_url else None
    if payload.relationships is not None and "relationships" in fields:
        ids = [r.target_id for r in payload.relationships]
        if len(ids) != len(set(ids)) or char.id in ids:
            raise ApiError("Relationships must have unique targets other than the character itself")
        for target in ids:
            await _get(db, target)
        await db.execute(
            delete(CharacterRelationship).where(CharacterRelationship.character_id == char.id)
        )
        db.add_all(
            [
                CharacterRelationship(character_id=char.id, target_id=r.target_id, label=r.label)
                for r in payload.relationships
            ]
        )


@router.post("/characters", response_model=DataResponse[CharacterResponse])
async def create_character(
    payload: CharacterCreate, db: AsyncSession = Depends(get_db)
) -> DataResponse[CharacterResponse]:
    if await db.scalar(select(Character.id).where(Character.name == payload.name)) is not None:
        raise ConflictException("Character with this name already exists")
    char = Character(name=payload.name, type=payload.type, description=payload.description)
    db.add(char)
    await db.flush()
    await db.refresh(char)
    await _save_profile(db, char, payload)
    await db.flush()
    response = (await _responses(db, [char]))[0]
    await db.commit()
    return DataResponse(data=response)


@router.post("/characters:search", response_model=Page[CharacterResponse])
async def search_characters(
    payload: SearchRequest[CharacterFilter], db: AsyncSession = Depends(get_db)
) -> Page[CharacterResponse]:
    f = payload.filter or CharacterFilter()
    query = select(Character)
    if f.type:
        query = query.where(Character.type == f.type)
    if f.id is not None:
        query = query.where(Character.id.in_(f.id))
    rows = await _responses(db, list((await db.scalars(query)).all()))
    if f.query:
        term = f.query.casefold()
        rows = [
            c
            for c in rows
            if term
            in f"{c.name} {c.description or ''} {c.biography or ''} {c.faction or ''}".casefold()
        ]
    return paginate(
        sort_rows(rows, payload.sort, {"id", "name", "type", "created_at"}, ["id"]),
        payload.pagination,
        lambda c: c.id,
    )


@router.get("/characters/{character_id}", response_model=DataResponse[CharacterResponse])
async def get_character(
    character_id: int, db: AsyncSession = Depends(get_db)
) -> DataResponse[CharacterResponse]:
    return DataResponse(data=(await _responses(db, [await _get(db, character_id)]))[0])


@router.patch("/characters/{character_id}", response_model=DataResponse[CharacterResponse])
async def update_character(
    character_id: int, payload: CharacterUpdate, db: AsyncSession = Depends(get_db)
) -> DataResponse[CharacterResponse]:
    char = await _get(db, character_id)
    if payload.name is not None:
        existing = await db.scalar(
            select(Character.id).where(Character.name == payload.name, Character.id != character_id)
        )
        if existing is not None:
            raise ConflictException("Character with this name already exists")
        char.name = payload.name
    if payload.type is not None:
        char.type = payload.type
    if "description" in payload.model_fields_set:
        char.description = payload.description
    await _save_profile(db, char, payload)
    await db.flush()
    result = (await _responses(db, [char]))[0]
    await db.commit()
    return DataResponse(data=result)


@router.delete("/characters/{character_id}", response_model=DataResponse[None])
async def delete_character(
    character_id: int, db: AsyncSession = Depends(get_db)
) -> DataResponse[None]:
    char = await db.get(Character, character_id)
    if char is not None:
        await ensure_unused(character_id=character_id)
        await db.execute(
            delete(CharacterRelationship).where(
                (CharacterRelationship.character_id == character_id)
                | (CharacterRelationship.target_id == character_id)
            )
        )
        await db.execute(
            delete(CharacterProfile).where(CharacterProfile.character_id == character_id)
        )
        await db.delete(char)
        await db.commit()
    return DataResponse(data=None)
