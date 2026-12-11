from fastapi import APIRouter, Depends

from app.models.geocoding_request import GeocodingRequest
from app.models.geocoding_response import GeocodingResponse
from app.services.geocoding_service import GeocodingService
from app.services.rate_limiter import check_rate_limit


router = APIRouter(
    prefix="/api/highway-pick/geocoding",
    tags=["geocoding"]
)
service = GeocodingService()

@router.post(
    "/",
    summary="座標変換API",
    description="地名から座標に変換する",
    response_model=GeocodingResponse,
    dependencies=[Depends(check_rate_limit)],
)
async def geocoding(req: GeocodingRequest):
    return await service.geocoding(req)

