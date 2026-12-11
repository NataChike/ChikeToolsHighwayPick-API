"""OSRM reference corridor + local OSRM segments + read-only database fares."""
import asyncio
import logging
import time
from pathlib import Path
from collections import Counter
from itertools import combinations

from fastapi import HTTPException

from app.config import settings
from app.models.course_pattern import CoursePattern
from app.models.reference_data import ReferenceData
from app.models.inter_change import Interchange
from app.models.lat_lng import LatLng
from app.models.reference_route import ReferenceRoute
from app.models.name_stats import NameStats
from app.models.pricing_candidates import PricingCandidates
from app.models.route_ic_jct import RouteIcJct
from app.models.route_response import RouteResponse
from app.models.segment_result import SegmentResult
from app.services.api_quota_manager import can_call_api
from app.services.search_scope import LEVEL_LABELS, select_endpoint_indices, directional_pair_count
from app.services import geocoding_service, google_routes, reference_route_provider, highway_pricing, toll_rates
from app.services.osm_junctions import JunctionsDataNotFoundError, extract_ic_jct_list_along_route
from app.services.osrm_access import for_interchange, resolve_interchange
from app.services.osrm_runtime import record_access
from app.services.osrm_verified_roles import absent_role_source
from app.services.osrm_corridor import Corridor
from app.services.osrm_routes import OsrmClient, OsrmError, gap_m

logger = logging.getLogger("highway_route")
# One active route calculation per process protects the Pi from quadratic fan-out.
# Deploy with one worker; more workers multiply these limits.
_active = asyncio.Semaphore(settings.osrm_max_active_requests)
_pending = asyncio.Semaphore(
    max(settings.osrm_max_active_requests, settings.osrm_max_pending_requests)
)


async def bounded_calculation(callback):
    # 受付可能か
    acquired_pending = False
    # 実行可能か
    acquired_active = False
    try:
        try:
            # 時間内に受付枠を取得できた場合acquired_pendingをTrue
            await asyncio.wait_for(_pending.acquire(), settings.osrm_queue_timeout_seconds)
            acquired_pending = True

            # 時間内に実行枠を取得できた場合acquired_activeをTrue
            await asyncio.wait_for(_active.acquire(), settings.osrm_queue_timeout_seconds)
            acquired_active = True
        # 受付枠、実行枠のどちらかを時間内に取得できなかった場合のエラー処理
        except asyncio.TimeoutError:
            raise HTTPException(status_code=503, detail="経路計算中です。少し待って再試行してください。") from None

        try:
            # 経路計算
            return await asyncio.wait_for(callback(), settings.osrm_calculation_timeout_seconds)

        # 時間内に経路計算が終わらなかった場合のエラー処理
        except asyncio.TimeoutError:
            raise HTTPException(status_code=504, detail="経路計算の制限時間を超えました。") from None

    finally:
        # 計算終了後に実行枠と受付枠を解放
        if acquired_active:
            _active.release()
        if acquired_pending:
            _pending.release()



