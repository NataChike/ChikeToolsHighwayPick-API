<<<<<<< HEAD
from pydantic import BaseModel, Field, model_validator

class RouteRequest(BaseModel):
    origin: str  # 住所(ABRで座標化する)。表示用ラベルとしても使う
    destination: str
    # 「現在地」ボタンで取得した座標。指定された場合はGeocodingせず、この座標を直接使う
    origin_lat: float | None = Field(default=None, ge=-90, le=90, allow_inf_nan=False)
    origin_lng: float | None = Field(default=None, ge=-180, le=180, allow_inf_nan=False)

    # Facilities/stations may be supplied by coordinates when ABR cannot resolve a name.
    destination_lat: float | None = Field(default=None, ge=-90, le=90, allow_inf_nan=False)
    destination_lng: float | None = Field(default=None, ge=-180, le=180, allow_inf_nan=False)

    @model_validator(mode="after")
    def coordinate_pair(self):
        for role in ("origin", "destination"):
            if (getattr(self, role + "_lat") is None) != (getattr(self, role + "_lng") is None):
                raise ValueError(role + "_latと" + role + "_lngは両方指定してください。")
        return self
=======
from pydantic import BaseModel, Field, model_validator

class RouteRequest(BaseModel):
    origin: str  # 住所 or 施設名(自由入力、Geocoding APIで座標化する)。表示用ラベルとしても使う
    destination: str
    # 「現在地」ボタンで取得した座標。指定された場合はGeocodingせず、この座標を直接使う
    origin_lat: float | None = Field(default=None, ge=-90, le=90, allow_inf_nan=False)
    origin_lng: float | None = Field(default=None, ge=-180, le=180, allow_inf_nan=False)

    @model_validator(mode="after")
    def coordinate_pair(self):
        if (self.origin_lat is None) != (self.origin_lng is None):
            raise ValueError("origin_latとorigin_lngは両方指定してください。")
        return self
>>>>>>> e4f8f508c694af05d434edec0af347309ba5d666
