import httpx
from pydantic import BaseModel, ValidationError

from story_app.core.config import settings
from story_app.core.contract import UpstreamServiceException, trace_headers
from story_app.schemas.dto import ConsistencyWarningDTO


class LoreResult(BaseModel):
    valid: bool
    warnings: list[ConsistencyWarningDTO]


class LoreServiceClient:
    def __init__(self, base_url: str | None = None) -> None:
        self.base_url = (base_url or settings.LORE_SERVICE_URL).rstrip("/")

    async def check_consistency(
        self,
        requires: list[int],
        creates: list[int],
        character_ids: list[int],
        references: list[int] | None = None,
    ) -> LoreResult:
        payload = {
            "requires": requires,
            "creates": creates,
            "references": references or [],
            "participating_character_ids": character_ids,
        }
        try:
            async with httpx.AsyncClient(timeout=3.0, trust_env=False) as client:
                res = await client.post(
                    self.base_url + "/api/v1/world-events:check-consistency",
                    json=payload,
                    headers=trace_headers(),
                )
                res.raise_for_status()
                return LoreResult.model_validate(res.json()["data"])
        except (httpx.HTTPError, ValidationError, ValueError, KeyError, TypeError) as exc:
            raise UpstreamServiceException("Lore Service", str(exc)) from exc
