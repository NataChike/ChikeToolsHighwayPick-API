"""Bounded, self-hosted OSRM routing; coordinates in Python are (lat, lng)."""
import asyncio
import math
import time
from collections import Counter
from dataclasses import asdict, dataclass
from typing import Literal
from urllib.parse import urlsplit

import httpx

from app.config import settings
from app.services import osrm_runtime


class OsrmError(RuntimeError):
    def __init__(self, message, *, reason="backend", status_code=502):
        super().__init__(message)
        self.reason = reason
        self.status_code = status_code


@dataclass(frozen=True)
class Endpoint:
    id: str
    lat: float
    lng: float
    surface_bearing: tuple[int, int] | None = None
    highway_bearing: tuple[int, int] | None = None

    @property
    def coordinates(self):
        return self.lat, self.lng


@dataclass(frozen=True)
class Route:
    distance_m: float
    duration_s: float
    geometry: tuple[tuple[float, float], ...]
    snapped: tuple[tuple[float, float], tuple[float, float]]
    has_uturn: bool

    def segment(self, toll_yen=None):
        return dict(distance_km=round(self.distance_m / 1000, 3),
                    duration_min=round(self.duration_s / 60, 3), toll_yen=toll_yen)


def number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("not a number")
    if not math.isfinite(value) or value < 0:
        raise ValueError("invalid number")
    return float(value)


def coordinates(lat, lng):
    if isinstance(lat, bool) or isinstance(lng, bool):
        raise ValueError("invalid coordinate")
    lat, lng = float(lat), float(lng)
    if not (math.isfinite(lat) and math.isfinite(lng) and -90 <= lat <= 90 and -180 <= lng <= 180):
        raise ValueError("invalid coordinate")
    return lat, lng


