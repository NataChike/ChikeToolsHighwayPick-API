from dataclasses import dataclass

from app.models.route_ic_jct import RouteIcJct

@dataclass
class PricingCandidates:
    pricing_raw: list[RouteIcJct]
    excluded_names: set[str]