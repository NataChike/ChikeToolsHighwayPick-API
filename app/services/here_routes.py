"""Fetch only the highway fields missing from the local toll database."""
import math

import httpx

from app.config import settings

HERE_ROUTES_URL = "https://router.hereapi.com/v8/routes"
ROUTE_FIELDS = frozenset({"toll_yen", "distance_km", "duration_min"})


class HereApiError(RuntimeError):
    pass


def _number(value, *, integer=False):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value < 0
            or (integer and int(value) != value)):
        raise ValueError("Invalid HERE value")
    return value


def _route_info(data: dict, fields=ROUTE_FIELDS) -> dict:
    sections = data["routes"][0]["sections"]
    if not sections:
        raise ValueError("Empty route")
    info = {}
    for field, key, divisor in (("distance_km", "length", 1000), ("duration_min", "duration", 60)):
        if field in fields:
            total = sum(_number(section["summary"][key]) for section in sections)
            info[field] = round(_number(total) / divisor, 1)
    if "toll_yen" in fields:
        total_toll = 0
        has_toll = False
        for section in sections:
            for toll in section.get("tolls", []):
                prices = [_number(fare["price"]["value"], integer=True)
                          for fare in toll.get("fares", [])
                          if fare.get("price", {}).get("currency") in (None, "JPY")]
                if prices:
                    # Preserve the existing undiscounted-fare selection rule.
                    total_toll += int(max(prices))
                    has_toll = True
        if not has_toll:
            raise ValueError("Missing toll data")
        info["toll_yen"] = total_toll
    return info


async def get_route_info(origin: tuple[float, float], destination: tuple[float, float],
                         *, fields: set[str] | frozenset[str] | None = None) -> dict:
    fields = ROUTE_FIELDS if fields is None else frozenset(fields)
    if not fields <= ROUTE_FIELDS:
        raise ValueError("Unknown route field")
    if not fields:
        return {}
    params = {
        "origin": f"{origin[0]},{origin[1]}",
        "destination": f"{destination[0]},{destination[1]}",
        "transportMode": "car", "departureTime": "any",
        "return": "summary,tolls" if "toll_yen" in fields else "summary",
        "apiKey": settings.here_api_key,
    }
    if "toll_yen" in fields:
        params.update({"currency": "JPY", "tolls[transponders]": "all"})
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.get(HERE_ROUTES_URL, params=params)
        response.raise_for_status()
        return _route_info(response.json(), fields)
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError):
        raise HereApiError("高速区間の必要な料金・距離・所要時間を取得できませんでした。") from None


async def get_duration(origin: tuple[float, float], destination: tuple[float, float]) -> float:
    return (await get_route_info(origin, destination, fields={"duration_min"}))["duration_min"]


async def get_toll(origin: tuple[float, float], destination: tuple[float, float]) -> int:
    return (await get_route_info(origin, destination, fields={"toll_yen"}))["toll_yen"]