def gap_m(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = (math.sin((lat2-lat1)/2)**2
         + math.cos(lat1)*math.cos(lat2)*math.sin((lon2-lon1)/2)**2)
    return 12742000 * math.asin(math.sqrt(min(1, h)))


def _base_url(mode):
<<<<<<< HEAD
    urls = {"surface": settings.osrm_surface_url, "highway": settings.osrm_highway_url,
            "reference": settings.osrm_reference_url}
    if mode not in urls:
        raise ValueError("unknown OSRM graph")
    url = urls[mode].rstrip("/")
    if mode == "reference" and url in {settings.osrm_surface_url.rstrip("/"),
                                      settings.osrm_highway_url.rstrip("/")}:
        raise OsrmError("参考経路には一般道と高速を含む専用OSRMを設定してください。",
                        reason="configuration", status_code=503)
=======
    url = (settings.osrm_surface_url if mode == "surface" else settings.osrm_highway_url).rstrip("/")
>>>>>>> e4f8f508c694af05d434edec0af347309ba5d666
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise OsrmError("OSRM接続URLの設定が不正です。", reason="configuration", status_code=503)
    # Never silently fall back to a public OSRM graph with the wrong profile.
    if parsed.hostname in {"router.project-osrm.org", "routing.openstreetmap.de"}:
        raise OsrmError("自前OSRMのURLを設定してください。", reason="configuration", status_code=503)
    return url


class OsrmClient:
    """One client per route request. HTTP concurrency is bounded within that request."""
    def __init__(self, client=None):
        self.client = client
        self.owned = client is None
        self.semaphore = asyncio.Semaphore(settings.osrm_concurrency)
        self.calls = 0
        self.metrics = Counter()
        self.timings = Counter()

    async def __aenter__(self):
        if self.owned:
            self.client = httpx.AsyncClient(
<<<<<<< HEAD
                timeout=settings.osrm_timeout_seconds, follow_redirects=False, trust_env=False,
=======
                timeout=settings.osrm_timeout_seconds, follow_redirects=False,
>>>>>>> e4f8f508c694af05d434edec0af347309ba5d666
                limits=httpx.Limits(max_connections=settings.osrm_concurrency,
                                    max_keepalive_connections=settings.osrm_concurrency))
        return self

    async def __aexit__(self, *args):
        if self.owned:
            await self.client.aclose()

<<<<<<< HEAD
    async def route(self, mode: Literal["surface", "highway", "reference"], origin, destination,
                    *, radiuses=None, bearings=(None, None)):
        if mode not in {"surface", "highway", "reference"}:
=======
    async def route(self, mode: Literal["surface", "highway"], origin, destination,
                    *, radiuses=None, bearings=(None, None)):
        if mode not in {"surface", "highway"}:
>>>>>>> e4f8f508c694af05d434edec0af347309ba5d666
            raise ValueError("unknown OSRM graph")
        origin = coordinates(*origin)
        destination = coordinates(*destination)
        radiuses = radiuses or (settings.osrm_endpoint_radius_m,) * 2
        params = dict(overview="full", geometries="geojson", steps="true",
                      generate_hints="false", radiuses=";".join(str(r) for r in radiuses))
        if any(b is not None for b in bearings):
            params["bearings"] = ";".join(f"{b[0]},{b[1]}" if b else "" for b in bearings)
        path = ";".join(f"{lng:.7f},{lat:.7f}" for lat, lng in (origin, destination))
        url = _base_url(mode) + "/route/v1/driving/" + path
        # Only the highway graph is cached across searches. Each request still
        # checks its own corridor and graph boundaries against this route.
        cache_key = None
        if mode == "highway" and settings.osrm_data_version:
            cache_key = osrm_runtime.fingerprint(
                ["route-v1", settings.osrm_data_version, url, params])
            cached = osrm_runtime.cache_get(cache_key)
            if cached is not None:
                try:
                    result = Route(number(cached["distance_m"]), number(cached["duration_s"]),
                                   tuple(coordinates(*p) for p in cached["geometry"]),
                                   tuple(coordinates(*p) for p in cached["snapped"]),
                                   bool(cached["has_uturn"]))
                    if len(result.snapped) != 2 or len(result.geometry) < 2:
                        raise ValueError("invalid cached route")
                    self.metrics["cache_hits"] += 1
                    return result
                except (KeyError, TypeError, ValueError):
                    pass
        started = time.perf_counter()
        try:
            async with self.semaphore:
                self.calls += 1
                self.metrics[mode + "_route"] += 1
                response = await self.client.get(url, params=params)
        except httpx.TimeoutException:
            raise OsrmError("OSRMの応答がタイムアウトしました。", reason="timeout") from None
        except httpx.HTTPError:
            raise OsrmError("OSRMへ接続できません。起動状態とURLを確認してください。", reason="connection") from None
        finally:
            self.timings[mode + "_http_s"] += time.perf_counter() - started
        try:
            data = response.json()
            if not isinstance(data, dict):
                raise ValueError("invalid object")
            if data.get("code") in {"NoRoute", "NoSegment"} and response.status_code in {200, 400}:
                return None
            if response.status_code != 200 or data.get("code") != "Ok":
                raise ValueError("invalid status")
            raw = data["routes"][0]
            distance, duration = number(raw["distance"]), number(raw["duration"])
            geometry = raw["geometry"]
            if geometry["type"] != "LineString" or len(geometry["coordinates"]) < 2:
                raise ValueError("invalid geometry")
            points = tuple(coordinates(lat, lng) for lng, lat in geometry["coordinates"])
            if len(data["waypoints"]) != 2:
                raise ValueError("invalid waypoints")
            snapped = []
            for expected, radius, waypoint in zip((origin, destination), radiuses, data["waypoints"]):
                lng, lat = waypoint["location"]
                point = coordinates(lat, lng)
                if number(waypoint["distance"]) > radius + 0.1 or gap_m(expected, point) > radius + 0.5:
                    return None
                snapped.append(point)
            # Reject inconsistent geometry rather than connecting unrelated segments.
            if gap_m(points[0], snapped[0]) > 2 or gap_m(points[-1], snapped[-1]) > 2:
                raise ValueError("geometry does not match waypoints")
            uturn = any(step.get("maneuver", {}).get("modifier") == "uturn"
                        for leg in raw.get("legs", []) for step in leg.get("steps", []))
            result = Route(distance, duration, points, tuple(snapped), uturn)
            if cache_key:
                osrm_runtime.cache_put(cache_key, asdict(result))
            return result
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError):
            raise OsrmError("OSRMから不正な応答を受信しました。", reason="invalid_response") from None

    async def durations(self, sources, destinations):
        """Batched highway duration matrix with the SAME snaps/bearings as route.

        Missing keys mean unsupported batch: caller must use individual routing.
        A present None is an actual unreachable cell, never a straight-line estimate.
        """
        result = {}
        size = settings.osrm_table_batch_size
        for offset in range(0, len(sources), size):
            source_batch = sources[offset:offset + size]
            for target_offset in range(0, len(destinations), size):
                target_batch = destinations[target_offset:target_offset + size]
                points = source_batch + target_batch
                path = ';'.join(f'{p.lng:.7f},{p.lat:.7f}' for p in points)
                params = {
                    'sources': ';'.join(str(i) for i in range(len(source_batch))),
                    'destinations': ';'.join(str(i) for i in range(len(source_batch), len(points))),
                    'annotations': 'duration', 'generate_hints': 'false',
                    'radiuses': ';'.join(str(settings.osrm_endpoint_radius_m) for _ in points),
                }
                if any(p.highway_bearing for p in points):
                    params['bearings'] = ';'.join(
                        f'{p.highway_bearing[0]},{p.highway_bearing[1]}' if p.highway_bearing else ''
                        for p in points)
                started = time.perf_counter()
                try:
                    async with self.semaphore:
                        self.calls += 1
                        self.metrics['highway_table'] += 1
                        response = await self.client.get(
                            _base_url('highway') + '/table/v1/driving/' + path, params=params)
                except httpx.TimeoutException:
                    raise OsrmError('OSRM一括計算がタイムアウトしました。', reason='timeout') from None
                except httpx.HTTPError:
                    raise OsrmError('OSRMへ接続できません。', reason='connection') from None
                finally:
                    self.timings['table_http_s'] += time.perf_counter() - started
                if response.status_code in {413, 414}:
                    self.metrics['table_fallback_batches'] += 1
                    continue
                try:
                    data = response.json()
                    # An unsnappable endpoint must not invalidate the other endpoints.
                    if response.status_code in {200, 400, 404, 413, 414} and data.get('code') in {
                            'NoSegment', 'NoTable', 'TooBig', 'InvalidService', 'InvalidOptions'}:
                        self.metrics['table_fallback_batches'] += 1
                        continue
                    if response.status_code != 200 or data.get('code') != 'Ok':
                        raise ValueError('invalid table status')
                    rows = data['durations']
                    if len(rows) != len(source_batch) or any(len(r) != len(target_batch) for r in rows):
                        raise ValueError('invalid matrix size')
                    valid = []
                    for batch, field in ((source_batch, 'sources'), (target_batch, 'destinations')):
                        waypoints = data[field]
                        if len(waypoints) != len(batch):
                            raise ValueError('invalid table waypoints')
                        accepted = []
                        for p, waypoint in zip(batch, waypoints):
                            lng, lat = waypoint['location']
                            accepted.append(gap_m(p.coordinates, coordinates(lat, lng)) <=
                                            settings.osrm_endpoint_radius_m + 0.5)
                        valid.append(accepted)
                    # Validate the complete matrix before adding any cell.
                    values = [[None if v is None else number(v) for v in row] for row in rows]
                    for i, ep in enumerate(source_batch):
                        for j, xp in enumerate(target_batch):
                            if valid[0][i] and valid[1][j]:
                                result[ep, xp] = values[i][j]
                except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError):
                    raise OsrmError('OSRM一括計算から不正な応答を受信しました。',
                                    reason='invalid_response') from None
        return result
