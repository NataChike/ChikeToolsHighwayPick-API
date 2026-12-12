import asyncio
import time

import httpx
from fastapi import HTTPException

from app.config import settings
from app.models.address_suggest_response import AddressSuggestResponse


class AddressSuggestService:

    def __init__(self):
        self.search_cache = {}
        self.cache_lock = asyncio.Lock()
        self.http_client: httpx.AsyncClient | None = None

    async def start(self):
        """
        HTTPクライアント初期化
        アプリケーション起動時に呼び出す
        """
        if self.http_client is None:
            self.http_client = httpx.AsyncClient(
                timeout=httpx.Timeout(5.0),
                headers={
                    "User-Agent": "MyMapApplication/1.0"
                }
            )

    async def close(self):
        """
        HTTPクライアント終了
        アプリケーション終了時に呼び出す
        """
        if self.http_client is not None:
            await self.http_client.aclose()
            self.http_client = None

    async def address_suggest(
        self,
        query: str
    ) -> list[AddressSuggestResponse]:

        query = query.strip()

        if self.http_client is None:
            raise HTTPException(
                status_code=503,
                detail="住所検索サービスが初期化されていません"
            )

        # キャッシュキー
        cache_key = query.casefold()

        # キャッシュ確認
        cached = await self.get_cached_result(cache_key)

        if cached is not None:
            return cached

        params = {
            "q": query,
            "format": "jsonv2",
            "limit": 5,
            "addressdetails": 1,
            "countrycodes": "jp",
            "accept-language": "ja",
        }

        try:
            response = await self.http_client.get(
                f"{settings.nominatim_url.rstrip('/')}/search",
                params=params
            )

            response.raise_for_status()
            results = response.json()

            address_suggest_response: list[AddressSuggestResponse] = []
            seen_labels: set[str] = set()

            for item in results:
                suggestion_label = self.create_suggestion_label(item)

                # suggestion_label が重複していたらスキップ
                if suggestion_label in seen_labels:
                    continue

                seen_labels.add(suggestion_label)

                address_suggest_response.append(
                    AddressSuggestResponse(
                        lat=item["lat"],
                        lon=item["lon"],
                        suggestion_label=suggestion_label,
                    )
                )

            await self.save_cache(cache_key, address_suggest_response)

            return address_suggest_response

        except httpx.TimeoutException:
            raise HTTPException(
                status_code=504,
                detail="Nominatimの応答がタイムアウトしました"
            )

        except httpx.HTTPStatusError:
            raise HTTPException(
                status_code=502,
                detail="Nominatim APIから正常な応答がありません"
            )

        except httpx.HTTPError:
            raise HTTPException(
                status_code=502,
                detail="Nominatimとの通信に失敗しました"
            )

    async def get_cached_result(self, key: str):

        async with self.cache_lock:
            item = self.search_cache.get(key)
            if item is None:
                return None

            saved_at, result = item

            if time.monotonic() - saved_at > settings.nominatim_cache_ttl:
                del self.search_cache[key]
                return None

            return result

    async def save_cache(self, key: str, result):

        async with self.cache_lock:
            now = time.monotonic()

            # 有効期限切れキャッシュを削除
            expired = [
                k
                for k, (saved_at, _) in self.search_cache.items()
                if now - saved_at > settings.nominatim_cache_ttl
            ]

            for k in expired:
                self.search_cache.pop(k, None)

            max_size = settings.nominatim_cache_max_size

            # キャッシュ上限が0以下なら保存しない
            if max_size <= 0:
                return

            # 上限に達した場合は最も古いものを削除
            if len(self.search_cache) >= max_size:
                oldest_key = min(
                    self.search_cache,
                    key=lambda k: self.search_cache[k][0]
                )

                self.search_cache.pop(oldest_key, None)

            self.search_cache[key] = (now, result)

    def create_suggestion_label(self, item: dict) -> str:
        address = item.get("address") or {}

        # 郵便番号
        postcode = address.get("postcode", "")

        # 都道府県
        prefecture = (
            address.get("state")
            or address.get("province")
            or ""
        )

        # 郡
        county = address.get("county", "")

        # 市区町村・町村
        city = (
            address.get("city")
            or address.get("town")
            or address.get("village")
            or address.get("municipality")
            or ""
        )

        # 地区名
        area = (
            address.get("suburb")
            or address.get("quarter")
            or address.get("neighbourhood")
            or ""
        )

        # 建物名・施設名
        building = (
            address.get("building")
            or item.get("name")
            or ""
        )

        parts = []

        if postcode:
            parts.append(f"[{postcode}]")

        if prefecture:
            parts.append(prefecture)

        if county and city:
            parts.append(county)
            parts.append(city)
        elif city:
            parts.append(city)
        elif county:
            parts.append(county)

        if area:
            parts.append(area)

        if building and building not in parts:
            parts.append(building)

        # 必要な情報が取得できなかった場合
        if not parts:
            return item.get("display_name", "")

        return " ".join(parts)