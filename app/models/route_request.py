from app.services.search_scope import SearchLevel

from pydantic import BaseModel, Field, model_validator

class RouteRequest(BaseModel):
    # 出発地住所（表示用ラベルとしても使う）
    origin: str

    # 目的地住所（表示用ラベルとしても使う）
    destination: str

    # 検索レベルはスタンダード
    search_level: SearchLevel = "standard"

    # 「現在地」ボタンで取得した座標。指定された場合はGeocodingせず、この座標を直接使う
    origin_lat: float | None = Field(default=None, ge=-90, le=90, allow_inf_nan=False)
    origin_lng: float | None = Field(default=None, ge=-180, le=180, allow_inf_nan=False)

    # 目的地の座標が指定された場合は、この座標を直接使う
    destination_lat: float | None = Field(default=None, ge=-90, le=90, allow_inf_nan=False)
    destination_lng: float | None = Field(default=None, ge=-180, le=180, allow_inf_nan=False)

    # 緯度・経度が片方しか指定されていない場合バリデーションエラー
    @model_validator(mode="after")
    def coordinate_pair(self):
        for role in ("origin", "destination"):
            if (getattr(self, role + "_lat") is None) != (getattr(self, role + "_lng") is None):
                raise ValueError(role + "_latと" + role + "_lngは両方指定してください。")
        return self
