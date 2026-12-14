import logging
import polyline
import httpx

from app.config import settings
from app.models.reference_route import ReferenceRoute

logger = logging.getLogger("highway_route")
class GoogleRoutesError(RuntimeError):
    pass

async def _compute_routes(
    origin: tuple[float, float],
    destination: tuple[float, float],
    avoid_highways: bool = False,
) -> dict:
    """Routes API computeRoutes を呼び出し、生レスポンス(routes[0])を返す"""
    body = {
        "origin": {"location": {"latLng": {"latitude": origin.lat, "longitude": origin.lng}}},
        "destination": {"location": {"latLng": {"latitude": destination.lat, "longitude": destination.lng}}},
        "travelMode": "DRIVE",
        "routingPreference": "TRAFFIC_UNAWARE",
        "routeModifiers": {
            "avoidTolls": False,
            "avoidHighways": avoid_highways,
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
                "routes.legs.steps.navigationInstruction",
            ]
        ),
    }
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.post(settings.google_routes_url, json=body, headers=headers)
    data = resp.json()
    if resp.status_code != 200 or "routes" not in data or not data["routes"]:
        raise GoogleRoutesError(f"ルート取得に失敗しました: {data}")
    return data["routes"][0]


def _duration_to_min(duration_str: str) -> float:
    # "1234s" 形式
    seconds = float(duration_str.rstrip("s"))
    return round(seconds / 60, 1)


async def get_reference_route(origin: tuple[float, float], destination: tuple[float, float]) -> ReferenceRoute:
    """
    手順2: 高速を含めた最速ルートを取得する。
    戻り値: {distance_km, duration_min, encoded_polyline}
    """
    route = await _compute_routes(origin, destination, avoid_highways=False)

    # encodedPolylineを緯度・経度の配列にデコード
    encoded = route["polyline"]["encodedPolyline"]
    decoded_geometry = polyline.decode(encoded)

    return ReferenceRoute(
        distance_km=round(route["distanceMeters"] / 1000, 1),
        duration_min=_duration_to_min(route["duration"]),
        geometry=decoded_geometry,
    )