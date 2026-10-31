<<<<<<< HEAD
"""OSRM reference corridor + local OSRM segments + read-only database fares."""
=======
"""Google reference corridor + local OSRM segments + read-only database fares."""
>>>>>>> e4f8f508c694af05d434edec0af347309ba5d666
import asyncio
import logging
import time
from pathlib import Path
from collections import Counter
from itertools import combinations

from fastapi import HTTPException

from app.config import settings
from app.models.course_pattern import CoursePattern
from app.models.inter_change import Interchange
from app.models.lat_lng import LatLng
from app.models.route_response import RouteResponse
from app.models.segment_result import SegmentResult
<<<<<<< HEAD
from app.services import geocoding, reference_routes, highway_pricing, toll_rates
=======
from app.services import geocoding, google_routes, highway_pricing, toll_rates
>>>>>>> e4f8f508c694af05d434edec0af347309ba5d666
from app.services.osm_junctions import JunctionsDataNotFoundError, extract_interchanges_along_route
from app.services.osrm_access import for_interchange, resolve_interchange
from app.services.osrm_runtime import record_access
from app.services.osrm_verified_roles import absent_role_source
from app.services.osrm_corridor import Corridor
from app.services.osrm_routes import OsrmClient, OsrmError, gap_m
<<<<<<< HEAD
=======
from app.services.polyline_utils import decode_polyline
>>>>>>> e4f8f508c694af05d434edec0af347309ba5d666

logger = logging.getLogger("highway_route")
# One active route calculation per process protects the Pi from quadratic fan-out.
# Deploy with one worker; more workers multiply these limits.
_active = asyncio.Semaphore(1)
_pending = asyncio.Semaphore(settings.osrm_max_pending_requests)


async def bounded_calculation(callback):
    acquired_pending = acquired_active = False
    try:
        try:
            await asyncio.wait_for(_pending.acquire(), settings.osrm_queue_timeout_seconds)
            acquired_pending = True
            await asyncio.wait_for(_active.acquire(), settings.osrm_queue_timeout_seconds)
            acquired_active = True
        except asyncio.TimeoutError:
            raise HTTPException(status_code=503, detail="経路計算中です。少し待って再試行してください。") from None
        try:
            return await asyncio.wait_for(callback(), settings.osrm_calculation_timeout_seconds)
        except asyncio.TimeoutError:
            raise HTTPException(status_code=504, detail="経路計算の制限時間を超えました。") from None
    finally:
        if acquired_active:
            _active.release()
        if acquired_pending:
            _pending.release()


class RouteService:
    async def compute_route_patterns(self, req):
        return await bounded_calculation(lambda: self._compute(req))

    async def _compute(self, req):
        try:
            return await self._calculate(req)
        except geocoding.GeocodingError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from None
<<<<<<< HEAD
=======
        except google_routes.GoogleRoutesError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from None
