from fastapi import APIRouter, Depends, Query

from app.models.address_suggest_response import AddressSuggestResponse
from app.services.address_suggest_service import AddressSuggestService
from app.services.rate_limiter import check_rate_limit


router = APIRouter(
    prefix="/api/highway-pick/address-suggest",
    tags=["address-suggest"]
)
service = AddressSuggestService()

@router.post(
    "/",
    summary="住所サジェストAPI",
    description="検索ワードから住所候補を出力する",
    response_model=list[AddressSuggestResponse],
    dependencies=[Depends(check_rate_limit)],
)
async def address_suggest(query: str = Query(..., min_length=1, max_length=200)):
    return await service.address_suggest(query)

