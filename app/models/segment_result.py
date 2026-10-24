from pydantic import BaseModel

class SegmentResult(BaseModel):
    distance_km: float
    duration_min: float
    toll_yen: int | None  # 高速区間の料金。取得できない場合はNone