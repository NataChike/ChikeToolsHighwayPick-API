from fastapi import APIRouter, Depends

from app.models.route_request import RouteRequest
from app.models.route_response import RouteResponse
from app.services.rate_limiter import check_rate_limit
from app.services.route_service import RouteService

router = APIRouter(
    prefix="/api/highway-pick/route",
    tags=["route"]
)
service = RouteService()

@router.post(
    "/",
    summary="ルート出力API",
    description="ルート情報（料金・距離・時間）一覧を出力する",
    response_model=RouteResponse,
    dependencies=[Depends(check_rate_limit)],
)
async def compute_route_patterns(req: RouteRequest):
    return await service.compute_route_patterns(req)

