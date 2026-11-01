from app.services.search_scope import SearchLevel

from pydantic import BaseModel, Field, model_validator

class RouteRequest(BaseModel):
    origin: str  # 住所(ABRで座標化する)。表示用ラベルとしても使う
    destination: str
    search_level: SearchLevel = "standard"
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
