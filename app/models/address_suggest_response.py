from pydantic import BaseModel

class AddressSuggestResponse(BaseModel):
    lat: str
    lon: str
    suggestion_label: str