"""Local database fares only. Distances/times come from OSRM."""
import asyncio
from pathlib import Path

from app.config import settings
from app.models.name_stats import NameStats
from app.services import toll_rates

BACKEND_ROOT = Path(__file__).resolve().parents[2]


async def get_quotes(interchanges, pairs, *, route_names):
    names = [
        (interchanges[i].name, interchanges[j].name)
        for i, j in pairs
    ]
    return await asyncio.to_thread(
        toll_rates.lookup_many, BACKEND_ROOT / settings.toll_rates_db_path, names,
        vehicle_type=settings.toll_rates_vehicle_type, fare=settings.toll_rates_fare,
        allow_normal_fallback=settings.toll_rates_allow_normal_fallback,
        route_no=settings.toll_rates_route_no, route_names=route_names,
    )


def pricing_note(quote):
    notes = ["距離・時間は自前OSRM（渋滞反映なし）、料金はローカルDBです。",
        "一般道と高速の接続点をまたぐ右左折制限は別途確認が必要です。"]
    if quote.normal_fare:
        notes.append("通常料金を表示しています。")
    if quote.via_names:
        notes.append("DBの区間料金を合算しています（経由: " + " → ".join(quote.via_names) + "）。")
    return "".join(notes)


async def record_route_names(ic_jct_list) -> NameStats:
    observations=[ic_jct.name for ic_jct in ic_jct_list]
    return await asyncio.to_thread(toll_rates.record_route_names,
        BACKEND_ROOT / settings.toll_rates_db_path, observations)
