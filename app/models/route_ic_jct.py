from dataclasses import dataclass

@dataclass
class RouteIcJct:
    name: str
    type: str
    order: int
    anchor_lat: float | None = None
    anchor_lng: float | None = None
    name_source: str = "osm"
    progress_m: float = 0.0