class RouteService:
    """参考経路を基準にICペアを抽出し、料金・経路を計算するサービス。"""

    async def compute_route_patterns(self, req):
        return await bounded_calculation(lambda: self._compute(req))

    async def _compute(self, req):
        try:
            return await self._calculate(req)
        except geocoding_service.GeocodingError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail=str(exc),
            ) from None
        except (JunctionsDataNotFoundError, toll_rates.TollRatesError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from None
        except OsrmError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail=str(exc),
            ) from None

    # =========================================================
    # 全体の処理
    # =========================================================

    async def _calculate(self, req):
        started = time.perf_counter()
        stages = {}

        # 出発地・目的地の座標を取得
        origin, destination = await self._resolve_coordinates(req)
        stages["geocoding_s"] = round(time.perf_counter() - started, 3)

        # 参考経路とIC/JCT一覧を取得
        reference_data: ReferenceData = await self._get_reference_data(
            origin, destination, stages
        )

        # 料金DBとの照合と料金候補地点の選別
        pricing_candidates: PricingCandidates = await self._prepare_pricing_candidates(
            reference_data.raw, stages
        )

        # ICのOSRM接続点を取得
        all_endpoints, missing, ic_rows = self._resolve_access_endpoints(
            pricing_candidates.pricing_raw, stages
        )

        # 検索レベルに応じてICと候補ペアを選択
        endpoints, interchanges, pairs, search_summary = (
            self._select_candidates(
                all_endpoints,
                req.search_level,
                len(ic_rows),
            )
        )

        logger.info(
            "Search scope: level=%s summary=%s",
            req.search_level,
            search_summary,
        )

        # ICペアの料金を取得
        quotes = await self._get_quotes(
            interchanges, pairs, pricing_candidates.pricing_raw, stages
        )

        # OSRMによる経路計算
        patterns, skipped, detail_checks = await self._calculate_patterns(
            origin,
            destination,
            endpoints,
            pairs,
            quotes,
            reference_data.corridor,
            stages,
            started,
            len(pairs),
        )

        # APIレスポンスを作成
        return self._build_response(
            req=req,
            origin=origin,
            destination=destination,
            all_endpoints=all_endpoints,
            patterns=patterns,
            search_summary=search_summary,
            excluded_names=pricing_candidates.excluded_names,
            missing=missing,
            skipped=skipped,
        )

    # =========================================================
    # 出発地・目的地の座標取得
    # =========================================================

    async def _resolve_location(self, lat, lng, address):
        """座標が指定されていれば使用し、なければ住所をジオコーディングする。"""
        if lat is not None and lng is not None:
            return lat, lng

        geocoding_results: list[geocoding_service.GeocodingResult]  = await geocoding_service.geocode(address)
        return geocoding_results.coordinates

    async def _resolve_coordinates(self, req):
        origin = await self._resolve_location(
            req.origin_lat,
            req.origin_lng,
            req.origin,
        )

        destination = await self._resolve_location(
            req.destination_lat,
            req.destination_lng,
            req.destination,
        )

        return origin, destination

    # =========================================================
    # 参考経路・IC/JCT一覧の取得
    # =========================================================

    async def _get_reference_data(self, origin, destination, stages) -> ReferenceData:
        reference_started = time.perf_counter()

        # 出発地から目的地までの最速経路取得
        # GoogleAPIが既定の数値呼び出されたらOSRMに切り替え。
        if not can_call_api():
            reference_route: ReferenceRoute = await reference_route_provider.get_reference_route(
                origin, destination
            )
        else:
            reference_route: ReferenceRoute = await google_routes.get_reference_route(
                origin, destination
            )

        stages["reference_osrm_s"] = round(
            time.perf_counter() - reference_started, 3
        )

        extraction_started = time.perf_counter()

        # 最速経路上のIC/JCTを抽出
        raw: list[RouteIcJct] = await extract_ic_jct_list_along_route(
            reference_route.geometry
        )

        # 最速経路から許容範囲を判定するためのCorridorを作成
        try:
            corridor = Corridor(
                reference_route.geometry,
                settings.osrm_corridor_radius_m,
            )
        except (ValueError, IndexError, TypeError):
            raise OsrmError(
                "参考経路の形状を読み込めません。",
                reason="reference_geometry",
            ) from None

        stages["ic_extraction_s"] = round(
            time.perf_counter() - extraction_started, 3
        )

        return ReferenceData(
            reference_route,
            raw,
            corridor
        )

    # =========================================================
    # 料金DBとの照合
    # =========================================================

    async def _prepare_pricing_candidates(self, raw, stages) -> PricingCandidates:
        name_started = time.perf_counter()

        # 参考経路から抽出したIC/JCT名を料金DB側の名前情報と照合
        name_stats: NameStats = await highway_pricing.record_route_names(raw)

        stages["name_master_s"] = round(
            time.perf_counter() - name_started, 3
        )

        logger.info("IC/JCT name master: %s", name_stats)

        excluded_names = set(name_stats.excluded_names)

        # 料金候補から除外された名前を取り除く
        pricing_raw = [
            ic for ic in raw
            if ic.name not in excluded_names
        ]

        if excluded_names:
            logger.info(
                "料金表に存在しないため料金候補から除外: %s",
                ", ".join(sorted(excluded_names)),
            )

        return PricingCandidates(
            pricing_raw,
            excluded_names
        )

    # =========================================================
    # ICのOSRM接続点取得
    # =========================================================

    def _resolve_access_endpoints(self, pricing_raw, stages):
        access_started = time.perf_counter()

        # 接続点カタログのバージョン情報
        path = Path(settings.osrm_access_points_path)

        try:
            stat = path.stat()
            catalog_version = (
                f"{path.name}:{stat.st_size}:{stat.st_mtime_ns}"
            )
        except OSError:
            catalog_version = str(path)

        endpoints = []
        missing = []

        # 接続点を検索する対象はICのみ
        ic_rows = [
            ic for ic in pricing_raw
            if ic.type == "IC"
        ]

        for index, ic in enumerate(ic_rows):
            has_anchor = (
                ic.anchor_lat is not None
                and ic.anchor_lng is not None
            )

            anchor = (
                (ic.anchor_lat, ic.anchor_lng)
                if has_anchor
                else None
            )

            # IC名とanchorを使って入口・出口の接続点を取得
            if anchor is not None:
                points = for_interchange(
                    ic.name,
                    anchor=anchor,
                )
            else:
                points = for_interchange(ic.name)

            # ICの順序に応じて確認・記録が必要な役割を決定
            # 最初のIC：入口
            # 最後のIC：出口
            # 途中のIC：入口と出口
            required_roles = (
                ["entrances"] if index < len(ic_rows) - 1 else []
            ) + (
                ["exits"] if index > 0 else []
            )

            for role in required_roles:
                reason = None

                # 接続点がない場合、その理由を記録
                if not points[role]:
                    _, lookup_reason = resolve_interchange(
                        ic.name,
                        anchor=anchor,
                    )
                    reason = lookup_reason or f"missing_{role}"

                # 接続点が存在する場合は、既存の問題をresolvedにする
                record_access(
                    ic.name,
                    anchor,
                    role,
                    reason,
                    catalog_version,
                )

            # 入口・出口の両方がないICは除外
            if not points["entrances"] and not points["exits"]:
                missing.append(ic.name)
                continue

            endpoints.append((ic, points))

        if missing:
            logger.warning(
                "OSRM access points missing: %s",
                ", ".join(missing),
            )

        # ICが存在するのに、利用可能な接続点が一つもない場合
        if not endpoints and ic_rows:
            raise OsrmError(
                "候補ICの方向別OSRM接続点が未登録です。"
                "接続点データを追加してください。",
                reason="access_points_missing",
                status_code=503,
            )

        stages["access_resolution_s"] = round(
            time.perf_counter() - access_started, 3
        )

        return endpoints, missing, ic_rows

    # =========================================================
    # 検索対象IC・候補ペアの選択
    # =========================================================

    def _select_candidates(
        self,
        all_endpoints,
        search_level,
        detected_ic_count,
    ):
        # 入口接続点が存在するICのインデックス
        entrance_indices = [
            i
            for i, (_, points) in enumerate(all_endpoints)
            if points["entrances"]
        ]

        # 出口接続点が存在するICのインデックス
        exit_indices = [
            i
            for i, (_, points) in enumerate(all_endpoints)
            if points["exits"]
        ]

        # 検索レベルに応じてICを選択
        selected_indices = select_endpoint_indices(
            len(all_endpoints),
            search_level,
            entrance_indices,
            exit_indices,
        )

        endpoints = [
            all_endpoints[i]
            for i in selected_indices
        ]

        # 料金取得用のIC一覧
        interchanges = [
            ic for ic, _ in endpoints
        ]

        # 入口ICより後方にある出口ICとの組み合わせを作成
        pairs = [
            (i, j)
            for i, j in combinations(range(len(endpoints)), 2)
            if endpoints[i][1]["entrances"]
            and endpoints[j][1]["exits"]
        ]

        # 検索範囲の集計
        search_summary = {
            "detected_ic_count": detected_ic_count,
            "available_ic_count": len(all_endpoints),
            "selected_ic_count": len(endpoints),
            "candidate_pairs": len(pairs),
            "all_candidate_pairs": directional_pair_count(
                all_endpoints
            ),
        }

        return endpoints, interchanges, pairs, search_summary

    # =========================================================
    # ICペアの料金取得
    # =========================================================

    async def _get_quotes(
        self,
        interchanges,
        pairs,
        pricing_raw,
        stages,
    ):
        pricing_started = time.perf_counter()

        quotes = await highway_pricing.get_quotes(
            interchanges,
            pairs,
            route_names=[
                ic.name for ic in pricing_raw
            ],
        )

        stages["tariff_db_s"] = round(
            time.perf_counter() - pricing_started, 3
        )

        return quotes

    # =========================================================
    # 一般道経路の取得とキャッシュ
    # =========================================================

    async def _get_surface_route(
        self,
        client,
        point,
        entrance,
        origin,
        destination,
        cache,
    ):
        key = (entrance, point)

        if key not in cache:
            if entrance:
                # 出発地から高速入口までの一般道経路
                cache[key] = await client.route(
                    "surface",
                    origin,
                    point.coordinates,
                    radiuses=(
                        settings.osrm_station_radius_m,
                        settings.osrm_endpoint_radius_m,
                    ),
                    bearings=(
                        None,
                        point.surface_bearing,
                    ),
                )
            else:
                # 高速出口から目的地までの一般道経路
                cache[key] = await client.route(
                    "surface",
                    point.coordinates,
                    destination,
                    radiuses=(
                        settings.osrm_endpoint_radius_m,
                        settings.osrm_station_radius_m,
                    ),
                    bearings=(
                        point.surface_bearing,
                        None,
                    ),
                )

        return cache[key]

    # =========================================================
    # 入口・出口の組み合わせから最良経路を選択
    # =========================================================

    async def _find_best_connection(
        self,
        client,
        entry_points,
        exit_points,
        origin,
        destination,
        corridor,
        matrix,
        cache,
        detail_checks,
    ):
        choices = []

        # 入口・出口の各接続点の組み合わせを作成
        for ep in entry_points["entrances"]:
            approach = await self._get_surface_route(
                client,
                ep,
                True,
                origin,
                destination,
                cache,
            )

            if approach is None:
                continue

            for xp in exit_points["exits"]:
                departure = await self._get_surface_route(
                    client,
                    xp,
                    False,
                    origin,
                    destination,
                    cache,
                )

                if departure is None:
                    continue

                # Tableで到達不能と判定された組み合わせは除外
                if (ep, xp) in matrix and matrix[ep, xp] is None:
                    detail_checks["table_unreachable"] += 1
                    continue

                estimate = matrix.get((ep, xp))

                # Tableの推定値を使い、詳細計算の優先順位を決める
                total = (
                    approach.duration_s
                    + departure.duration_s
                    + estimate
                    if estimate is not None
                    else float("inf")
                )

                choices.append(
                    (total, ep, xp, approach, departure, estimate)
                )

        # Tableの推定所要時間が短い組み合わせから検証
        choices.sort(key=lambda choice: choice[0])

        best = None
        consistent = True
        deferred = []

        for total, ep, xp, approach, departure, estimate in choices:

            # 最良候補より明らかに遅い候補は、いったん詳細計算を省略
            if (
                best is not None
                and consistent
                and estimate is not None
                and total >= best[0] + 1.0
            ):
                detail_checks["details_avoided"] += 1
                deferred.append(
                    (total, ep, xp, approach, departure, estimate)
                )
                continue

            # 高速道路区間の詳細経路を計算
            highway = await client.route(
                "highway",
                ep.coordinates,
                xp.coordinates,
                bearings=(
                    ep.highway_bearing,
                    xp.highway_bearing,
                ),
            )

            if highway is None:
                continue

            # Tableの推定値と詳細計算の結果が異なる場合
            if (
                estimate is not None
                and abs(highway.duration_s - estimate) > 0.5
            ):
                consistent = False

                # 省略していた候補を再検証対象に戻す
                choices.extend(deferred)
                deferred.clear()

                detail_checks["table_route_mismatch"] += 1

            # 一般道と高速道路の接続位置が離れすぎている場合は除外
            if (
                gap_m(
                    approach.snapped[1],
                    highway.snapped[0],
                ) > settings.osrm_connection_gap_m
                or gap_m(
                    highway.snapped[1],
                    departure.snapped[0],
                ) > settings.osrm_connection_gap_m
            ):
                continue

            # 高速道路区間が参考経路の許容範囲内か確認
            check_started = time.perf_counter()
            accepted = corridor.accepts(highway)
            detail_checks["corridor_s"] += (
                time.perf_counter() - check_started
            )

            if not accepted:
                continue

            # 3区間の合計所要時間
            seconds = (
                approach.duration_s
                + highway.duration_s
                + departure.duration_s
            )

            # 最も所要時間の短い組み合わせを保存
            if best is None or seconds < best[0]:
                best = (
                    seconds,
                    ep,
                    xp,
                    approach,
                    highway,
                    departure,
                )

        return best

    # =========================================================
    # CoursePatternの作成
    # =========================================================

    def _create_course_pattern(
        self,
        entry,
        exit_,
        quote,
        best,
    ):
        seconds, ep, xp, approach, highway, departure = best

        note = highway_pricing.pricing_note(quote)

        if any(
            route.has_uturn
            for route in (approach, highway, departure)
        ):
            note += (
                "経路にUターン案内があります。"
                "接続点と通行可否を確認してください。"
            )

        return CoursePattern(
            entry=entry.name,
            exit=exit_.name,
            entry_lat=ep.lat,
            entry_lng=ep.lng,
            exit_lat=xp.lat,
            exit_lng=xp.lng,
            entry_access_id=ep.id,
            exit_access_id=xp.id,
            approach=SegmentResult(**approach.segment()),
            highway=SegmentResult(
                **highway.segment(quote.toll_yen)
            ),
            departure=SegmentResult(**departure.segment()),
            total_distance_km=round(
                (
                    approach.distance_m
                    + highway.distance_m
                    + departure.distance_m
                ) / 1000,
                2,
            ),
            total_duration_min=round(seconds / 60, 1),
            total_toll_yen=quote.toll_yen,
            pricing_note=note,
        )

    # =========================================================
    # ICペアごとの経路計算
    # =========================================================

    async def _calculate_pair(
        self,
        client,
        entry,
        entry_points,
        exit_,
        exit_points,
        quote,
        origin,
        destination,
        corridor,
        matrix,
        cache,
        detail_checks,
    ):
        # 料金が取得できない候補は除外
        if quote is None or quote.toll_yen is None:
            return None, "料金DB欠損"

        # 接続点の組み合わせ数が上限を超える場合は除外
        size = (
            len(entry_points["entrances"])
            * len(exit_points["exits"])
        )

        if size > settings.osrm_max_endpoint_combinations:
            logger.warning(
                "Endpoint combination limit entry=%s exit=%s combinations=%d",
                entry.name,
                exit_.name,
                size,
            )
            return None, "接続点組合せ上限"

        # 入口・出口の接続点から最良経路を選択
        best = await self._find_best_connection(
            client,
            entry_points,
            exit_points,
            origin,
            destination,
            corridor,
            matrix,
            cache,
            detail_checks,
        )

        if best is None:
            return None, "経路・接続・候補経路との離隔"

        pattern = self._create_course_pattern(
            entry,
            exit_,
            quote,
            best,
        )

        return pattern, None

    # =========================================================
    # 全ICペアの経路計算
    # =========================================================

    async def _calculate_patterns(
        self,
        origin,
        destination,
        endpoints,
        pairs,
        quotes,
        corridor,
        stages,
        started,
        candidate_count,
    ):
        routing_started = time.perf_counter()

        detail_checks = Counter()
        skipped = Counter()
        patterns = []
        cache = {}

        async with OsrmClient() as client:

            # 料金が存在し、接続点組み合わせ数が上限以内のペアを抽出
            eligible = []

            for i, j in pairs:
                quote_result = quotes.get(
                    (
                        endpoints[i][0].name,
                        endpoints[j][0].name,
                    )
                )

                if (
                    quote_result
                    and quote_result.quote
                    and quote_result.quote.toll_yen is not None
                    and (
                        len(endpoints[i][1]["entrances"])
                        * len(endpoints[j][1]["exits"])
                    ) <= settings.osrm_max_endpoint_combinations
                ):
                    eligible.append((i, j))

            # 入口・出口間の所要時間マトリクス
            matrix = {}

            if settings.osrm_table_enabled and eligible:
                sources = list(dict.fromkeys(
                    point
                    for i, _ in eligible
                    for point in endpoints[i][1]["entrances"]
                ))

                destinations = list(dict.fromkeys(
                    point
                    for _, j in eligible
                    for point in endpoints[j][1]["exits"]
                ))

                matrix = await client.durations(
                    sources,
                    destinations,
                )

            # ICペアごとに経路を計算
            for i, j in pairs:
                entry, entry_points = endpoints[i]
                exit_, exit_points = endpoints[j]

                result = quotes.get(
                    (entry.name, exit_.name)
                )
                quote = result.quote if result else None

                pattern, reason = await self._calculate_pair(
                    client,
                    entry,
                    entry_points,
                    exit_,
                    exit_points,
                    quote,
                    origin,
                    destination,
                    corridor,
                    matrix,
                    cache,
                    detail_checks,
                )

                if pattern is None:
                    skipped[reason] += 1
                    continue

                patterns.append(pattern)

            stages["routing_s"] = round(
                time.perf_counter() - routing_started, 3
            )

            stages["total_s"] = round(
                time.perf_counter() - started, 3
            )

            logger.info(
                "OSRM performance: stages=%s http_counts=%s http_seconds=%s checks=%s",
                stages,
                dict(client.metrics),
                {
                    k: round(v, 3)
                    for k, v in client.timings.items()
                },
                dict(detail_checks),
            )

            logger.info(
                "Routing calls: OSRM=%d (reference=1); candidates=%d patterns=%d skipped=%s",
                client.calls + 1,
                candidate_count,
                len(patterns),
                dict(skipped),
            )

        return patterns, skipped, detail_checks

    # =========================================================
    # APIレスポンスの作成
    # =========================================================

    def _build_response(
        self,
        req,
        origin,
        destination,
        all_endpoints,
        patterns,
        search_summary,
        excluded_names,
        missing,
        skipped,
    ):
        notices = [
            "候補区間の距離・時間は自前OSRMの推定値（渋滞反映なし）、料金はDBです。",
            "参考経路は一般道・高速を含む自前OSRMです（渋滞反映なし）。参考経路全体の料金は未算定です。",
        ]

        notices.append(
            "検索の詳しさ: "
            + LEVEL_LABELS[req.search_level]
            + "。"
        )

        if req.search_level != "all":
            notices.append(
                "入口・出口候補を絞って比較しています。"
                "詳しく検索すると候補が増える場合があります。"
            )

        if excluded_names:
            notices.append(
                "料金表に存在しないため料金計算から除外した地点: "
                + "、".join(sorted(excluded_names))
            )

        if missing:
            notices.append(
                "方向別接続点が未登録のため除外したIC: "
                + "、".join(missing)
            )

        if skipped:
            notices.append(
                "除外した候補: "
                + "、".join(
                    f"{key}={count}件"
                    for key, count in skipped.items()
                )
            )

        # 画面表示用のIC一覧
        display = []

        for ic, points in all_endpoints:
            entrance_point = (
                points["entrances"][0]
                if points["entrances"]
                else points["exits"][0]
            )

            exit_point = (
                points["exits"][0]
                if points["exits"]
                else points["entrances"][0]
            )

            display.append(
                Interchange(
                    name=ic.name,
                    entrance_lat=entrance_point.lat,
                    entrance_lng=entrance_point.lng,
                    exit_lat=exit_point.lat,
                    exit_lng=exit_point.lng,
                    type=ic.type,
                    order=ic.order,
                )
            )
        if patterns:
            fastest_pattern = min(patterns, key=lambda p: p.total_duration_min)
            fastest_route_distance_km = fastest_pattern.total_distance_km
            fastest_route_duration_min = fastest_pattern.total_duration_min
            fastest_route_toll_yen = fastest_pattern.total_toll_yen
        else:
            fastest_route_distance_km = None
            fastest_route_duration_min = None
            fastest_route_toll_yen = None

            notices.append(
                "条件に合う経路候補が見つかりませんでした。"
            )
        return RouteResponse(
            origin=LatLng(
                lat=origin[0],
                lng=origin[1],
            ),
            destination=LatLng(
                lat=destination[0],
                lng=destination[1],
            ),
            fastest_route_distance_km=fastest_route_distance_km,
            fastest_route_duration_min=fastest_route_duration_min,
            fastest_route_toll_yen=fastest_route_toll_yen,
            toll_estimation_note="".join(notices),
            search_level=req.search_level,
            search_summary=search_summary,
            interchanges=display,
            patterns=sorted(
                patterns,
                key=lambda p: (
                    p.total_toll_yen,
                    p.total_duration_min,
                ),
            ),
        )

