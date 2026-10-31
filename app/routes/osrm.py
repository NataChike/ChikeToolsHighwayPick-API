"""Explicit OSRM query for route inspection, including SA ramp endpoints."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from typing import Literal

from app.models.lat_lng import LatLng
from app.services.osrm_routes import OsrmClient, OsrmError
from app.services.rate_limiter import check_rate_limit
from app.services.route_service import bounded_calculation

router = APIRouter(prefix="/api/highway-pick/osrm", tags=["osrm"])


class Request(BaseModel):
<<<<<<< HEAD
    graph: Literal["surface", "highway", "reference"]
=======
    graph: Literal["surface", "highway"]
>>>>>>> e4f8f508c694af05d434edec0af347309ba5d666
    origin: LatLng
    destination: LatLng
    origin_radius_m: float = Field(default=2, gt=0, le=1000)
    destination_radius_m: float = Field(default=2, gt=0, le=1000)


@router.post("/route", dependencies=[Depends(check_rate_limit)])
async def route(req: Request):
    async def calculate():
        try:
            async with OsrmClient() as client:
                result = await client.route(
                    req.graph, (req.origin.lat, req.origin.lng),
                    (req.destination.lat, req.destination.lng),
                    radiuses=(req.origin_radius_m, req.destination_radius_m))
        except (ValueError, TypeError):
            raise HTTPException(status_code=422, detail="緯度経度が不正です。") from None
        except OsrmError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
        if result is None:
            raise HTTPException(status_code=404, detail="指定範囲内に経路がありません。")
        return dict(**result.segment(), graph=req.graph,
                    geometry=dict(type="LineString", coordinates=[[lng, lat] for lat, lng in result.geometry]),
                    waypoints=[dict(lat=lat, lng=lng) for lat, lng in result.snapped],
                    has_uturn=result.has_uturn,
                    note="OSRMの推定値（渋滞反映なし）。料金はこのエンドポイントでは算定しません。")
    return await bounded_calculation(calculate)
