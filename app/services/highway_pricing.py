"""Combine local quotes with HERE driving times, falling back per candidate."""
import asyncio
import logging
from pathlib import Path

from app.config import settings
from app.services import here_routes, toll_rates, toll_store

logger = logging.getLogger("highway_route")
BACKEND_ROOT = Path(__file__).resolve().parent.parent.parent
NORMAL_NOTE = "ETC料金のデータが無いため通常料金を表示しています。"


async def get_highway_infos(interchanges: list[dict], pairs: list[tuple[int, int]],
                           entrance_coords, exit_coords, *, stats: dict | None = None) -> list[dict | None]:
    counters = stats if stats is not None else {}
    counters.update(here_calls=0, here_db_pairs=0, saved_pairs=0)
    pending_updates = []
    names = [(interchanges[i]["name"], interchanges[j]["name"]) for i, j in pairs]
    try:
        quotes = await asyncio.to_thread(
            toll_rates.lookup_many, BACKEND_ROOT / settings.toll_rates_db_path, names,
            vehicle_type=settings.toll_rates_vehicle_type, fare=settings.toll_rates_fare,
            allow_normal_fallback=settings.toll_rates_allow_normal_fallback,
            time_unit=settings.toll_rates_time_unit,
            route_names=[ic["name"] for ic in interchanges],
        )
    except toll_rates.TollRatesError:
        logger.warning("Toll database unavailable; falling back to HERE for all candidates")
        quotes = {}
    semaphore = asyncio.Semaphore(settings.here_toll_concurrency)
    logger.info(
        "DB lookup summary: pairs=%d direct=%d aggregated=%d missing=%d",
        len(names),
        sum(bool(r.quote) and not r.quote.via_names for r in quotes.values()),
        sum(bool(r.quote) and bool(r.quote.via_names) for r in quotes.values()),
        sum(not quotes.get(pair) or quotes[pair].quote is None for pair in names),
    )

    async def fetch(i, j, names_pair):
        result = quotes.get(names_pair)
        quote = result.quote if result else None
        fields = ("toll_yen", "distance_km", "duration_min")
        info = {field: getattr(quote, field) if quote else None for field in fields}
        missing = {field for field, value in info.items() if value is None}
        fallback = {}
        if missing:
            try:
                async with semaphore:
                    fallback = await here_routes.get_route_info(
                        entrance_coords[i], exit_coords[j], fields=missing, with_metadata=True
                    )
            except here_routes.HereApiError as exc:
                counters["here_calls"] += exc.call_count
                if exc.reason in {"no_route", "no_sections", "missing_toll_data", "missing_summary_field"}:
                    logger.warning(
                        "Skipping highway pair entry=%s exit=%s requested=%s reason=%s status=%s field=%s",
                        *names_pair, ",".join(sorted(missing)), exc.reason,
                        exc.status if exc.status is not None else "-", exc.field or "-",
                    )
                    return None
                logger.error(
                    "HERE fallback failed entry=%s exit=%s requested=%s reason=%s status=%s field=%s",
                    *names_pair, ",".join(sorted(missing)), exc.reason,
                    exc.status if exc.status is not None else "-", exc.field or "-",
                )
                raise
            counters["here_calls"] += fallback.get("_here_call_count", 1)
            pending_updates.append((names_pair, {field: fallback[field] for field in missing}))
            for field in missing:
                info[field] = fallback[field]
        sources = {field: fallback.get("_sources", {}).get(field, "HERE") if field in missing
                   else quote.sources[index] for index, field in enumerate(fields)}
        if "HERE_DB" in sources.values():
            counters["here_db_pairs"] += 1
        logger.info(
            "Highway pricing entry=%s exit=%s toll_source=%s distance_source=%s duration_source=%s "
            "db_mode=%s via=%s reason=%s",
            *names_pair, sources["toll_yen"], sources["distance_km"], sources["duration_min"],
            "sum" if quote and quote.via_names else "direct", (" -> ".join(quote.via_names) or "-") if quote else "-",
            result.reason if result else "database_unavailable",
        )
        info["pricing_note"] = (NORMAL_NOTE if settings.toll_rates_fare == "etc_toll"
                                else "通常料金を表示しています。") if quote and quote.normal_fare and "toll_yen" not in missing else None
        if quote and quote.via_names and "toll_yen" not in missing:
            combined_note = "DBの区間料金を合算した金額です（経由: " + " → ".join(quote.via_names) + "）。"
            info["pricing_note"] = (info["pricing_note"] or "") + combined_note
        info["here_call_count"] = fallback.get("_here_call_count", 1) if missing else 0
        return info

    # Bound task creation as well as HTTP concurrency on long-distance routes.
    jobs = iter(enumerate(zip(pairs, names)))
    results = [None] * len(pairs)

    async def worker():
        for index, ((i, j), pair) in jobs:
            results[index] = await fetch(i, j, pair)

    tasks = [asyncio.create_task(worker()) for _ in range(min(len(pairs), settings.here_toll_concurrency))]
    try:
        await asyncio.gather(*tasks)
        return results
    finally:
        # A fatal error must not leave queued HERE calls running after the response.
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if pending_updates:
            try:
                counters["saved_pairs"] = await asyncio.to_thread(
                    toll_store.save_many, BACKEND_ROOT / settings.toll_rates_db_path,
                    pending_updates, vehicle_type=settings.toll_rates_vehicle_type,
                )
            except toll_rates.TollRatesError as exc:
                logger.error("HERE DB save failed: %s", exc)
                for info in results:
                    if info is not None:
                        info["pricing_note"] = (info["pricing_note"] or "") + "HERE取得結果をDBへ保存できませんでした。"
        logger.info("HERE DB summary: actual_calls=%d stored_pairs=%d saved_pairs=%d",
                    counters["here_calls"], counters["here_db_pairs"], counters["saved_pairs"])
