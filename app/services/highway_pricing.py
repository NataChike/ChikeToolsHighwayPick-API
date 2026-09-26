"""Combine local quotes with HERE driving times, falling back per candidate."""
import asyncio
import logging
from pathlib import Path

from app.config import settings
from app.services import here_routes, toll_rates

logger = logging.getLogger("highway_route")
BACKEND_ROOT = Path(__file__).resolve().parent.parent.parent
HERE_NOTE = "そのルートの距離と料金は正しくない可能性があります。"
NORMAL_NOTE = "ETC料金のデータが無いため通常料金を表示しています。"


async def get_highway_infos(interchanges: list[dict], pairs: list[tuple[int, int]],
                           entrance_coords, exit_coords) -> list[dict]:
    names = [(interchanges[i]["name"], interchanges[j]["name"]) for i, j in pairs]
    try:
        quotes = await asyncio.to_thread(
            toll_rates.lookup_many, BACKEND_ROOT / settings.toll_rates_db_path, names,
            vehicle_type=settings.toll_rates_vehicle_type, fare=settings.toll_rates_fare,
            allow_normal_fallback=settings.toll_rates_allow_normal_fallback,
        )
    except toll_rates.TollRatesError:
        logger.warning("Toll database unavailable; falling back to HERE for all candidates")
        quotes = {}
    semaphore = asyncio.Semaphore(settings.here_toll_concurrency)

    async def fetch(i, j, names_pair):
        result = quotes.get(names_pair)
        quote = result.quote if result else None
        async with semaphore:
            if quote is None:
                logger.info("Highway pricing source=here entry=%s exit=%s reason=%s",
                            *names_pair, result.reason if result else "database_unavailable")
                info = await here_routes.get_route_info(entrance_coords[i], exit_coords[j])
                return {**info, "pricing_note": HERE_NOTE}
            duration = await here_routes.get_duration(entrance_coords[i], exit_coords[j])
            logger.info("Highway pricing source=sqlite entry=%s exit=%s fare=%s duration_source=here",
                        *names_pair, "normal" if quote.normal_fare else "etc")
            return {"distance_km": quote.distance_km, "duration_min": duration,
                    "toll_yen": quote.toll_yen,
                    "pricing_note": (NORMAL_NOTE if settings.toll_rates_fare == "etc_toll"
                                     else "通常料金を表示しています。") if quote.normal_fare else None}

    return await asyncio.gather(*[fetch(i, j, pair) for (i, j), pair in zip(pairs, names)])
