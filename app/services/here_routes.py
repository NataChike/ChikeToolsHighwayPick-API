"""Fetch only the highway fields missing from the local toll database."""
import asyncio
import math

import httpx

from app.config import settings

HERE_ROUTES_URL = "https://router.hereapi.com/v8/routes"
ROUTE_FIELDS = frozenset({"toll_yen", "distance_km", "duration_min"})
_client = None
_startup_lock = asyncio.Lock()


async def initialize():
    global _client
    async with _startup_lock:
        if _client is None or _client.is_closed:
            limit = max(1, settings.here_toll_concurrency)
            _client = httpx.AsyncClient(timeout=30, limits=httpx.Limits(
                max_connections=limit, max_keepalive_connections=limit, keepalive_expiry=60))


async def close():
    global _client
    if _client is not None:
        await _client.aclose()
    _client = None


class HereApiError(RuntimeError):
    def __init__(self, message="高速区間の必要な料金・距離・所要時間を取得できませんでした。",
                 *, reason="unknown", status=None, field=None, call_count=1):
        super().__init__(message)
        self.reason = reason
        self.status = status
        self.field = field
        self.call_count = call_count


class _ResponseError(ValueError):
    def __init__(self, reason, field=None):
        self.reason = reason
        self.field = field
        super().__init__(reason)


def _number(value, *, integer=False):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value < 0
            or (integer and int(value) != value)):
        raise ValueError("Invalid HERE value")
    return value


def _route_info(data: dict, fields=ROUTE_FIELDS) -> dict:
    if not isinstance(data, dict) or not isinstance(data.get("routes"), list):
        raise _ResponseError("invalid_routes")
    if not data["routes"]:
        raise _ResponseError("no_route")
    sections = data["routes"][0]["sections"]
    if not sections:
        raise _ResponseError("no_sections")
    info = {}
    for field, key, divisor in (("distance_km", "length", 1000), ("duration_min", "duration", 60)):
        if field in fields:
            try:
                total = sum(_number(section["summary"][key]) for section in sections)
                info[field] = round(_number(total) / divisor, 1)
            except KeyError:
                raise _ResponseError("missing_summary_field", field) from None
            except (ValueError, TypeError, OverflowError):
                raise _ResponseError("invalid_summary_field", field) from None
    if "toll_yen" in fields:
        total_toll = 0
        has_toll = False
        for section in sections:
            for toll in section.get("tolls", []):
                try:
                    prices = [_number(fare["price"]["value"], integer=True)
                              for fare in toll.get("fares", [])
                              if fare.get("price", {}).get("currency") in (None, "JPY")]
                except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
                    raise _ResponseError("invalid_toll_data", "toll_yen") from None
                if prices:
                    # Preserve the existing undiscounted-fare selection rule.
                    total_toll += int(max(prices))
                    has_toll = True
        if not has_toll:
            raise _ResponseError("missing_toll_data", "toll_yen")
        info["toll_yen"] = total_toll
    return info


async def _fetch_route_info(origin: tuple[float, float], destination: tuple[float, float],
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
        response = await _client.get(HERE_ROUTES_URL, params=params)
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise HereApiError(reason="http_status", status=exc.response.status_code) from None
    except httpx.TimeoutException:
        raise HereApiError(reason="timeout") from None
    except httpx.HTTPError:
        raise HereApiError(reason="transport_error") from None
    try:
        data = response.json()
    except ValueError:
        raise HereApiError(reason="invalid_json", status=response.status_code) from None
    try:
        return _route_info(data, fields)
    except _ResponseError as exc:
        raise HereApiError(reason=exc.reason, field=exc.field, status=response.status_code) from None
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError):
        raise HereApiError(reason="invalid_response_shape", status=response.status_code) from None


async def get_route_info(origin: tuple[float, float], destination: tuple[float, float],
                         *, fields: set[str] | frozenset[str] | None = None,
                         with_metadata: bool = False) -> dict:
    await initialize()
    info = await _fetch_route_info(origin, destination, fields=fields)
    if with_metadata:
        info["_sources"] = {field: "HERE" for field in info}
        info["_here_call_count"] = int(bool(info["_sources"]))
    return info


async def get_duration(origin: tuple[float, float], destination: tuple[float, float]) -> float:
    return (await get_route_info(origin, destination, fields={"duration_min"}))["duration_min"]


async def get_toll(origin: tuple[float, float], destination: tuple[float, float]) -> int:
    return (await get_route_info(origin, destination, fields={"toll_yen"}))["toll_yen"]
