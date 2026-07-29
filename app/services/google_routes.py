"""
Google Maps Platform 呼び出しラッパー。

必要なAPI:
  - Geocoding API        : 住所文字列 -> 緯度経度
  - Routes API (v2)       : computeRoutes で最速経路・距離・所要時間・通行料金を取得

Routes API のレスポンスには「通過したIC名」は構造化データとして含まれないため、
IC一覧化は osm_junctions.py 側でポリラインとOSMデータを突き合わせて行う。
"""
import logging

import httpx

from app.config import settings

logger = logging.getLogger("highway_route")

GEOCODE_URL = "https://maps.googleapis.com/maps/api/geocode/json"
ROUTES_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"
ROUTE_MATRIX_URL = "https://routes.googleapis.com/distanceMatrix/v2:computeRouteMatrix"


class GoogleRoutesError(RuntimeError):
    pass


async def geocode(address: str) -> tuple[float, float]:
    """住所文字列を (lat, lng) に変換する"""
    params = {"address": address, "key": settings.google_maps_api_key, "language": "ja", "region": "jp"}
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(GEOCODE_URL, params=params)
    data = resp.json()
    if data.get("status") != "OK" or not data.get("results"):
        raise GoogleRoutesError(f"住所を特定できませんでした: {address} ({data.get('status')})")
    loc = data["results"][0]["geometry"]["location"]
    return loc["lat"], loc["lng"]


async def _compute_routes(
    origin: tuple[float, float],
    destination: tuple[float, float],
    avoid_highways: bool = False,
) -> dict:
    """Routes API computeRoutes を呼び出し、生レスポンス(routes[0])を返す"""
    body = {
        "origin": {"location": {"latLng": {"latitude": origin[0], "longitude": origin[1]}}},
        "destination": {"location": {"latLng": {"latitude": destination[0], "longitude": destination[1]}}},
        "travelMode": "DRIVE",
        "routingPreference": "TRAFFIC_AWARE",
        "extraComputations": ["TOLLS"],
        "routeModifiers": {
            "avoidTolls": False,
            "avoidHighways": avoid_highways,
            # 日本のETC料金を明示的に指定しないと、通行料金が正しく算出されない/0円になることがある
            "tollPasses": ["JP_ETC"],
        },
        # 通行料金は普通車(1台)を想定。将来的に車種選択UIを追加する場合はここを可変にする。
        "languageCode": "ja",
        "units": "METRIC",
    }
    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": settings.google_maps_api_key,
        # 必要なフィールドだけ指定してレスポンスサイズと課金SKUを抑える
        "X-Goog-FieldMask": ",".join(
            [
                "routes.distanceMeters",
                "routes.duration",
                "routes.polyline.encodedPolyline",
                "routes.travelAdvisory.tollInfo",
                "routes.legs.steps.navigationInstruction",
            ]
        ),
    }
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.post(ROUTES_URL, json=body, headers=headers)
    data = resp.json()
    if resp.status_code != 200 or "routes" not in data or not data["routes"]:
        raise GoogleRoutesError(f"ルート取得に失敗しました: {data}")
    return data["routes"][0]


def _extract_toll_yen(route: dict) -> int | None:
    """travelAdvisory.tollInfo から日本円の合計料金を取り出す"""
    toll_info = route.get("travelAdvisory", {}).get("tollInfo")
    if not toll_info:
        # [DEBUG] 料金が取れなかった場合、原因調査のためtravelAdvisory部分をそのまま出力する
        logger.warning(
            "[DEBUG] tollInfoが見つかりませんでした。travelAdvisory=%s",
            route.get("travelAdvisory"),
        )
        return None
    prices = toll_info.get("estimatedPrice", [])
    if not prices:
        logger.warning("[DEBUG] tollInfoはあるがestimatedPriceが空です。tollInfo=%s", toll_info)
    for p in prices:
        if p.get("currencyCode") == "JPY":
            # units(円の整数部) + nanos(小数部、通常0)
            return int(p.get("units", 0))
    return None


def _duration_to_min(duration_str: str) -> float:
    # "1234s" 形式
    seconds = float(duration_str.rstrip("s"))
    return round(seconds / 60, 1)


