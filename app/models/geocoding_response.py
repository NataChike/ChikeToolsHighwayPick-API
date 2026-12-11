from pydantic import BaseModel

from app.models.geocoding_result import GeocodingResult



class GeocodingResponse(BaseModel):
    origin_results: list[GeocodingResult]
    destination_results: list[GeocodingResult]
    origin_count: int
    destination_count: int
