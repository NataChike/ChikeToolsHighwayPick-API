from pydantic import BaseModel

class RouteRequest(BaseModel):
    origin: str  # 住所 or 施設名(自由入力、Geocoding APIで座標化する)。表示用ラベルとしても使う
    destination: str
    # 「現在地」ボタンで取得した座標。指定された場合はGeocodingせず、この座標を直接使う
    origin_lat: float | None = None
    origin_lng: float | None = None