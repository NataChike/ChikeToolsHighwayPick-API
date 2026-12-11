"""ABR first, then self-hosted Nominatim for addresses and facilities."""
import asyncio
import logging
import math
import re
import unicodedata

from fastapi import HTTPException
import httpx

from app.config import settings
from app.models.geocoding_response import GeocodingResponse
from app.models.geocoding_result import GeocodingResult

logger = logging.getLogger("highway_route")

_DIGITS = r"[0-9０-９]+"
_HYPHENS = "－‐‑‒–—−"
_ADDRESS_NUMBERS = re.compile(
    rf"(?<![0-9０-９第〒{_HYPHENS}-]){_DIGITS}"
    rf"(?:[ \t]*[-{_HYPHENS}][ \t]*{_DIGITS})+(?=$|\s)"
)





NOT_FOUND_MESSAGE = "施設名、住所がヒットしませんでした。住所の番地を無くすなどして、より抽象的なキーワードで再度検索してみてください。"


class GeocodingError(RuntimeError):
    def __init__(self, message, *, status_code=422):
        super().__init__(message)
        self.status_code = status_code

class GeocodingService:
    async def geocoding(self, req):
        try:
            origin_results: list[GeocodingResult] = await self.geocode(req.origin_lat, req.origin_lng, req.origin)
            destination_results: list[GeocodingResult] = await self.geocode(req.destination_lat, req.destination_lng, req.destination)

            return GeocodingResponse(
                origin_results=origin_results,
                destination_results=destination_results,
                origin_count=len(origin_results),
                destination_count=len(destination_results)
            )
        except GeocodingError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail=str(exc),
            ) from None
    @staticmethod
    def _coordinates(lat, lng) -> tuple[float, float]:
        if isinstance(lat, bool) or isinstance(lng, bool):
            raise ValueError("Invalid coordinates")
        lat, lng = float(lat), float(lng)
        if not (math.isfinite(lat) and math.isfinite(lng)
                and -90 <= lat <= 90 and -180 <= lng <= 180):
            raise ValueError("Invalid coordinates")
        return lat, lng


    # def _abr_result(self, data) -> tuple[float, float] | None:
    #     if not isinstance(data, dict):
    #         return None
    #     features = data.get("features")
    #     if not isinstance(features, list) or len(features) != 1:
    #         return None
    #     feature = features[0]
    #     props = feature["properties"]
    #     score = float(props.get("score", 0))
    #     # Reject municipality/town centroids and partially matched facility names.
    #     levels = {"rsdtdsp_rsdt", "rsdtdsp_blk", "parcel"}
    #     if (not math.isfinite(score) or not settings.abr_min_score <= score <= 1
    #             or props.get("unmatched_address") not in (None, "", [])
    #             or props.get("match_level") not in levels
    #             or props.get("coordinates_level") not in levels):
    #         return None
    #     geometry = feature["geometry"]
    #     if geometry.get("type") != "Point":
    #         return None
    #     lng, lat = geometry["coordinates"]
    #     return self._coordinates(lat, lng)


    # async def _abr_geocode(self, address: str):
    #     if not settings.abr_geocoder_url.strip():
    #         raise GeocodingError("ABRの接続URLが未設定です。")
    #     async with httpx.AsyncClient(timeout=settings.geocoding_local_timeout_seconds,
    #                                 follow_redirects=False, trust_env=False) as client:
    #         response = await client.get(settings.abr_geocoder_url.rstrip("/") + "/geocode",
    #                                     params={"address": address, "limit": 1},
    #                                     headers={"User-Agent": "ChikeToolsHighwayPickAPI/1.0"})
    #         response.raise_for_status()
    #         return self._abr_result(response.json())


    def _nominatim_result(self, data) -> list[GeocodingResult]:
        # データがリスト型でない場合はエラー
        if not isinstance(data, list):
            raise ValueError("invalid Nominatim response")

        results: list[GeocodingResult] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            try:
                address_data = item.get("address") or {}
                if address_data.get("country_code", "").lower() != "jp":
                    continue
                coordinates = self._coordinates(item["lat"], item["lon"])
                address = "".join(
                    str(address_data.get(key, ""))
                    for key in (
                        "state",
                        "city",
                        "town",
                        "village",
                        "suburb",
                        "city_district",
                        "road",
                        "house_number",
                    )
                )
                results.append(
                    GeocodingResult(
                        coordinates=coordinates,
                        address=address
                    )
                )

            except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
                continue
        return results


    async def _nominatim_geocode(self, query: str) -> list[GeocodingResult]:
        if not settings.nominatim_url.strip():
            raise GeocodingError("Nominatimの接続URLが未設定です。", status_code=503)
        async with httpx.AsyncClient(timeout=settings.nominatim_timeout_seconds,
                                    follow_redirects=False, trust_env=False) as client:
            response = await client.get(settings.nominatim_url.rstrip("/") + "/search",
                                        params={"q": query, "format": "jsonv2", "limit": 5,
                                                "countrycodes": "jp", "addressdetails": 1,
                                                "namedetails": 1, "dedupe": 1,
                                                "accept-language": "ja"},
                                        headers={"User-Agent": "ChikeToolsHighwayPickAPI/1.0"})
            response.raise_for_status()
            return self._nominatim_result(response.json())


    async def geocode(self, lat, lng, address: str) -> list[GeocodingResult]:
        """座標が指定されていれば使用し、なければ住所をジオコーディングする。"""
        if lat is not None and lng is not None:
            return [
                GeocodingResult(
                    coordinates=(lat, lng),
                    address=""
                )
            ]
        else:
            original_address = address.strip()
            if not original_address:
                raise GeocodingError(NOT_FOUND_MESSAGE)
            normalized = self.normalize_address(original_address)
            if normalized != original_address:
                logger.info("Geocoding address notation normalized")
            failures = 0
            # providers = (("abr", self._abr_geocode, normalized, settings.geocoding_local_timeout_seconds),
            #             ("nominatim", self._nominatim_geocode, original_address, settings.nominatim_timeout_seconds))
            providers = [("nominatim", self._nominatim_geocode, original_address, settings.nominatim_timeout_seconds)]
            for source, lookup, query, timeout in providers:
                try:
                    results: list[GeocodingResult] = await asyncio.wait_for(lookup(query), timeout=timeout)
                    if results is not None:
                        logger.info("Geocoding source=%s", source)
                        return results
                    logger.info("Geocoding source=%s: no acceptable match", source)
                except (GeocodingError, httpx.HTTPError, asyncio.TimeoutError, ValueError, TypeError,
                        KeyError, IndexError, AttributeError, OverflowError) as exc:
                    failures += 1
                    # Never log raw queries, response bodies or request URLs.
                    logger.warning("Geocoding source=%s: %s", source, type(exc).__name__)
            # Keep the requested user message on both no-match and backend failure paths.
            raise GeocodingError(NOT_FOUND_MESSAGE, status_code=503 if failures else 422)

    @staticmethod
    def normalize_address(address: str) -> str:
        """ハイフン区切りの番地を日本語ベース（〇丁目〇番〇号など）に変換"""
        def replace(match):
            numbers = [unicodedata.normalize("NFKC", number)
                    for number in re.findall(_DIGITS, match.group())]
            if len(numbers) == 3:
                return f"{numbers[0]}丁目{numbers[1]}番{numbers[2]}号"
            if len(numbers) == 2:
                return f"{numbers[0]}番{numbers[1]}号"
            # Longer blocks may include room numbers; do not guess their structure.
            return match.group()
        return _ADDRESS_NUMBERS.sub(replace, address.strip())