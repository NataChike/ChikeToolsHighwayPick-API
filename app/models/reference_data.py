from dataclasses import dataclass
from app.models.reference_route import ReferenceRoute
from app.models.route_ic_jct import RouteIcJct
from app.services.osrm_corridor import Corridor

@dataclass
class ReferenceData:
    reference_route: ReferenceRoute
    raw: list[RouteIcJct]
    corridor: Corridor
