"""Match reference-route geometry against local OSM IC/JCT anchors.
Directional routing endpoints are resolved separately from the OSRM access catalogue.
"""
import asyncio
import json
import logging
import math
import time
from functools import lru_cache
from pathlib import Path

from app.config import settings
from app.models.point_to_segment_projection import PointToSegmentProjection
from app.models.route_ic_jct import RouteIcJct
from app.services.osrm_access import catalogue_junctions

EARTH_RADIUS_M = 6371000.0
BACKEND_ROOT = Path(__file__).resolve().parent.parent.parent
logger = logging.getLogger("highway_route")


def _haversine_m(p1: tuple[float, float], p2: tuple[float, float]) -> float:
    lat1, lng1 = map(math.radians, p1)
    lat2, lng2 = map(math.radians, p2)
    dlat = lat2 - lat1
    dlng = lng2 - lng1
    a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1, math.sqrt(a)))

# ========================================
# IC/JCTの座標と最短ルートの各線分の最短距離を取得
# ========================================

def _point_to_segment_distance_and_fraction(
    p: tuple[float, float], a: tuple[float, float], b: tuple[float, float]
) -> PointToSegmentProjection:
    """点pと線分abの最短距離(メートル概算)。緯度経度を単純に平面近似する。"""
    lat0 = math.radians((a[0] + b[0]) / 2)
    mx = 111320 * math.cos(lat0)  # 経度1度あたりのメートル
    my = 110540  # 緯度1度あたりのメートル

    ax, ay = a[1] * mx, a[0] * my
    bx, by = b[1] * mx, b[0] * my
    px, py = p[1] * mx, p[0] * my

    dx, dy = bx - ax, by - ay
    if dx == 0 and dy == 0:
        return PointToSegmentProjection(
            math.hypot(px - ax, py - ay),
            0.0
            )

    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    proj_x, proj_y = ax + t * dx, ay + t * dy
    return PointToSegmentProjection(
        math.hypot(px - proj_x, py - proj_y),
        t
        )


class JunctionsDataNotFoundError(RuntimeError):
    pass


def _classify_type(item: dict) -> str:
    """
    "IC"(インターチェンジ、一般道との出入口がある) か "JCT"(ジャンクション、
    高速道路同士の接続のみで一般道への出入口が無い) かを判定する。
    データに明示的な "type" フィールドがあればそれを優先し、無い場合は
    名称から推測する(名前に "JCT"/"ジャンクション" を含むかどうか)。
    """
    explicit = item.get("type")
    if explicit in ("IC", "JCT"):
        return explicit

    name = item.get("name", "")
    if "JCT" in name.upper() or "ジャンクション" in name:
        return "JCT"
    return "IC"

# ========================================
# IC/JCTの一覧をjsonからロードする（初回でキャッシュに保存することで、呼ぶ回数は1回）
# ========================================
@lru_cache(maxsize=1)
def _load_ic_jct_list() -> list[dict]:
    """
    ルート上の位置判定用データ(本線上の単一座標)を読み込む。
    プロセス起動後1回だけ読み込み、メモリにキャッシュする。
    """
    # Generated country-wide catalogue carries anchors from the same PBF as the
    # road/ramp boundaries, avoiding a mandatory separate Overpass download.
    generated = catalogue_junctions()
    if generated:
        return [j for j in generated if j.get("type") in {"IC", "JCT"}]
    path = BACKEND_ROOT / settings.junctions_data_path
    if not path.exists():
        raise JunctionsDataNotFoundError(
            f"IC/JCTデータが見つかりません: {path}\n"
            "backend/data/motorway_junctions_japan.json にデータを配置してください"
            "(`python -m scripts.fetch_junctions` で生成できます)。"
        )
    with path.open(encoding="utf-8") as f:
        raw = json.load(f)

    normalized = []
    for item in raw:
        item_type = _classify_type(item)
        if "entrance" in item and "exit" in item:
            # entrance/exit形式で来た場合は、そのentranceを本線判定用の代表点として使う
            pt = item["entrance"]
        else:
            pt = {"lat": item["lat"], "lng": item["lng"]}
        normalized.append({"name": item["name"], "lat": pt["lat"], "lng": pt["lng"], "type": item_type})
    return normalized

