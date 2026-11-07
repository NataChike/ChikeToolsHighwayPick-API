from pydantic import BaseModel

class SegmentResult(BaseModel):
    distance_km: float
    duration_min: float
    toll_yen: int | None  # 高速区間の料金。取得できない場合はNone
    # Encoded polyline, precision 6; decoded coordinates are [lat, lng].
    geometry_polyline6: str | None = None