>>>>>>> e4f8f508c694af05d434edec0af347309ba5d666
        except (JunctionsDataNotFoundError, toll_rates.TollRatesError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from None
        except OsrmError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

    async def _calculate(self, req):
        started = time.perf_counter()
        stages = {}
<<<<<<< HEAD
=======
        google_calls = 0
>>>>>>> e4f8f508c694af05d434edec0af347309ba5d666
        if req.origin_lat is not None and req.origin_lng is not None:
            origin = (req.origin_lat, req.origin_lng)
        else:
            geo = await geocoding.geocode(req.origin)
            origin = geo.coordinates
<<<<<<< HEAD
        if req.destination_lat is not None and req.destination_lng is not None:
            destination = (req.destination_lat, req.destination_lng)
        else:
            geo = await geocoding.geocode(req.destination)
            destination = geo.coordinates
        stages["geocoding_abr_s"] = round(time.perf_counter() - started, 3)
        reference_started = time.perf_counter()
        fastest = await reference_routes.get_reference_route(origin, destination)
        stages["reference_osrm_s"] = round(time.perf_counter() - reference_started, 3)
        extraction_started = time.perf_counter()
        raw = await extract_interchanges_along_route(fastest["geometry"])
        try:
            corridor = Corridor(fastest["geometry"], settings.osrm_corridor_radius_m)
        except (ValueError, IndexError, TypeError):
            raise OsrmError("参考経路の形状を読み込めません。", reason="reference_geometry") from None
=======
            google_calls += geo.source == "google"
        geo = await geocoding.geocode(req.destination)
        destination = geo.coordinates
        google_calls += geo.source == "google"
        # Keep the original Google corridor / baseline, but never use its fare.
        fastest = await google_routes.get_fastest_route(origin, destination)
        google_calls += 1
        stages["geocoding_google_s"] = round(time.perf_counter() - started, 3)
        extraction_started = time.perf_counter()
        raw = await extract_interchanges_along_route(fastest["encoded_polyline"])
        try:
            corridor = Corridor(decode_polyline(fastest["encoded_polyline"]), settings.osrm_corridor_radius_m)
        except (ValueError, IndexError, TypeError):
            raise OsrmError("Google候補経路の形状を読み込めません。", reason="reference_geometry") from None
>>>>>>> e4f8f508c694af05d434edec0af347309ba5d666

        stages["ic_extraction_s"] = round(time.perf_counter() - extraction_started, 3)
        access_started = time.perf_counter()
        path = Path(settings.osrm_access_points_path)
        try:
            stat = path.stat()
            catalog_version = f"{path.name}:{stat.st_size}:{stat.st_mtime_ns}"
        except OSError:
            catalog_version = str(path)
        endpoints = []
        missing = []
        ic_rows = [ic for ic in raw if ic["type"] == "IC"]
        for index, ic in enumerate(ic_rows):
            # Tariff boundaries (JCT) are not surface-road entrances/exits.
            if ic["type"] != "IC":
                continue
            if "anchor_lat" in ic and "anchor_lng" in ic:
                points = for_interchange(ic["name"], anchor=(ic["anchor_lat"], ic["anchor_lng"]))
            else:
                points = for_interchange(ic["name"])
            anchor = ((ic["anchor_lat"], ic["anchor_lng"])
                      if "anchor_lat" in ic and "anchor_lng" in ic else None)
            required_roles = (["entrances"] if index < len(ic_rows) - 1 else []) + (
                ["exits"] if index > 0 else [])
            for role in required_roles:
                reason = None
                if not points[role]:
                    source = absent_role_source(ic["name"], anchor, role)
                    if source:
                        record_access(ic["name"], anchor, role, "verified_absent_role",
                                      catalog_version, status="not_applicable",
                                      note="公式出入口案内で確認済み (2026-10-22): " + source)
                        continue
                    _, lookup_reason = resolve_interchange(ic["name"], anchor=anchor)
                    reason = lookup_reason or f"missing_{role}"
                record_access(ic["name"], anchor, role, reason, catalog_version)
            if not points["entrances"] and not points["exits"]:
                missing.append(ic["name"])
                continue
            endpoints.append((ic, points))
        if missing:
            logger.warning("OSRM access points missing: %s", ", ".join(missing))
        if not endpoints and any(ic["type"] == "IC" for ic in raw):
            raise OsrmError("候補ICの方向別OSRM接続点が未登録です。接続点データを追加してください。",
                            reason="access_points_missing", status_code=503)
        stages["access_resolution_s"] = round(time.perf_counter() - access_started, 3)
        interchanges = [ic for ic, _ in endpoints]
        pairs = [(i, j) for i, j in combinations(range(len(endpoints)), 2)
                 if endpoints[i][1]["entrances"] and endpoints[j][1]["exits"]]
        pricing_started = time.perf_counter()
        quotes = await highway_pricing.get_quotes(
            interchanges, pairs, route_names=[ic["name"] for ic in raw])
        stages["tariff_db_s"] = round(time.perf_counter() - pricing_started, 3)
        routing_started = time.perf_counter()
        detail_checks = Counter()
        skipped = Counter()
        patterns = []
        cache = {}
        async with OsrmClient() as client:
            eligible = []
            for i, j in pairs:
                quote_result = quotes.get((endpoints[i][0]["name"], endpoints[j][0]["name"]))
                if (quote_result and quote_result.quote and quote_result.quote.toll_yen is not None
                        and len(endpoints[i][1]["entrances"]) * len(endpoints[j][1]["exits"])
                        <= settings.osrm_max_endpoint_combinations):
                    eligible.append((i, j))
            matrix = {}
            if settings.osrm_table_enabled and eligible:
                sources = list(dict.fromkeys(p for i, _ in eligible for p in endpoints[i][1]["entrances"]))
                destinations = list(dict.fromkeys(p for _, j in eligible for p in endpoints[j][1]["exits"]))
                matrix = await client.durations(sources, destinations)
            async def surface(point, entrance):
                key = (entrance, point)
                if key not in cache:
                    if entrance:
                        cache[key] = await client.route(
                            "surface", origin, point.coordinates,
                            radiuses=(settings.osrm_station_radius_m, settings.osrm_endpoint_radius_m),
                            bearings=(None, point.surface_bearing))
                    else:
                        cache[key] = await client.route(
                            "surface", point.coordinates, destination,
                            radiuses=(settings.osrm_endpoint_radius_m, settings.osrm_station_radius_m),
                            bearings=(point.surface_bearing, None))
                return cache[key]

            for i, j in pairs:
                entry, entry_points = endpoints[i]
                exit_, exit_points = endpoints[j]
                result = quotes.get((entry["name"], exit_["name"]))
                quote = result.quote if result else None
                if quote is None or quote.toll_yen is None:
                    skipped["料金DB欠損"] += 1
                    continue
                size = len(entry_points["entrances"]) * len(exit_points["exits"])
                if size > settings.osrm_max_endpoint_combinations:
                    skipped["接続点組合せ上限"] += 1
                    logger.warning("Endpoint combination limit entry=%s exit=%s combinations=%d",
                                   entry["name"], exit_["name"], size)
                    continue
                best = None
                choices = []
                for ep in entry_points["entrances"]:
                    approach = await surface(ep, True)
                    if approach is None:
                        continue
                    for xp in exit_points["exits"]:
                        departure = await surface(xp, False)
                        if departure is None:
                            continue
                        if (ep, xp) in matrix and matrix[ep, xp] is None:
                            detail_checks["table_unreachable"] += 1
                            continue
                        estimate = matrix.get((ep, xp))
                        total = (approach.duration_s + departure.duration_s + estimate
                                 if estimate is not None else float("inf"))
                        choices.append((total, ep, xp, approach, departure, estimate))
                # The matrix uses identical bearing/radius constraints. Validate
                # fastest combinations first; unknown batches remain exhaustive.
                choices.sort(key=lambda choice: choice[0])
                consistent = True
                deferred = []
                for total, ep, xp, approach, departure, estimate in choices:
                    if (best is not None and consistent and estimate is not None
                            and total >= best[0] + 1.0):
                        detail_checks["details_avoided"] += 1
                        deferred.append((total, ep, xp, approach, departure, estimate))
                        continue
                    highway = await client.route("highway", ep.coordinates, xp.coordinates,
                        bearings=(ep.highway_bearing, xp.highway_bearing))
                    if highway is None:
                        continue
                    if estimate is not None and abs(highway.duration_s - estimate) > 0.5:
                        consistent = False
                        choices.extend(deferred)
                        deferred.clear()
                        detail_checks["table_route_mismatch"] += 1
                    if (gap_m(approach.snapped[1], highway.snapped[0]) > settings.osrm_connection_gap_m
                            or gap_m(highway.snapped[1], departure.snapped[0]) > settings.osrm_connection_gap_m):
                        continue
                    check_started = time.perf_counter()
                    accepted = corridor.accepts(highway)
                    detail_checks["corridor_s"] += time.perf_counter() - check_started
                    if not accepted:
                        continue
                    seconds = approach.duration_s + highway.duration_s + departure.duration_s
                    if best is None or seconds < best[0]:
                        best = (seconds, ep, xp, approach, highway, departure)
                if best is None:
                    skipped["経路・接続・候補経路との離隔"] += 1
                    continue
                seconds, ep, xp, approach, highway, departure = best
                note = highway_pricing.pricing_note(quote)
                if any(r.has_uturn for r in (approach, highway, departure)):
                    note += "経路にUターン案内があります。接続点と通行可否を確認してください。"
                patterns.append(CoursePattern(
                    entry=entry["name"], exit=exit_["name"],
                    entry_lat=ep.lat, entry_lng=ep.lng, exit_lat=xp.lat, exit_lng=xp.lng,
                    entry_access_id=ep.id, exit_access_id=xp.id,
                    approach=SegmentResult(**approach.segment()),
                    highway=SegmentResult(**highway.segment(quote.toll_yen)),
                    departure=SegmentResult(**departure.segment()),
                    total_distance_km=round((approach.distance_m+highway.distance_m+departure.distance_m)/1000, 2),
                    total_duration_min=round(seconds/60, 1), total_toll_yen=quote.toll_yen,
                    pricing_note=note))
            stages["routing_s"] = round(time.perf_counter() - routing_started, 3)
            stages["total_s"] = round(time.perf_counter() - started, 3)
            logger.info("OSRM performance: stages=%s http_counts=%s http_seconds=%s checks=%s",
                        stages, dict(client.metrics),
                        {k: round(v, 3) for k, v in client.timings.items()}, dict(detail_checks))
<<<<<<< HEAD
            logger.info("Routing calls: OSRM=%d (reference=1); candidates=%d patterns=%d skipped=%s",
                        client.calls + 1, len(pairs), len(patterns), dict(skipped))

        notices = ["候補区間の距離・時間は自前OSRMの推定値（渋滞反映なし）、料金はDBです。",
                   "参考経路は一般道・高速を含む自前OSRMです（渋滞反映なし）。参考経路全体の料金は未算定です。"]
=======
            logger.info("Routing calls: Google=%d OSRM=%d HERE=0; candidates=%d patterns=%d skipped=%s",
                        google_calls, client.calls, len(pairs), len(patterns), dict(skipped))

        notices = ["候補区間の距離・時間は自前OSRMの推定値（渋滞反映なし）、料金はDBです。",
                   "最速参考経路はGoogleです。参考経路全体の料金は未算定です。"]
>>>>>>> e4f8f508c694af05d434edec0af347309ba5d666
        if missing:
            notices.append("方向別接続点が未登録のため除外したIC: " + "、".join(missing))
        if skipped:
            notices.append("除外した候補: " + "、".join(f"{key}={count}件" for key, count in skipped.items()))
        display = []
        for ic, points in endpoints:
            a = points["entrances"][0] if points["entrances"] else points["exits"][0]
            b = points["exits"][0] if points["exits"] else points["entrances"][0]
            display.append(Interchange(
                name=ic["name"], entrance_lat=a.lat, entrance_lng=a.lng,
<<<<<<< HEAD
                exit_lat=b.lat, exit_lng=b.lng, type=ic["type"], order=ic["order"]))
=======
                exit_lat=b.lat, exit_lng=b.lng, type=ic["type"], order=ic["order"],
                here_matched=False))
>>>>>>> e4f8f508c694af05d434edec0af347309ba5d666
        return RouteResponse(
            origin=LatLng(lat=origin[0], lng=origin[1]),
            destination=LatLng(lat=destination[0], lng=destination[1]),
            fastest_route_distance_km=fastest["distance_km"],
            fastest_route_duration_min=fastest["duration_min"],
            fastest_route_toll_yen=None, toll_estimation_note="".join(notices),
            interchanges=display, patterns=sorted(patterns, key=lambda p: (p.total_toll_yen, p.total_duration_min)))
