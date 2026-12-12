import asyncio
import time

import httpx
from fastapi import HTTPException

from app.config import settings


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

    async def address_suggest(self, query: str):
        query = query.strip()

        if len(query) < 3:
            return []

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

            # キャッシュ保存
            await self.save_cache(cache_key, results)

            return results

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