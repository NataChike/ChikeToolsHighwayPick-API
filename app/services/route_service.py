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
from app.services import geocoding, google_routes, here_routes
from app.services.osm_junctions import JunctionsDataNotFoundError, extract_interchanges_along_route

logger = logging.getLogger("highway_route")

class RouteService:
    @staticmethod
    def _enforce_min_spacing(interchanges: list[dict], min_spacing_km: float) -> list[dict]:
        """
        通過順ソート済みのIC/JCTリストから、直前に残したICとの間隔(progress_m)が
        min_spacing_km未満のものを間引く。HERE Routing APIは、IC間の距離が短すぎる
        (だいたい10km未満)ペアだと通行料金が不安定になる(0円になる等)ことが
        動作確認で分かったため、そもそも短すぎる間隔のICをペア候補から除外する。

        最初と最後のICは、出発地に最も近い入口・目的地に最も近い出口として重要なため、
        間隔条件を満たさなくても必ず残す。
        """
        n = len(interchanges)
        if n <= 2:
            return interchanges

        min_spacing_m = min_spacing_km * 1000
        kept = [interchanges[0]]
        for ic in interchanges[1:-1]:
            if ic["progress_m"] - kept[-1]["progress_m"] >= min_spacing_m:
                kept.append(ic)

        last = interchanges[-1]
        if last["progress_m"] - kept[-1]["progress_m"] >= min_spacing_m:
            kept.append(last)
        elif len(kept) > 1:
            # 最後のICが直前の1件と近すぎる場合、直前の1件を最後のICで置き換える
            # (出発地に最も近い入口である先頭は必ず残す)
            kept[-1] = last
        else:
            kept.append(last)

        return kept

    @staticmethod
    def _thin_by_distance(interchanges: list[dict], max_count: int) -> list[dict]:
        """
        通過順ソート済みのIC/JCTリストを、ルート上の実距離(progress_m)を基準に間引く。
        最遠点サンプリング(farthest-point sampling)を使い、既に選ばれた点から
        最も離れている点を1つずつ追加していく。これにより、
        - 最初(出発地に最も近い入口)と最後(目的地に最も近い出口)は必ず残る
        - 密集区間に偏らず、ルート全体に散らばった点が選ばれる
        - 候補が十分にある限り、指定した上限(max_count)を使い切る
        """
        n = len(interchanges)
        if max_count <= 1 or n <= max_count:
            return interchanges
        if max_count == 2:
            return [interchanges[0], interchanges[-1]]

        selected = [0, n - 1]
        while len(selected) < max_count:
            best_idx, best_dist = None, -1.0
            for idx in range(n):
                if idx in selected:
                    continue
                nearest_dist = min(abs(interchanges[idx]["progress_m"] - interchanges[s]["progress_m"]) for s in selected)
                if nearest_dist > best_dist:
                    best_dist = nearest_dist
                    best_idx = idx
            selected.append(best_idx)

        return [interchanges[i] for i in sorted(selected)]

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

            # JCT(ジャンクション)は高速道路同士の接続のみで一般道への出入口を持たないため、
            # コースパターンの入口・出口としては使えない。ICのみを候補として残す。
            usable_interchanges = [ic for ic in interchanges_raw if ic["type"] == "IC"]
            if len(usable_interchanges) < len(interchanges_raw):
                logger.info(
                    "JCTを除外しました(入口・出口として使えるICのみ): %d件 -> %d件",
                    len(interchanges_raw),
                    len(usable_interchanges),
                )
                logger.info(
                    "入口・出口の候補となるIC一覧: %s",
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

            # まず、IC間の距離が近すぎる(HERE Routing APIの通行料金が不安定になりやすい)
            # ものを間引く。
            spaced_interchanges = self._enforce_min_spacing(usable_interchanges, settings.min_interchange_spacing_km)
            if len(spaced_interchanges) < len(usable_interchanges):
                logger.info(
                    "IC間の最小間隔(%.1fkm)未満のものを間引きました: %d件 -> %d件",
                    settings.min_interchange_spacing_km,
                    len(usable_interchanges),
                    len(spaced_interchanges),
                )
                logger.info(
                    "間隔フィルタ後のIC/JCT一覧: %s",
                    " -> ".join(ic["name"] for ic in spaced_interchanges),
                )

            # 次に、検出IC数が多すぎる場合は、ルート上の実距離を基準に(密集区間に偏らないよう)間引く。
            # HERE側の呼び出しがIC組み合わせ数(N choose 2)で増えるため、上限はコスト対策も兼ねる。
            interchanges_for_patterns = spaced_interchanges
            truncated = len(spaced_interchanges) < len(usable_interchanges)
            if len(spaced_interchanges) > settings.max_interchanges:
                truncated = True
                interchanges_for_patterns = self._thin_by_distance(spaced_interchanges, settings.max_interchanges)
                logger.warning(
                    "IC数(%d)が上限(%d)を超えたため、距離ベースでさらに間引きました -> %d件で計算",
                    len(spaced_interchanges),
                    settings.max_interchanges,
                    len(interchanges_for_patterns),
                )
                logger.info(
                    "間引き後のIC/JCT一覧: %s",
                    " -> ".join(ic["name"] for ic in interchanges_for_patterns),
                )

            n = len(interchanges_for_patterns)
            entrance_coords = [(ic["entrance_lat"], ic["entrance_lng"]) for ic in interchanges_for_patterns]
            exit_coords = [(ic["exit_lat"], ic["exit_lng"]) for ic in interchanges_for_patterns]

            # 4. 一般道区間をRoute Matrixでまとめて取得 (Google, 2件)
            #    出発地->各ICの「入口」、各ICの「出口」->目的地、をそれぞれ1回のリクエストで
            logger.info("一般道区間(出発地->IC入口, IC出口->目的地)をまとめて取得中…")
            approach_matrix = await google_routes.compute_route_matrix([origin_ll], entrance_coords, avoid_highways=True)
            departure_matrix = await google_routes.compute_route_matrix(exit_coords, [dest_ll], avoid_highways=True)
            google_call_count += 2
            approach_results = approach_matrix[0]  # [IC0入口への結果, IC1入口への結果, ...]
            departure_results = [row[0] for row in departure_matrix]  # [IC0出口からの結果, ...]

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

            # 5. 高速区間(距離・時間・通行料金)は、IC入口->IC出口のペアごとにHERE Routing API
            #    へ問い合わせてまとめて取得する。
            #
            #    Google Routes APIはIC座標を経路の端点にすると料金所を正しく認識できず
            #    tollInfoが空になる問題が確認された。一方、HERE Routing APIで
            #    「HERE自身がジオコーディングしたIC入口・出口の座標」を使うと、正しく
            #    通行料金が取得できることを動作確認済み。距離・時間もこのレスポンスに
            #    含まれるため、料金と同じソース(HERE)から一貫して取得している。
            pairs = list(combinations(range(n), 2))
            logger.info("高速区間(距離・時間・料金、IC間ペアごと、HERE API)を取得中…(%d件)", len(pairs))
            here_semaphore = asyncio.Semaphore(settings.here_toll_concurrency)

            async def fetch_route_info(i: int, j: int) -> dict:
                async with here_semaphore:
                    return await here_routes.get_route_info(entrance_coords[i], exit_coords[j])

            here_results = await asyncio.gather(*[fetch_route_info(i, j) for i, j in pairs])
            here_call_count = len(pairs)

            # [DEBUG] 全パターンの結果を出力(件数が多い場合はターミナルが長くなります)
            for (i, j), info in zip(pairs, here_results):
                logger.info(
                    "[DEBUG][HERE] %s -> %s: %.1fkm / %.1f分 / %d円",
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
                toll_estimation_note=None,
                interchanges=[Interchange(**ic) for ic in (interchanges_for_patterns if truncated else usable_interchanges)],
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
