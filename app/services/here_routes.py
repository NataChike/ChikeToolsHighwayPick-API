"""Fetch only the highway fields missing from the local toll database."""
import asyncio
import hashlib
import json
import logging
import math
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path

import httpx

from app.config import settings
from app.services.here_cache import HereCache

HERE_ROUTES_URL = "https://router.hereapi.com/v8/routes"
ROUTE_FIELDS = frozenset({"toll_yen", "distance_km", "duration_min"})
logger = logging.getLogger("highway_route")
BACKEND_ROOT = Path(__file__).resolve().parents[2]
_client = None
_cache = None
_cache_attempted = False
_locks = {}
_startup_lock = asyncio.Lock()
_cache_write_lock = asyncio.Lock()
NEGATIVE_REASONS = frozenset({"no_route", "no_sections", "missing_toll_data", "missing_summary_field"})


async def initialize():
    global _client, _cache, _cache_attempted
    async with _startup_lock:
        if _client is None or _client.is_closed:
            limit = max(1, settings.here_toll_concurrency)
            _client = httpx.AsyncClient(timeout=30, limits=httpx.Limits(
                max_connections=limit, max_keepalive_connections=limit, keepalive_expiry=60))
        if settings.here_cache_enabled and not _cache_attempted:
            _cache_attempted = True
            path = BACKEND_ROOT / settings.here_cache_db_path
            if path.resolve() == (BACKEND_ROOT / settings.toll_rates_db_path).resolve():
                logger.warning("HERE cache disabled: cache path must differ from toll DB")
                return
            cache = HereCache(path)
            try:
                await asyncio.to_thread(cache.initialize)
            except (OSError, ValueError, sqlite3.Error) as exc:
                logger.warning("HERE cache unavailable: %s: %s", type(exc).__name__, exc)
            else:
                _cache = cache


async def close():
    global _client, _cache, _cache_attempted
    if _client is not None:
        await _client.aclose()
    _client = None
    _cache = None
    _cache_attempted = False


async def _cache_get(key):
    if not settings.here_cache_enabled or _cache is None:
        return {}
    try:
        return await asyncio.to_thread(_cache.get, key)
    except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
        logger.warning("HERE cache read skipped: %s: %s", type(exc).__name__, exc)
        return {}


async def _cache_put(key, values, ttl):
    if not settings.here_cache_enabled or _cache is None:
        return
    try:
        async with _cache_write_lock:
            await asyncio.to_thread(_cache.put, key, values, ttl)
    except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
        logger.warning("HERE cache write skipped: %s: %s", type(exc).__name__, exc)


@asynccontextmanager
async def _single_request(key):
    entry = _locks.setdefault(key, {"lock": asyncio.Lock(), "users": 0})
    entry["users"] += 1
    try:
        async with entry["lock"]:
            yield
    finally:
        entry["users"] -= 1
        if not entry["users"]:
            _locks.pop(key, None)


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
    fields = ROUTE_FIELDS if fields is None else frozenset(fields)
    if not fields <= ROUTE_FIELDS:
        raise ValueError("Unknown route field")
    if not fields:
        return {}
    await initialize()
    # Versioned routing semantics; preserve exact coordinates and direction.
    identity = ["v1", HERE_ROUTES_URL, origin, destination, "car", "any", "JPY", "all"]
    key = hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()
    async with _single_request(key):
        cached = await _cache_get(key)
        info = {}
        for field in fields:
            if field in cached:
                try:
                    info[field] = _number(cached[field], integer=field == "toll_yen")
                except (ValueError, TypeError, OverflowError):
                    pass
        missing = fields - info.keys()
        sources = {field: "HERE_CACHE" for field in info}
        call_count = 0
        if missing:
            failure = cached.get("error:" + ",".join(sorted(missing)))
            if isinstance(failure, dict) and failure.get("reason") in NEGATIVE_REASONS:
                raise HereApiError(reason=failure["reason"], status=failure.get("status"),
                                   field=failure.get("field"), call_count=0)
            try:
                fetched = await _fetch_route_info(origin, destination, fields=missing)
            except HereApiError as exc:
                if exc.reason in NEGATIVE_REASONS:
                    await _cache_put(key, {"error:" + ",".join(sorted(missing)): dict(
                        reason=exc.reason, status=exc.status, field=exc.field)},
                        settings.here_cache_negative_ttl_seconds)
                raise
            await _cache_put(key, fetched, settings.here_cache_ttl_seconds)
            info.update(fetched)
            sources.update({field: "HERE" for field in fetched})
            call_count = 1
        if with_metadata:
            info["_sources"] = sources
            info["_here_call_count"] = call_count
        return info


async def get_duration(origin: tuple[float, float], destination: tuple[float, float]) -> float:
    return (await get_route_info(origin, destination, fields={"duration_min"}))["duration_min"]


async def get_toll(origin: tuple[float, float], destination: tuple[float, float]) -> int:
    return (await get_route_info(origin, destination, fields={"toll_yen"}))["toll_yen"]
