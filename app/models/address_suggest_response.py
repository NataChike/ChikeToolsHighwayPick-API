from typing import Any
from pydantic import BaseModel, ConfigDict


class AddressSuggestResponse(BaseModel):
    model_config = ConfigDict(extra="allow")
    place_id: int | None = None
    licence: str | None = None
    osm_type: str | None = None
    osm_id: int | None = None
    lat: str
    lon: str
    category: str | None = None
    type: str | None = None
    place_rank: int | None = None
    importance: float | None = None
    addresstype: str | None = None
    name: str | None = None
    display_name: str
    address: dict[str, Any] | None = None
    boundingbox: list[str] | None = None