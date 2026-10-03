"""Check directed DB segments and their route-ordered aggregation offline."""
import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.services.toll_rates import TollRatesError, lookup_many


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=ROOT / "data/tolls.db")
    parser.add_argument("--from-name", required=True)
    parser.add_argument("--to-name", required=True)
    parser.add_argument("--via", nargs="+", required=True, help="JCT names in route order")
    parser.add_argument("--vehicle-type", default="normal")
    parser.add_argument("--fare", choices=["etc_toll", "normal_toll"], default="etc_toll")
    parser.add_argument("--time-unit", choices=["minutes", "seconds"], default="minutes")
    args = parser.parse_args()
    route = [args.from_name, *args.via, args.to_name]
    pairs = list(zip(route, route[1:])) + [(route[0], route[-1])]
    try:
        matches = lookup_many(args.db, pairs, route_names=route,
                              vehicle_type=args.vehicle_type, fare=args.fare,
                              time_unit=args.time_unit, allow_normal_fallback=True)
    except TollRatesError as exc:
        parser.exit(1, str(exc) + "\n")
    records = [dict(from_name=a, to_name=b, reason=matches[(a, b)].reason,
                    quote=asdict(matches[(a, b)].quote) if matches[(a, b)].quote else None)
               for a, b in pairs]
    print(json.dumps(records, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