# ========================================
# Bounding Box内のIC/JCTの一覧を取得する
# ========================================

def _ic_jct_in_bbox_list(bbox: tuple[float, float, float, float]) -> list[dict]:
    south, west, north, east = bbox
    return [j for j in _load_ic_jct_list() if south <= j["lat"] <= north and west <= j["lng"] <= east]

# ========================================
# 最速経路の座標を基にIC/JCTの一覧を抽出（非同期）
# param: points 最速経路の座標列
# ========================================

async def extract_ic_jct_list_along_route(points: list[tuple[float, float]]) -> list[RouteIcJct]:
    started = time.perf_counter()
    logger.info("IC extraction started")
    try:
        # 重い処理のため別スレッドで実行
        result: list[RouteIcJct] = await asyncio.to_thread(_extract_ic_jct_list_along_route, points)
    except Exception:
        logger.exception("IC extraction failed after %.3fs", time.perf_counter() - started)
        raise
    logger.info("IC extraction completed: count=%d elapsed=%.3fs", len(result), time.perf_counter() - started)
    return result


def _extract_ic_jct_list_along_route(points: list[tuple[float, float]]) -> list[RouteIcJct]:
    if len(points) < 2:
        return []

    lats = [p[0] for p in points]
    lngs = [p[1] for p in points]
    margin = 0.01  # 約1km分の余白
    # 最速経路の座標の最小値、最大値を基にBounding Boxを作成（マージン約1kmを追加）
    bbox = (min(lats) - margin, min(lngs) - margin, max(lats) + margin, max(lngs) + margin)

    ic_jct_list = _ic_jct_in_bbox_list(bbox)
    logger.info("IC extraction workload: points=%d candidates=%d", len(points), len(ic_jct_list))

    # 累積距離(ルート起点からの距離)をポリライン各点について事前計算
    cumulative = [0.0]
    for i in range(1, len(points)):
        cumulative.append(cumulative[-1] + _haversine_m(points[i - 1], points[i]))

    matched: dict[tuple, dict] = {}
    for ic_jct in ic_jct_list:
        ic_jct_point = (ic_jct["lat"], ic_jct["lng"])
        name = ic_jct["name"]
        identity = (name, ic_jct.get("location_id", "legacy"))

        best_dist = float("inf")
        best_progress = 0.0
        for i in range(1, len(points)):
            point_to_segment_projection: PointToSegmentProjection = _point_to_segment_distance_and_fraction(ic_jct_point, points[i - 1], points[i])
            if point_to_segment_projection.distance_m < best_dist:
                best_dist = point_to_segment_projection.distance_m
                best_progress = cumulative[i - 1] + point_to_segment_projection.fraction * (cumulative[i] - cumulative[i - 1])

        if best_dist <= settings.junction_match_radius_m:
            # 同名ICが複数マッチした場合はルート進行順が早い方を採用
            if identity not in matched or best_progress < matched[identity]["progress"]:
                matched[identity] = {
                    "name": name,
                    "anchor_lat": ic_jct["lat"],
                    "anchor_lng": ic_jct["lng"],
                    "type": ic_jct["type"],
                    "progress": best_progress,
                }

    # progressを基に順番入れ替え
    ordered = sorted(matched.values(), key=lambda x: x["progress"])
    return [
        RouteIcJct(
            name=v["name"],
            type=v["type"],
            order=i,
            anchor_lat=v["anchor_lat"],
            anchor_lng=v["anchor_lng"],
        )
        for i, v in enumerate(ordered)
    ]
