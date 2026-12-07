from app.config import settings
from app.models.reference_route import ReferenceRoute
from app.models.osrm_route import OsrmRoute
from app.services.osrm_routes import OsrmClient, OsrmError


async def get_reference_route(origin: tuple[float, float], destination: tuple[float, float]) -> ReferenceRoute:
    async with OsrmClient() as client:
        route: OsrmRoute = await client.route(
            'reference',
            origin,
            destination,
            radiuses=(settings.osrm_station_radius_m,) * 2
            )

    if route is None:
        raise OsrmError(
            '参考経路が見つかりません。座標・地図範囲・道路接続を確認してください。',
            reason='reference_no_route',
            status_code=404
            )

    return ReferenceRoute(
        distance_km=round(route.distance_m / 1000, 3),
        duration_min=round(route.duration_s / 60, 3),
        geometry=route.geometry,
    )
