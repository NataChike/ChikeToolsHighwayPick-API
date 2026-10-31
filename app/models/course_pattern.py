from pydantic import BaseModel

from app.models.segment_result import SegmentResult

class CoursePattern(BaseModel):
    entry: str
    exit: str
    entry_lat: float
    entry_lng: float
    exit_lat: float
    exit_lng: float
    # 出発地 -> 入口(一般道)
    approach: SegmentResult
    # 入口 -> 出口(高速)
    highway: SegmentResult
    # 出口 -> 目的地(一般道)
    departure: SegmentResult
    total_distance_km: float
    total_duration_min: float
    total_toll_yen: int
    pricing_note: str | None = None
<<<<<<< HEAD
    entry_access_id: str | None = None
    exit_access_id: str | None = None
=======
    entry_access_id: str | None = None
    exit_access_id: str | None = None
>>>>>>> e4f8f508c694af05d434edec0af347309ba5d666
