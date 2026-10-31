from pydantic import BaseModel

class Interchange(BaseModel):
    name: str
    entrance_lat: float
    entrance_lng: float
    exit_lat: float
    exit_lng: float
    type: str  # "IC" or "JCT"
    order: int  # ルート上での通過順(0始まり)
