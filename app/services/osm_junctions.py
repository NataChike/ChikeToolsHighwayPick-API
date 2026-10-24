"""
手順3: 最速ルートのポリラインと、事前準備済みのIC/JCTローカルデータを
突き合わせて、ルートが通過するICを順番付きで一覧化する。

2つのデータファイルを役割分担して使う。

1. backend/data/motorway_junctions_japan.json (Overpassベース、単一座標)
   [
     {"name": "浦和IC", "lat": 35.878240, "lng": 139.731514},
     {"name": "江北JCT", "lat": 35.7xx, "lng": 139.7xx, "type": "JCT"},
     ...
   ]
   本線上に正確に乗っている座標のため、「ルートがこのICを通過するか」の判定と
   通過順の並び替えに使う。`scripts/fetch_junctions.py` で生成できる。
   (旧形式との後方互換のため、entrance/exitを別に持つ形式も読み込める)

2. backend/data/here_ic_coordinates.json (HERE Routing API向け、entrance/exit座標)
   [
     {"name": "浦和IC", "entrance": {"lat": ..., "lng": ...}, "exit": {"lat": ..., "lng": ...}}
   ]
   HERE自身がジオコーディングした高精度座標。名前で(1)のデータと突き合わせて、
   料金・一般道区間の計算(Route Matrix / HERE Routing API呼び出し)にのみ使う。
   この座標は本線から数百m離れていることがあり、そのままルート上の位置判定に
   使うと検出漏れが多発することが動作確認で分かったため、用途を分離している。
   対応するエントリが無いICは、(1)の座標をentrance/exit両方に代用する
   (料金取得の精度は下がるが、検出自体はできる)。

"type" ("IC" または "JCT") は任意フィールド。JCT(ジャンクション)は高速道路同士の
接続のみで一般道への出入口を持たない。検索候補への採用はDB登録状況に基づきサービス側で判定する。
明示的に指定が無い場合は名称から自動判定する(名前に "JCT"/"ジャンクション" を含むか)。

実行時に外部APIへ問い合わせることはしない。データが古い/不足している場合は、
このファイルを直接メンテナンスすること。
"""
import asyncio
import json
import logging
import math
import time
from functools import lru_cache
from pathlib import Path

from app.config import settings
from app.services.polyline_utils import decode_polyline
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


def _point_to_segment_distance_m(
    p: tuple[float, float], a: tuple[float, float], b: tuple[float, float]
) -> float:
    """点pと線分abの最短距離(メートル概算)。緯度経度を単純に平面近似する。"""
    lat0 = math.radians((a[0] + b[0]) / 2)
    mx = 111320 * math.cos(lat0)  # 経度1度あたりのメートル
    my = 110540  # 緯度1度あたりのメートル

    ax, ay = a[1] * mx, a[0] * my
    bx, by = b[1] * mx, b[0] * my
    px, py = p[1] * mx, p[0] * my

    dx, dy = bx - ax, by - ay
    if dx == 0 and dy == 0:
        return math.hypot(px - ax, py - ay)

    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    proj_x, proj_y = ax + t * dx, ay + t * dy
    return math.hypot(px - proj_x, py - proj_y)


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


@lru_cache(maxsize=1)
def _load_junctions() -> list[dict]:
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


@lru_cache(maxsize=1)
def _load_here_coordinates() -> dict[str, dict]:
    """
    HERE Routing API向けの高精度entrance/exit座標を、名前をキーにした辞書で読み込む。
    ファイルが無い場合は空辞書を返す(全ICで(1)の座標がentrance/exit両方に代用される)。
    """
    path = BACKEND_ROOT / settings.here_ic_coordinates_path
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as f:
        raw = json.load(f)
    return {item["name"]: {"entrance": item["entrance"], "exit": item["exit"]} for item in raw}


def _junctions_in_bbox(bbox: tuple[float, float, float, float]) -> list[dict]:
    south, west, north, east = bbox
    return [j for j in _load_junctions() if south <= j["lat"] <= north and west <= j["lng"] <= east]


async def extract_interchanges_along_route(encoded_polyline: str) -> list[dict]:
    # Keep the event loop available for worker heartbeats during CPU-heavy matching.
    started = time.perf_counter()
    logger.info("IC extraction started")
    try:
        result = await asyncio.to_thread(_extract_interchanges_along_route, encoded_polyline)
    except Exception:
        logger.exception("IC extraction failed after %.3fs", time.perf_counter() - started)
        raise
    logger.info("IC extraction completed: count=%d elapsed=%.3fs", len(result), time.perf_counter() - started)
    return result


def _extract_interchanges_along_route(encoded_polyline: str) -> list[dict]:
    """
    戻り値: [{name, entrance_lat, entrance_lng, exit_lat, exit_lng, type, order, progress_m}, ...]
            ルート通過順にソート済み、名称重複は除去
    """
    points = decode_polyline(encoded_polyline)
    if len(points) < 2:
        return []

    lats = [p[0] for p in points]
    lngs = [p[1] for p in points]
    margin = 0.01  # 約1km分の余白
    bbox = (min(lats) - margin, min(lngs) - margin, max(lats) + margin, max(lngs) + margin)

    junctions = _junctions_in_bbox(bbox)
    here_coords = _load_here_coordinates()
    logger.info("IC extraction workload: points=%d candidates=%d", len(points), len(junctions))

    # 累積距離(ルート起点からの距離)をポリライン各点について事前計算
    cumulative = [0.0]
    for i in range(1, len(points)):
        cumulative.append(cumulative[-1] + _haversine_m(points[i - 1], points[i]))

    matched: dict[tuple, dict] = {}
    for j in junctions:
        jp = (j["lat"], j["lng"])
        name = j["name"]
        identity = (name, j.get("location_id", "legacy"))

        best_dist = float("inf")
        best_progress = 0.0
        for i in range(1, len(points)):
            seg_dist = _point_to_segment_distance_m(jp, points[i - 1], points[i])
            if seg_dist < best_dist:
                best_dist = seg_dist
                best_progress = cumulative[i - 1]

        if best_dist <= settings.junction_match_radius_m:
            # 同名ICが複数マッチした場合はルート進行順が早い方を採用
            if identity not in matched or best_progress < matched[identity]["progress"]:
                here = here_coords.get(name)
                entrance = here["entrance"] if here else {"lat": j["lat"], "lng": j["lng"]}
                exit_ = here["exit"] if here else {"lat": j["lat"], "lng": j["lng"]}
                matched[identity] = {
                    "name": name,
                    "anchor_lat": j["lat"],
                    "anchor_lng": j["lng"],
                    "entrance_lat": entrance["lat"],
                    "entrance_lng": entrance["lng"],
                    "exit_lat": exit_["lat"],
                    "exit_lng": exit_["lng"],
                    "type": j["type"],
                    "progress": best_progress,
                    "here_matched": here is not None,
                }

    ordered = sorted(matched.values(), key=lambda x: x["progress"])
    return [
        {
            "name": v["name"],
            "anchor_lat": v["anchor_lat"],
            "anchor_lng": v["anchor_lng"],
            "entrance_lat": v["entrance_lat"],
            "entrance_lng": v["entrance_lng"],
            "exit_lat": v["exit_lat"],
            "exit_lng": v["exit_lng"],
            "type": v["type"],
            "order": i,
            "progress_m": v["progress"],
            "here_matched": v["here_matched"],
        }
        for i, v in enumerate(ordered)
    ]
