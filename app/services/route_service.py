import asyncio
import logging
from itertools import combinations

from fastapi import HTTPException

from app.config import settings

from app.models.course_pattern import CoursePattern
from app.models.inter_change import Interchange
from app.models.lat_lng import LatLng
from app.models.route_response import RouteResponse
from app.models.segment_result import SegmentResult
from app.services import geocoding, google_routes, here_routes, highway_pricing, toll_rates
from app.services.highway_pricing import BACKEND_ROOT
from app.services.osm_junctions import JunctionsDataNotFoundError, extract_interchanges_along_route

logger = logging.getLogger("highway_route")

class RouteService:

    async def compute_route_patterns(self, req):
        try:
            google_call_count = 0

            # 1. 現在地・目的地を座標化
            #    origin_lat/origin_lngが指定されている場合(「現在地」ボタン使用時)は
            #    Geocodingをスキップしてそのまま使う
            logger.info("origin/destinationを座標化中: %s -> %s", req.origin, req.destination)
            if req.origin_lat is not None and req.origin_lng is not None:
                origin_ll = (req.origin_lat, req.origin_lng)
                logger.info("出発地は現在地座標をそのまま使用: %s", origin_ll)
            else:
                origin_result = await geocoding.geocode(req.origin)
                origin_ll = origin_result.coordinates
                google_call_count += int(origin_result.source == "google")
            dest_result = await geocoding.geocode(req.destination)
            dest_ll = dest_result.coordinates
            google_call_count += int(dest_result.source == "google")

            # 2. 高速を含めた最速ルートを取得 (Google, 1件)
            logger.info("最速ルートを取得中…")
            fastest = await google_routes.get_fastest_route(origin_ll, dest_ll)
            google_call_count += 1

            # 3. ルート上のIC/JCTを一覧化(ローカルデータ参照、APIコールなし)
            #    位置判定は本線上の単一座標(motorway_junctions_japan.json)を使い、
            #    entrance/exitは名前でHERE座標(here_ic_coordinates.json)を突き合わせて取得する。
            interchanges_raw = await extract_interchanges_along_route(fastest["encoded_polyline"])
            logger.info("検出したIC/JCT数: %d", len(interchanges_raw))
            logger.info(
                "検出したIC/JCT一覧(ルート通過順、JCTも含む): %s",
                " -> ".join(f'{ic["name"]}({ic["type"]}{"" if ic["here_matched"] else "・HERE座標なし"})' for ic in interchanges_raw)
                or "(なし)",
            )

            # JCT is eligible when the selected vehicle has a DB endpoint record.
            junction_names = [ic["name"] for ic in interchanges_raw if ic["type"] == "JCT"]
            registered_junctions = set()
            if junction_names:
                try:
                    registered_junctions = await asyncio.to_thread(
                        toll_rates.registered_names,
                        BACKEND_ROOT / settings.toll_rates_db_path,
                        junction_names,
                        vehicle_type=settings.toll_rates_vehicle_type,
                    )
                except toll_rates.TollRatesError:
                    logger.warning("Cannot verify JCT names in toll database; keeping IC candidates only")
            usable_interchanges = [
                ic for ic in interchanges_raw
                if ic["type"] == "IC" or ic["name"] in registered_junctions
            ]
            if len(usable_interchanges) < len(interchanges_raw):
                logger.info(
                    "DB未登録のJCTを除外しました: %d件 -> %d件",
                    len(interchanges_raw),
                    len(usable_interchanges),
                )
                logger.info(
                    "入口・出口の候補となるIC/JCT一覧: %s",
                    " -> ".join(ic["name"] for ic in usable_interchanges) or "(なし)",
                )

            if len(usable_interchanges) < 2:
                logger.info("APIリクエスト数: Google 合計 %d件", google_call_count)
                return RouteResponse(
                    origin=LatLng(lat=origin_ll[0], lng=origin_ll[1]),
                    destination=LatLng(lat=dest_ll[0], lng=dest_ll[1]),
                    fastest_route_distance_km=fastest["distance_km"],
                    fastest_route_duration_min=fastest["duration_min"],
                    fastest_route_toll_yen=fastest["toll_yen"],
                    interchanges=[Interchange(**ic) for ic in usable_interchanges],
                    patterns=[],
                )

            interchanges_for_patterns = usable_interchanges
            logger.info("全IC/JCT候補を間引かずに計算します: %d件", len(interchanges_for_patterns))

            n = len(interchanges_for_patterns)
            entrance_coords = [(ic["entrance_lat"], ic["entrance_lng"]) for ic in interchanges_for_patterns]
            exit_coords = [(ic["exit_lat"], ic["exit_lng"]) for ic in interchanges_for_patterns]

            # 4. 一般道区間をRoute Matrixでまとめて取得する。
            #    625候補ずつ分割し、全候補について入口・出口への経路を取得する。
            logger.info("一般道区間(出発地->IC入口, IC出口->目的地)をまとめて取得中…")
            approach_results = []
            departure_results = []
            # Coordinate-only TRAFFIC_AWARE matrices allow at most 625 elements.
            for offset in range(0, n, 625):
                approach_matrix = await google_routes.compute_route_matrix(
                    [origin_ll], entrance_coords[offset:offset + 625], avoid_highways=True
                )
                departure_matrix = await google_routes.compute_route_matrix(
                    exit_coords[offset:offset + 625], [dest_ll], avoid_highways=True
                )
                google_call_count += 2
                approach_results.extend(approach_matrix[0])
                departure_results.extend(row[0] for row in departure_matrix)

            # [DEBUG] 各ICの一般道区間の距離を出力
            for idx, ic in enumerate(interchanges_for_patterns):
                a = approach_results[idx]
                d = departure_results[idx]
                logger.info(
                    "[DEBUG] 一般道区間: 出発地->%s入口 = %s / %s出口->目的地 = %s",
                    ic["name"],
                    f'{a["distance_km"]}km' if a else "経路なし",
                    ic["name"],
                    f'{d["distance_km"]}km' if d else "経路なし",
                )

            # 5. 料金・距離はローカルDB優先、時間はHERE。DB欠損時はHEREへ戻す。
            pairs = list(combinations(range(n), 2))
            logger.info("高速区間の料金・距離・時間を取得中…(%d件)", len(pairs))
            here_stats = {}
            here_results = await highway_pricing.get_highway_infos(
                interchanges_for_patterns, pairs, entrance_coords, exit_coords, stats=here_stats
            )
            here_call_count = here_stats.get("here_calls", sum(info["here_call_count"] if info is not None else 1 for info in here_results))
            skipped_pairs = sum(info is None for info in here_results)
            logger.info("高速区間の取得結果: 成功=%d件、取得不可で除外=%d件", len(pairs) - skipped_pairs, skipped_pairs)
            if pairs and skipped_pairs == len(pairs):
                raise here_routes.HereApiError(
                    "候補区間すべてで必要な料金・距離・所要時間を取得できませんでした。",
                    reason="all_candidates_failed",
                )

            # [DEBUG] 全パターンの結果を出力(件数が多い場合はターミナルが長くなります)
            for (i, j), info in zip(pairs, here_results):
                if info is None:
                    continue
                logger.info(
                    "[DEBUG][HIGHWAY] %s -> %s: %.1fkm / %.1f分 / %d円",
                    interchanges_for_patterns[i]["name"],
                    interchanges_for_patterns[j]["name"],
                    info["distance_km"],
                    info["duration_min"],
                    info["toll_yen"],
                )

            # 6. 入口・出口の全パターンを生成
            info_by_pair = dict(zip(pairs, here_results))
            patterns: list[CoursePattern] = []
            for i, j in pairs:
                entry, exit_ = interchanges_for_patterns[i], interchanges_for_patterns[j]

                approach = approach_results[i]
                departure = departure_results[j]
                if approach is None or departure is None:
                    logger.warning("一般道区間が見つかりませんでした: entry=%s exit=%s (スキップ)", entry["name"], exit_["name"])
                    continue

                highway = info_by_pair[(i, j)]
                if highway is None:
                    continue

                patterns.append(
                    CoursePattern(
                        entry=entry["name"],
                        exit=exit_["name"],
                        entry_lat=entrance_coords[i][0],
                        entry_lng=entrance_coords[i][1],
                        exit_lat=exit_coords[j][0],
                        exit_lng=exit_coords[j][1],
                        approach=SegmentResult(distance_km=approach["distance_km"], duration_min=approach["duration_min"], toll_yen=None),
                        highway=SegmentResult(
                            distance_km=highway["distance_km"], duration_min=highway["duration_min"], toll_yen=highway["toll_yen"]
                        ),
                        departure=SegmentResult(distance_km=departure["distance_km"], duration_min=departure["duration_min"], toll_yen=None),
                        total_distance_km=round(approach["distance_km"] + highway["distance_km"] + departure["distance_km"], 1),
                        total_duration_min=round(approach["duration_min"] + highway["duration_min"] + departure["duration_min"], 1),
                        total_toll_yen=highway["toll_yen"],
                        pricing_note=highway["pricing_note"],
                    )
                )

            logger.info(
                "APIリクエスト数: Google(Geocodingフォールバック + 最速ルート + 一般道Matrix)=%d件"
                " + HERE(高速区間=%d件) = 合計 %d件(生成パターン数=%d、IC数=%d)",
                google_call_count,
                here_call_count,
                google_call_count + here_call_count,
                len(patterns),
                n,
            )

            return RouteResponse(
                origin=LatLng(lat=origin_ll[0], lng=origin_ll[1]),
                destination=LatLng(lat=dest_ll[0], lng=dest_ll[1]),
                fastest_route_distance_km=fastest["distance_km"],
                fastest_route_duration_min=fastest["duration_min"],
                fastest_route_toll_yen=fastest["toll_yen"],
                toll_estimation_note=(
                    f"料金・距離・所要時間を取得できなかった{skipped_pairs}区間の候補を除外しています。"
                    if skipped_pairs else None
                ),
                interchanges=[Interchange(**ic) for ic in usable_interchanges],
                patterns=sorted(patterns, key=lambda p: p.total_toll_yen),
            )
        except geocoding.GeocodingError as e:
            raise HTTPException(status_code=502, detail=str(e)) from None

        except google_routes.GoogleRoutesError as e:
            logger.exception("Google Routes APIエラー")
            raise HTTPException(status_code=502, detail=str(e))

        except here_routes.HereApiError as e:
            logger.exception("HERE Routing APIエラー")
            raise HTTPException(status_code=502, detail=str(e))

        except JunctionsDataNotFoundError as e:
            raise HTTPException(status_code=503, detail=str(e))
