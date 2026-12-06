from pydantic import BaseModel

from app.models.course_pattern import CoursePattern
from app.models.inter_change import Interchange
from app.models.lat_lng import LatLng
from app.services.search_scope import SearchLevel

class SearchSummary(BaseModel):
    detected_ic_count: int
    available_ic_count: int
    selected_ic_count: int
    candidate_pairs: int
    all_candidate_pairs: int


class RouteResponse(BaseModel):
    origin: LatLng
    destination: LatLng
    fastest_route_distance_km: float | None
    fastest_route_duration_min: float | None
    fastest_route_toll_yen: int | None
    toll_estimation_note: str | None = None
    interchanges: list[Interchange]
    search_level: SearchLevel = "standard"
    search_summary: SearchSummary | None = None
    patterns: list[CoursePattern]
