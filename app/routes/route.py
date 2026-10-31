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
    response_model=RouteResponse,
    dependencies=[Depends(check_rate_limit)],
)
async def compute_route_patterns(req: RouteRequest):
    return await service.compute_route_patterns(req)

