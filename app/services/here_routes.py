"""
HERE Routing API (v8) から所要時間と代替用の料金・距離を取得するサービス。

Google Routes APIでは、IC/JCTの座標を経路の端点(出発地・目的地)にすると
料金所を正しく認識できず、通行料金が空になる問題が確認された。
HERE Routing APIで同じ区間(浦和IC -> 岩槻IC)をテストしたところ、
料金(fares)を含むレスポンスが返ってくることを確認したため、
IC間の正確な通行料金の取得にはこちらを使う。

DBで料金・距離を取得できる場合はget_durationのみを使用する。
DB欠損時はget_route_infoで従来の料金・距離・所要時間を取得する。
"""
import logging
import math

import httpx

from app.config import settings

logger = logging.getLogger("highway_route")

HERE_ROUTES_URL = "https://router.hereapi.com/v8/routes"


class HereApiError(RuntimeError):
    pass


async def get_duration(origin: tuple[float, float], destination: tuple[float, float]) -> float:
    """Return driving minutes only; toll and distance values come from local data."""
    params = {
        "origin": f"{origin[0]},{origin[1]}",
        "destination": f"{destination[0]},{destination[1]}",
        "transportMode": "car", "departureTime": "any",
        "return": "summary", "apiKey": settings.here_api_key,
    }
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.get(HERE_ROUTES_URL, params=params)
        response.raise_for_status()
        data = response.json()
        sections = data["routes"][0]["sections"]
        if not sections:
            raise ValueError("Empty route")
        durations = [section["summary"]["duration"] for section in sections]
        if any(isinstance(value, bool) or not isinstance(value, (int, float))
               or not math.isfinite(value) or value < 0 for value in durations):
            raise ValueError("Invalid duration")
        return round(sum(durations) / 60, 1)
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
        raise HereApiError("高速区間の所要時間を取得できませんでした。") from None


async def get_route_info(origin: tuple[float, float], destination: tuple[float, float]) -> dict:
    """
    2点間(entry ICの入口 -> exit ICの出口 を想定)の距離・所要時間・通行料金を
    1回のリクエストでまとめて取得する。

    entrance/exit座標(HERE自身がジオコーディングした座標)を使うことで、
    通行料金(tolls)が正しく取得できることを動作確認済み。
    このため、高速区間の距離・時間もGoogle側の値ではなく、料金と同じ
    HEREのレスポンスから取得することで、値の一貫性を保っている。

    `tolls[transponders]=all` を指定すると、ETCの時間帯別料金
    (深夜割引・休日割引等、`applicableTimes`で区別される)が全て
    `fares`に列挙されるようになる。通常料金(割引なしの基本料金)は、
    同じ料金システム(首都高速・NEXCO等)内で最も高い金額であるという
    前提(割引は必ず通常料金より安い)で判定している。

    戻り値: {distance_km, duration_min, toll_yen}
    """
    params = {
        "origin": f"{origin[0]},{origin[1]}",
        "destination": f"{destination[0]},{destination[1]}",
        "transportMode": "car",
        "departureTime": "any",
        "return": "summary,tolls",
        "currency": "JPY",
        "tolls[transponders]": "all",
        "apiKey": settings.here_api_key,
    }
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.get(HERE_ROUTES_URL, params=params)
        response.raise_for_status()
        data = response.json()
    except (httpx.HTTPError, ValueError):
        raise HereApiError("高速区間の料金・距離・所要時間を取得できませんでした。") from None
    try:
        return _route_info(data)
    except (KeyError, IndexError, TypeError, AttributeError, ValueError, OverflowError):
        raise HereApiError("高速区間の経路データが不正です。") from None


def _route_info(data: dict) -> dict:
    routes = data.get("routes", [])
    if not routes:
        raise HereApiError("高速区間のルートが見つかりませんでした。")

    sections = routes[0].get("sections", [])
    if not sections or any(
        isinstance(s.get("summary", {}).get(key), bool)
        or not isinstance(s.get("summary", {}).get(key), (int, float))
        or not math.isfinite(s["summary"][key]) or s["summary"][key] < 0
        for s in sections for key in ("length", "duration")
    ):
        raise HereApiError("高速区間の距離・所要時間が不正です。")

    total_distance_m = sum(s.get("summary", {}).get("length", 0) for s in sections)
    total_duration_s = sum(s.get("summary", {}).get("duration", 0) for s in sections)

    total_toll = 0
    has_toll = False
    for section in sections:
        for toll in section.get("tolls", []):
            # 1つのtoll(料金システム、例: 首都高速・NEXCO)には、深夜割引・休日割引等
            # 時間帯によって異なる複数のfaresが含まれることがある。
            # 通常のETC料金(割引なし)は、その中で最も高い金額を採用する。
            jpy_prices = [
                fare["price"]["value"]
                for fare in toll.get("fares", [])
                if fare.get("price", {}).get("currency") in (None, "JPY")
            ]
            if jpy_prices:
                if any(isinstance(price, bool) or not isinstance(price, (int, float)) or not math.isfinite(price)
                       or price < 0 or int(price) != price for price in jpy_prices):
                    raise HereApiError("高速区間の料金データが不正です。")
                total_toll += int(max(jpy_prices))
                has_toll = True

    if not has_toll:
        raise HereApiError("高速区間の料金を取得できませんでした。")

    return {
        "distance_km": round(total_distance_m / 1000, 1),
        "duration_min": round(total_duration_s / 60, 1),
        "toll_yen": total_toll,
    }


async def get_toll(origin: tuple[float, float], destination: tuple[float, float]) -> int:
    """[互換用] 通行料金のみを取得する。距離・時間も必要な場合は get_route_info を使うこと。"""
    info = await get_route_info(origin, destination)
    return info["toll_yen"]
