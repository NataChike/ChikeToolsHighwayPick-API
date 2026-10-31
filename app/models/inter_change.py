<<<<<<< HEAD
from pydantic import BaseModel

class Interchange(BaseModel):
    name: str
    entrance_lat: float
    entrance_lng: float
    exit_lat: float
    exit_lng: float
    type: str  # "IC" or "JCT"
    order: int  # ルート上での通過順(0始まり)
=======
from pydantic import BaseModel

class Interchange(BaseModel):
    name: str
    entrance_lat: float
    entrance_lng: float
    exit_lat: float
    exit_lng: float
    type: str  # "IC" or "JCT"
    order: int  # ルート上での通過順(0始まり)
    here_matched: bool = False  # HERE側の高精度entrance/exit座標が見つかったかどうか
>>>>>>> e4f8f508c694af05d434edec0af347309ba5d666
