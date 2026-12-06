from dataclasses import dataclass
from functools import cached_property
from app.services.route_geometry import encode_polyline6

@dataclass(frozen=True)
class OsrmRoute:
    # 経路全体の距離（メートル）
    distance_m: float
    # 経路全体の所要時間（秒）
    duration_s: float
    # 経路が通る場所を表す座標列
    geometry: tuple[tuple[float, float], ...]
    # OSRMが道路上に補正した始点・終点の座標
    snapped: tuple[tuple[float, float], tuple[float, float]]
    # Uターンが含まれるかどうか
    has_uturn: bool

    @cached_property
    def geometry_polyline6(self):
        return encode_polyline6(self.geometry)

    def segment(self, toll_yen=None):
        return dict(distance_km=round(self.distance_m / 1000, 3),
                    duration_min=round(self.duration_s / 60, 3), toll_yen=toll_yen,
                    geometry_polyline6=self.geometry_polyline6)