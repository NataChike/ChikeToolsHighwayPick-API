from pydantic import BaseModel

from app.models.course_pattern import CoursePattern
from app.models.inter_change import Interchange
from app.models.lat_lng import LatLng

class RouteResponse(BaseModel):
    origin: LatLng
    destination: LatLng
    fastest_route_distance_km: float
    fastest_route_duration_min: float
    fastest_route_toll_yen: int | None
    toll_estimation_note: str | None = None
    interchanges: list[Interchange]
    patterns: list[CoursePattern]
