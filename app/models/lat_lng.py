<<<<<<< HEAD
from pydantic import BaseModel, Field

class LatLng(BaseModel):
    lat: float = Field(ge=-90, le=90, allow_inf_nan=False)
    lng: float = Field(ge=-180, le=180, allow_inf_nan=False)
=======
from pydantic import BaseModel, Field

class LatLng(BaseModel):
    lat: float = Field(ge=-90, le=90, allow_inf_nan=False)
    lng: float = Field(ge=-180, le=180, allow_inf_nan=False)
>>>>>>> e4f8f508c694af05d434edec0af347309ba5d666
