from dataclasses import dataclass
from typing import Literal

type: Literal["origin", "destination"]

@dataclass(frozen=True)
class GeocodingResult:
    coordinates: tuple[float, float]
    address: str