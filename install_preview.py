"""Apply small, checked edits to the installed version, preserving prior patches."""
import argparse
import ast
from pathlib import Path


def replace(s, old, new):
    if s.count(old) != 1:
        raise ValueError(f"Expected one anchor: {old[:100]!r}")
    return s.replace(old, new, 1)


def edits(root):
    patch = {}
    def read(name):
        return (root / name).read_text()
    name = "app/models/route_request.py"
    s = read(name)
    if "    summary_only:" not in s:
        patch[name] = replace(s, "class RouteRequest(BaseModel):", "class RouteRequest(BaseModel):\n    summary_only: bool = False")
    name = "app/models/course_pattern.py"
    s = read(name)
    if "    detail_token:" not in s:
        patch[name] = s.rstrip() + "\n    detail_token: str | None = None\n    map_paths: list[list[tuple[float, float]]] | None = None\n"
    name = "app/services/route_service.py"
    s = read(name)
    if "await build_preview(" not in s:
        s = replace(s, "class RouteService:", "from app.services.route_preview import build_preview\n\n\nclass RouteService:")
        fields = ("dict(search_level=req.search_level, search_summary=search_summary)"
                  if "search_summary = dict(" in s else "{}")
        display = ", display_endpoints=all_endpoints" if "all_endpoints = endpoints" in s else ""
        s = replace(s, "            matrix = {}", f"""            if req.summary_only and settings.osrm_table_enabled:
                summary = await build_preview(client, origin=origin, destination=destination,
                    fastest=fastest, endpoints=endpoints, eligible=eligible, quotes=quotes,
                    route_names=[ic["name"] for ic in pricing_raw], response_fields={fields}{display})
                if summary is not None:
                    logger.info("Route summary total_s=%.3f", time.perf_counter() - started)
                    return summary
            matrix = {{}}""")
        s = replace(s, '                    pricing_note=note))',
            '                    pricing_note=note,\n                    map_paths=[approach.geometry, highway.geometry, departure.geometry] if req.summary_only else None))')
        patch[name] = s
    name = "app/routes/route.py"
    s = read(name)
    if '"/detail/"' not in s:
        s += """
from pydantic import BaseModel, Field
from fastapi import HTTPException, Response
from app.services.route_service import bounded_calculation
from app.services.route_preview import get_detail
from app.services.osrm_routes import OsrmError
from app.services.toll_rates import TollRatesError


class DetailRequest(BaseModel):
    token: str = Field(pattern=r"^[A-Za-z0-9_-]{32}\\.[0-9]{1,7}$", max_length=40)


@router.post("/detail/", dependencies=[Depends(check_rate_limit)])
async def route_detail(req: DetailRequest, response: Response):
    response.headers["Cache-Control"] = "no-store"
    token, index = req.token.split(".")
    try:
        return await bounded_calculation(lambda: get_detail(token, int(index)))
    except OsrmError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    except TollRatesError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
"""
        patch[name] = s
    patch["app/services/route_preview.py"] = (Path(__file__).parent / "app/services/route_preview.py").read_text()
    for name, s in patch.items():
        ast.parse(s, filename=name)
    return patch


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    for name, content in edits(args.root).items():
        if not args.check:
            (args.root / name).write_text(content)
        print(name)
