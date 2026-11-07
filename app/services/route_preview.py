"""Distance/time-only list, with one verified route computed on request."""
import asyncio
import json
import logging
import secrets
import sqlite3
import time
import zlib
from dataclasses import asdict

import httpx

from app.config import settings
from app.models.course_pattern import CoursePattern
from app.models.inter_change import Interchange
from app.models.route_response import RouteResponse
from app.services import highway_pricing, osrm_runtime
from app.services.osrm_corridor import Corridor
from app.services.osrm_routes import Endpoint, OsrmClient, OsrmError, coordinates, gap_m, number, _base_url

log = logging.getLogger("highway_route")
PREVIEW_TTL = 900
MAX_BYTES = 16 * 1024 * 1024


class TableUnavailable(Exception):
    pass


async def table_metrics(client, mode, sources, destinations, station=None):
    """Endpoint objects carry the same directional bearings as detailed Route."""
    size = settings.osrm_table_batch_size
    result = {}
    for si in range(0, len(sources), size):
        for di in range(0, len(destinations), size):
            a, b = sources[si:si+size], destinations[di:di+size]
            points = a + b
            radiuses = [settings.osrm_station_radius_m if p is station else settings.osrm_endpoint_radius_m
                        for p in points]
            bearings = [p.highway_bearing if mode == "highway" else p.surface_bearing for p in points]
            params = dict(
                sources=";".join(map(str, range(len(a)))),
                destinations=";".join(map(str, range(len(a), len(points)))),
                annotations="duration,distance", generate_hints="false",
                radiuses=";".join(map(str, radiuses)),
                bearings=";".join(f"{v[0]},{v[1]}" if v else "" for v in bearings),
            )
            path = ";".join(f"{p.lng:.7f},{p.lat:.7f}" for p in points)
            try:
                started = time.perf_counter()
                async with client.semaphore:
                    client.calls += 1
                    client.metrics[f"{mode}_preview_table"] += 1
                    response = await client.client.get(
                        _base_url(mode) + "/table/v1/driving/" + path, params=params,
                        timeout=min(20, settings.osrm_timeout_seconds))
                client.timings[f"{mode}_preview_table_http_s"] += time.perf_counter() - started
                data = response.json()
                if response.status_code != 200 or data["code"] != "Ok":
                    raise TableUnavailable(f"{mode} table HTTP {response.status_code}")
                waypoints = data["sources"] + data["destinations"]
                if len(data["sources"]) != len(a) or len(data["destinations"]) != len(b):
                    raise TableUnavailable("unexpected waypoint count")
                for p, radius, w in zip(points, radiuses, waypoints):
                    lng, lat = w["location"]
                    if gap_m(p.coordinates, coordinates(lat, lng)) > radius + 0.5:
                        raise TableUnavailable("snap outside search radius")
                durations, distances = data["durations"], data["distances"]
                if any(len(rows) != len(a) or any(len(r) != len(b) for r in rows)
                       for rows in (durations, distances)):
                    raise TableUnavailable("unexpected table size")
                for i, p in enumerate(a):
                    for j, q in enumerate(b):
                        t, d = durations[i][j], distances[i][j]
                        if t is None and d is None:
                            result[p, q] = None
                        else:
                            result[p, q] = (number(t), number(d))
            except TableUnavailable:
                raise
            except (httpx.HTTPError, ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError) as exc:
                raise TableUnavailable(f"{mode} table: {type(exc).__name__}") from exc
    return result