async def get_fastest_route(origin: tuple[float, float], destination: tuple[float, float]) -> dict:
    """
    手順2: 高速を含めた最速ルートを取得する。
    戻り値: {distance_km, duration_min, toll_yen, encoded_polyline}
    """
    route = await _compute_routes(origin, destination, avoid_highways=False)
    return {
        "distance_km": round(route["distanceMeters"] / 1000, 1),
        "duration_min": _duration_to_min(route["duration"]),
        "toll_yen": _extract_toll_yen(route),
        "encoded_polyline": route["polyline"]["encodedPolyline"],
    }


async def get_segment(
    origin: tuple[float, float],
    destination: tuple[float, float],
    avoid_highways: bool,
) -> dict:
    """
    2点間の距離・所要時間・料金を取得する。
    手順5(IC間の高速区間)や、出発地/目的地とICを結ぶ一般道区間の算出に使う。
    """
    route = await _compute_routes(origin, destination, avoid_highways=avoid_highways)
    return {
        "distance_km": round(route["distanceMeters"] / 1000, 1),
        "duration_min": _duration_to_min(route["duration"]),
        "toll_yen": _extract_toll_yen(route),
    }


async def compute_route_matrix(
    origins: list[tuple[float, float]],
    destinations: list[tuple[float, float]],
    avoid_highways: bool = False,
    include_tolls: bool = False,
) -> list[list[dict | None]]:
    """
    複数origin x 複数destinationの距離・所要時間(・通行料金)を1回のリクエストで
    まとめて取得する(computeRouteMatrix)。個別リクエストの代わりに使うことで
    呼び出し回数を大幅に削減できる。

    各origin-destinationペアは「独立した2点間の直接ルート」として計算されるため、
    複数地点を経由地(stopover)として1本のルートにまとめる方式と違い、
    経由地を無理に通過させることによる遠回り(距離・料金の水増し)が発生しない。

    戻り値: results[i][j] = origins[i] -> destinations[j] の
            {distance_km, duration_min, toll_yen} 経路が見つからない場合はNone
    """
    if not origins or not destinations:
        return []

    body = {
        "origins": [
            {
                "waypoint": {"location": {"latLng": {"latitude": o[0], "longitude": o[1]}}},
                "routeModifiers": {"avoidHighways": avoid_highways, "tollPasses": ["JP_ETC"]},
            }
            for o in origins
        ],
        "destinations": [
            {"waypoint": {"location": {"latLng": {"latitude": d[0], "longitude": d[1]}}}} for d in destinations
        ],
        "travelMode": "DRIVE",
        "routingPreference": "TRAFFIC_AWARE",
        "languageCode": "ja",
        "units": "METRIC",
    }
    field_mask = "originIndex,destinationIndex,distanceMeters,duration,condition,status"
    if include_tolls:
        body["extraComputations"] = ["TOLLS"]
        field_mask += ",travelAdvisory"

    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": settings.google_maps_api_key,
        "X-Goog-FieldMask": field_mask,
    }
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(ROUTE_MATRIX_URL, json=body, headers=headers)
    if resp.status_code != 200:
        raise GoogleRoutesError(f"ルートマトリクスの取得に失敗しました: {resp.text}")

    elements = resp.json()
    results: list[list[dict | None]] = [[None] * len(destinations) for _ in origins]
    for el in elements:
        # プロトJSONの仕様上、0はデフォルト値として省略されることがあるため .get(..., 0)
        oi = el.get("originIndex", 0)
        di = el.get("destinationIndex", 0)
        condition = el.get("condition")
        if condition == "ROUTE_EXISTS" and "distanceMeters" in el:
            toll_yen = None
            if include_tolls:
                toll_info = el.get("travelAdvisory", {}).get("tollInfo")
                if toll_info:
                    for p in toll_info.get("estimatedPrice", []):
                        if p.get("currencyCode") == "JPY":
                            toll_yen = int(p.get("units", 0))
            results[oi][di] = {
                "distance_km": round(el["distanceMeters"] / 1000, 1),
                "duration_min": _duration_to_min(el["duration"]),
                "toll_yen": toll_yen,
            }
    return results

