from dataclasses import dataclass
from typing import Any


@dataclass
class ReferenceRoute:
    distance_km: float
    duration_min: float
    geometry: Any