def save_preview(payload):
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    if len(raw) > 8 * 1024 * 1024:
        raise TableUnavailable("preview payload too large")
    blob = zlib.compress(raw)
    token = secrets.token_urlsafe(24)
    now = time.time()
    with osrm_runtime.database() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS route_previews (
            token TEXT PRIMARY KEY, expires REAL NOT NULL, payload BLOB NOT NULL)""")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM route_previews WHERE expires<=?", (now,))
        conn.execute("INSERT INTO route_previews VALUES(?,?,?)", (token, now + PREVIEW_TTL, blob))
        total = 0
        for i, (key, size) in enumerate(conn.execute(
                "SELECT token,length(payload) FROM route_previews ORDER BY expires DESC").fetchall()):
            total += size
            if i >= 64 or total > MAX_BYTES:
                conn.execute("DELETE FROM route_previews WHERE token=?", (key,))
    return token


def load_preview(token):
    with osrm_runtime.database() as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='route_previews'").fetchone():
            return None
        row = conn.execute("SELECT payload FROM route_previews WHERE token=? AND expires>?",
                           (token, time.time())).fetchone()
    return json.loads(zlib.decompress(row[0])) if row else None


def segment(value, toll=None):
    return dict(duration_min=round(value[0]/60, 3), distance_km=round(value[1]/1000, 3), toll_yen=toll)


async def build_preview(client, *, origin, destination, fastest, endpoints, eligible, quotes,
                        route_names, response_fields, display_endpoints=None):
    if not eligible:
        return None  # keep existing empty-result messages
    entries = list(dict.fromkeys(p for i, _ in eligible for p in endpoints[i][1]["entrances"]))
    exits = list(dict.fromkeys(p for _, j in eligible for p in endpoints[j][1]["exits"]))
    start, end = Endpoint("preview-origin", *origin), Endpoint("preview-destination", *destination)
    try:
        approaches = await table_metrics(client, "surface", [start], entries, station=start)
        highways = await table_metrics(client, "highway", entries, exits)
        departures = await table_metrics(client, "surface", exits, [end], station=end)
        rows, patterns = [], []
        for i, j in eligible:
            entry, ep = endpoints[i]
            exit_, xp = endpoints[j]
            name_pair = (entry["name"], exit_["name"])
            quote = quotes[name_pair].quote
            candidates = []
            for a in ep["entrances"]:
                for b in xp["exits"]:
                    values = (approaches[start, a], highways[a, b], departures[b, end])
                    if all(v is not None for v in values):
                        candidates.append((sum(v[0] for v in values), a, b, values))
            if not candidates:
                continue
            _, a, b, values = min(candidates, key=lambda x: x[0])
            rows.append(dict(entry=name_pair[0], exit=name_pair[1],
                             choices=[[asdict(x), asdict(y)] for _, x, y, _ in
                                      sorted(candidates, key=lambda x: x[0])],
                             toll=quote.toll_yen))
            patterns.append(dict(entry=name_pair[0], exit=name_pair[1], entry_lat=a.lat,
                entry_lng=a.lng, exit_lat=b.lat, exit_lng=b.lng, entry_access_id=a.id,
                exit_access_id=b.id, approach=segment(values[0]), highway=segment(values[1], quote.toll_yen),
                departure=segment(values[2]), total_distance_km=round(sum(v[1] for v in values)/1000, 2),
                total_duration_min=round(sum(v[0] for v in values)/60, 1), total_toll_yen=quote.toll_yen,
                pricing_note="時間・距離は概算です。地図を開くと経路と接続を確認します。" +
                             highway_pricing.pricing_note(quote)))
        if not patterns:
            return None
        token = await asyncio.to_thread(save_preview, dict(origin=origin, destination=destination,
                       geometry=fastest["geometry"], route_names=route_names, rows=rows,
                       osrm_version=settings.osrm_data_version))
    except (TableUnavailable, OSError, sqlite3.Error, KeyError) as exc:
        log.info("Route summary unavailable; using detailed calculation: %s", exc)
        return None
    for i, pattern in enumerate(patterns):
        pattern["detail_token"] = f"{token}.{i}"
    display = []
    for ic, points in (display_endpoints if display_endpoints is not None else endpoints):
        a = (points["entrances"] or points["exits"])[0]
        b = (points["exits"] or points["entrances"])[0]
        display.append(Interchange(name=ic["name"], entrance_lat=a.lat, entrance_lng=a.lng,
                                   exit_lat=b.lat, exit_lng=b.lng, type=ic["type"], order=ic["order"]))
    log.info("Route summary: patterns=%d counts=%s seconds=%s", len(patterns), dict(client.metrics),
             {k: round(v, 3) for k, v in client.timings.items()})
    return RouteResponse(origin=dict(lat=origin[0], lng=origin[1]),
        destination=dict(lat=destination[0], lng=destination[1]),
        fastest_route_distance_km=fastest["distance_km"], fastest_route_duration_min=fastest["duration_min"],
        fastest_route_toll_yen=None,
        toll_estimation_note="一覧の時間・距離は概算です。料金は料金DBの値です。経路は地図ボタンで確認できます。",
        interchanges=display,
        patterns=[CoursePattern(**p) for p in sorted(patterns,
                  key=lambda p: (p["total_toll_yen"], p["total_duration_min"]))], **response_fields)


async def get_detail(token, index):
    try:
        payload = await asyncio.to_thread(load_preview, token)
    except (sqlite3.Error, OSError, ValueError, zlib.error) as exc:
        raise OsrmError("地図の準備に失敗しました。再検索してください。", status_code=503) from exc
    if not payload or index >= len(payload["rows"]) or payload["osrm_version"] != settings.osrm_data_version:
        raise OsrmError("検索結果の有効期限が切れました。再検索してください。", status_code=404)
    row = payload["rows"][index]
    names = [{"name": row["entry"]}, {"name": row["exit"]}]
    quotes = await highway_pricing.get_quotes(names, [(0, 1)], route_names=payload["route_names"])
    result = quotes.get((row["entry"], row["exit"]))
    quote = result.quote if result else None
    if quote is None or quote.toll_yen != row["toll"]:
        raise OsrmError("料金または利用条件が変わりました。再検索してください。", status_code=409)
    start_radius, end_radius = settings.osrm_station_radius_m, settings.osrm_endpoint_radius_m
    corridor = Corridor(payload["geometry"], settings.osrm_corridor_radius_m)
    routes = None
    cache = {}
    async with OsrmClient() as client:
        for left, right in row["choices"]:
            a, b = Endpoint(**left), Endpoint(**right)
            def key(role, p):
                return role, p.coordinates, tuple(p.surface_bearing or ())
            ka, kb = key("entry", a), key("exit", b)
            if ka not in cache:
                cache[ka] = await client.route("surface", payload["origin"], a.coordinates,
                                radiuses=(start_radius, end_radius), bearings=(None, a.surface_bearing))
            approach = cache[ka]
            if approach is None:
                continue
            highway = await client.route("highway", a.coordinates, b.coordinates,
                                         bearings=(a.highway_bearing, b.highway_bearing))
            if (highway is None
                    or gap_m(approach.snapped[1], highway.snapped[0]) > settings.osrm_connection_gap_m
                    or not corridor.accepts(highway)):
                continue
            if kb not in cache:
                cache[kb] = await client.route("surface", b.coordinates, payload["destination"],
                                radiuses=(end_radius, start_radius), bearings=(b.surface_bearing, None))
            departure = cache[kb]
            if departure is not None and gap_m(highway.snapped[1], departure.snapped[0]) <= settings.osrm_connection_gap_m:
                routes = (approach, highway, departure)
                break
    if routes is None:
        raise OsrmError("この候補の経路・接続を確認できませんでした。別の候補を選んでください。", status_code=422)
    return dict(entry=row["entry"], exit=row["exit"], total_toll_yen=quote.toll_yen,
                total_distance_km=round(sum(r.distance_m for r in routes)/1000, 2),
                total_duration_min=round(sum(r.duration_s for r in routes)/60, 1),
                has_uturn=any(r.has_uturn for r in routes), paths=[r.geometry for r in routes])
