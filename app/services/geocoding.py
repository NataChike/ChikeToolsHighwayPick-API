"""ABR-only address geocoding; never fall back to another provider."""
import asyncio
import logging
import math
import re
import unicodedata
from dataclasses import dataclass

import httpx

from app.config import settings

logger = logging.getLogger("highway_route")

_DIGITS = r"[0-9０-９]+"
_HYPHENS = "－‐‑‒–—−"
_ADDRESS_NUMBERS = re.compile(
    rf"(?<![0-9０-９第〒{_HYPHENS}-]){_DIGITS}"
    rf"(?:[ \t]*[-{_HYPHENS}][ \t]*{_DIGITS})+(?=$|\s)"
)


def normalize_address(address: str) -> str:
    """Expand hyphenated address blocks, preserving explicit Japanese notation."""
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


class GeocodingError(RuntimeError):
    pass


@dataclass(frozen=True)
class GeocodingResult:
    coordinates: tuple[float, float]
    source: str


def _coordinates(lat, lng) -> tuple[float, float]:
    if isinstance(lat, bool) or isinstance(lng, bool):
        raise ValueError("Invalid coordinates")
    lat, lng = float(lat), float(lng)
    if not (math.isfinite(lat) and math.isfinite(lng)
            and -90 <= lat <= 90 and -180 <= lng <= 180):
        raise ValueError("Invalid coordinates")
    return lat, lng


def _abr_result(data) -> tuple[float, float] | None:
    if not isinstance(data, dict):
        return None
    features = data.get("features")
    if not isinstance(features, list) or len(features) != 1:
        return None
    feature = features[0]
    props = feature["properties"]
    score = float(props.get("score", 0))
    # Reject municipality/town centroids and partially matched facility names.
    levels = {"rsdtdsp_rsdt", "rsdtdsp_blk", "parcel"}
    if (not math.isfinite(score) or not settings.abr_min_score <= score <= 1
            or props.get("unmatched_address") not in (None, "")
            or props.get("match_level") not in levels
            or props.get("coordinates_level") not in levels):
        return None
    geometry = feature["geometry"]
    if geometry.get("type") != "Point":
        return None
    lng, lat = geometry["coordinates"]
    return _coordinates(lat, lng)


async def _abr_geocode(address: str):
    if not settings.abr_geocoder_url.strip():
        raise GeocodingError("ABRの接続URLが未設定です。")
    async with httpx.AsyncClient(timeout=settings.geocoding_local_timeout_seconds,
                                 follow_redirects=False, trust_env=False) as client:
        response = await client.get(settings.abr_geocoder_url.rstrip("/") + "/geocode",
                                    params={"address": address, "limit": 1},
                                    headers={"User-Agent": "ChikeToolsHighwayPickAPI/1.0"})
        response.raise_for_status()
        return _abr_result(response.json())


async def geocode(address: str) -> GeocodingResult:
    original_address = address.strip()
    address = normalize_address(original_address)
    if not address:
        raise GeocodingError("住所または施設名を入力してください。")
    if address != original_address:
        logger.info("Geocoding address notation normalized")
    try:
        coordinates = await asyncio.wait_for(
            _abr_geocode(address), timeout=settings.geocoding_local_timeout_seconds)
    except (httpx.HTTPError, asyncio.TimeoutError, ValueError, TypeError,
            KeyError, AttributeError, OverflowError) as exc:
        logger.warning("Geocoding source=abr: %s", type(exc).__name__)
        raise GeocodingError("ABRで住所を検索できません。接続先と稼働状況を確認してください。") from None
    if coordinates is None:
        raise GeocodingError("ABRで住所を十分な精度で特定できませんでした。"
                            "施設名ではなく番地を含む住所、または緯度経度を指定してください。")
    logger.info("Geocoding source=abr")
    return GeocodingResult(coordinates, "abr")
