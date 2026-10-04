"""Conservative ABR -> self-hosted Nominatim -> Google geocoding."""
import asyncio
import logging
import math
import re
import unicodedata
from dataclasses import dataclass

import httpx

from app.config import settings
from app.services import google_routes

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


def _normalized(value: str) -> str:
    return "".join(unicodedata.normalize("NFKC", value).casefold().split())


def _nominatim_result(data, address: str) -> tuple[float, float] | None:
    if not isinstance(data, list):
        return None
    matches = []
    for item in data:
        try:
            category = item.get("category", item.get("class"))
            # importance is popularity, not a confidence score. Require a
            # named POI, an exact name match and a unique acceptable candidate.
            if category not in {"amenity", "shop", "tourism", "leisure", "office",
                                "building", "railway", "aeroway"}:
                continue
            if category == "railway" and item.get("type") not in {"station", "halt"}:
                continue
            if category == "aeroway" and item.get("type") != "aerodrome":
                continue
            if item.get("address", {}).get("country_code") != "jp":
                continue
            names = [item.get("name", "")]
            names.extend(item.get("namedetails", {}).get(key, "")
                         for key in ("name", "name:ja", "official_name", "short_name"))
            if not any(isinstance(name, str) and _normalized(name) == _normalized(address)
                       for name in names):
                continue
            matches.append(_coordinates(item["lat"], item["lon"]))
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            continue
    return matches[0] if len(matches) == 1 else None


async def _local_geocode(source: str, base_url: str, address: str):
    if not base_url.strip():
        return None
    if source == "abr":
        path, params = "/geocode", {"address": address, "limit": 1}
    else:
        path, params = "/search", {
            "q": address, "format": "jsonv2", "limit": 5,
            "countrycodes": "jp", "addressdetails": 1, "namedetails": 1,
        }
    async with httpx.AsyncClient(timeout=settings.geocoding_local_timeout_seconds) as client:
        response = await client.get(base_url.rstrip("/") + path, params=params,
                                    headers={"User-Agent": "ChikeToolsHighwayPickAPI/1.0"})
        response.raise_for_status()
        data = response.json()
    return _abr_result(data) if source == "abr" else _nominatim_result(data, address)


async def geocode(address: str) -> GeocodingResult:
    original_address = address.strip()
    address = normalize_address(original_address)
    if not address:
        raise GeocodingError("住所または施設名を入力してください。")
    if address != original_address:
        logger.info("Geocoding address notation normalized")
    for source, url in (("abr", settings.abr_geocoder_url),
                        ("nominatim", settings.nominatim_url)):
        try:
            coordinates = await asyncio.wait_for(
                _local_geocode(source, url, address),
                timeout=settings.geocoding_local_timeout_seconds,
            )
            if coordinates is not None:
                logger.info("Geocoding source=%s", source)
                return GeocodingResult(coordinates, source)
            logger.info("Geocoding source=%s: no reliable match", source)
        except (httpx.HTTPError, asyncio.TimeoutError, ValueError, TypeError,
                KeyError, AttributeError, OverflowError) as exc:
            # Do not log request URLs: they can contain addresses or API keys.
            logger.warning("Geocoding source=%s: %s; falling back", source, type(exc).__name__)
    try:
        coordinates = _coordinates(*(await google_routes.geocode(address)))
    except (google_routes.GoogleRoutesError, httpx.HTTPError, ValueError,
            TypeError, KeyError, IndexError, AttributeError, OverflowError):
        raise GeocodingError("住所を特定できませんでした。入力内容を確認し、再度お試しください。") from None
    logger.info("Geocoding source=google")
    return GeocodingResult(coordinates, "google")
