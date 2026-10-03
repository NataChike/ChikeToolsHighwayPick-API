"""Read directed IC-to-IC quotes without changing the source SQLite database."""
import math
import sqlite3
import unicodedata
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


class TollRatesError(RuntimeError):
    pass


@dataclass(frozen=True)
class TollQuote:
    toll_yen: int | None
    distance_km: float | None
    normal_fare: bool = False
    via_names: tuple[str, ...] = ()
    duration_min: float | None = None


@dataclass(frozen=True)
class LookupResult:
    quote: TollQuote | None
    reason: str


def _name(value: str) -> str:
    return "".join(unicodedata.normalize("NFKC", value).casefold().split())


def _key(value: str) -> str:
    value = _name(value)
    for suffix in ("インターチェンジ", "ジャンクション", "jct", "ic"):
        if value.endswith(suffix):
            return value[:-len(suffix)]
    return value


def _number(value, *, integer=False, positive=False):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value < 0 or (positive and value == 0)
            or (integer and int(value) != value)):
        return None
    return int(value) if integer else float(value)


def _consistent(values):
    unique = set(values)
    return unique.pop() if len(unique) == 1 and None not in unique else None


def _quote(rows, fare, allow_normal_fallback, time_unit) -> LookupResult:
    dated = []
    for row in rows:
        try:
            date = datetime.strptime(row["search_date"].replace("/", "-"), "%Y-%m-%d").date()
        except (ValueError, TypeError, AttributeError):
            return LookupResult(None, "invalid_date")
        dated.append((date, row))
    latest = max(date for date, _ in dated)
    tolls, distances, durations = [], [], []
    for date, row in dated:
        if date != latest:
            continue
        toll = row[fare]
        normal_fare = fare == "normal_toll"
        if toll is None and fare == "etc_toll" and allow_normal_fallback:
            toll = row["normal_toll"]
            normal_fare = True
        amount = _number(toll, integer=True)
        tolls.append((amount, normal_fare) if amount is not None else None)
        distances.append(_number(row["distance"], positive=True))
        duration = _number(row.get("time"), positive=True)
        durations.append(duration / 60 if duration is not None and time_unit == "seconds" else duration)
    toll = _consistent(tolls)
    distance = _consistent(distances)
    duration = _consistent(durations)
    if toll is None and distance is None and duration is None:
        return LookupResult(None, "invalid_or_conflicting_values")
    quote = TollQuote(toll[0] if toll else None, distance, toll[1] if toll else False,
                      duration_min=duration)
    complete = all(value is not None for value in (quote.toll_yen, distance, duration))
    return LookupResult(quote, "matched" if complete else "partial_match")


def registered_names(db_path: Path, names: list[str], *,
                     vehicle_type: str = "normal") -> set[str]:
    """Return requested names found at either endpoint for the selected vehicle."""
    if not names:
        return set()
    requested_keys = {_key(name) for name in names}
    found_keys = set()
    try:
        with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)) as conn:
            rows = conn.execute(
                "SELECT from_ic_jct_name FROM toll_rates WHERE vehicle_type = ? "
                "UNION SELECT to_ic_jct_name FROM toll_rates WHERE vehicle_type = ?",
                (vehicle_type, vehicle_type),
            )
            for (name,) in rows:
                if isinstance(name, str) and name and _key(name) in requested_keys:
                    found_keys.add(_key(name))
    except (sqlite3.Error, OSError, ValueError) as exc:
        raise TollRatesError("料金データベースのIC/JCT名を確認できません。") from exc
    return {name for name in names if _key(name) in found_keys}


def lookup_many(db_path: Path, pairs: list[tuple[str, str]], *,
                vehicle_type: str = "normal", fare: str = "etc_toll",
                allow_normal_fallback: bool = False,
                time_unit: str = "minutes") -> dict[tuple[str, str], LookupResult]:
    if fare not in {"etc_toll", "normal_toll"}:
        raise TollRatesError("料金区分の設定が不正です。")
    if time_unit not in {"minutes", "seconds"}:
        raise TollRatesError("所要時間の単位設定が不正です。")
    if not pairs:
        return {}
    grouped = defaultdict(list)
    node_names = defaultdict(set)
    outgoing = defaultdict(set)
    incoming = defaultdict(set)
    try:
        # mode=ro prevents creating a new empty DB when deployment paths are wrong.
        with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)) as conn:
            conn.row_factory = sqlite3.Row
            # Keep only endpoint aliases and rows that can participate in a
            # requested direct or two-segment lookup. Loading the entire table
            # caused a large per-request memory spike after the DB grew.
            aliases = defaultdict(set)
            endpoint_rows = conn.execute(
                "SELECT from_ic_jct_name AS name FROM toll_rates WHERE vehicle_type = ? "
                "UNION SELECT to_ic_jct_name AS name FROM toll_rates WHERE vehicle_type = ?",
                (vehicle_type, vehicle_type),
            )
            for endpoint in endpoint_rows:
                name = endpoint["name"]
                if isinstance(name, str) and name:
                    aliases[_key(name)].add(name)
            for key, names in aliases.items():
                node_names[key].update(names)

            start_keys = {_key(start) for start, _ in pairs}
            end_keys = {_key(end) for _, end in pairs}
            start_names = sorted({name for key in start_keys for name in aliases.get(key, ())})
            end_names = sorted({name for key in end_keys for name in aliases.get(key, ())})
            conditions, params = [], [vehicle_type]
            if start_names:
                conditions.append(
                    f"from_ic_jct_name IN ({','.join('?' for _ in start_names)})"
                )
                params.extend(start_names)
            if end_names:
                conditions.append(
                    f"to_ic_jct_name IN ({','.join('?' for _ in end_names)})"
                )
                params.extend(end_names)
            if not conditions:
                rows = ()
            else:
                rows = conn.execute(
                    "SELECT from_ic_jct_name, to_ic_jct_name, normal_toll, etc_toll, "
                    "distance, time, search_date FROM toll_rates WHERE vehicle_type = ? AND ("
                    + " OR ".join(conditions) + ")",
                    params,
                )
            for row in rows:
                a, b = row["from_ic_jct_name"], row["to_ic_jct_name"]
                if not isinstance(a, str) or not isinstance(b, str) or not a or not b:
                    continue
                key = (_key(a), _key(b))
                grouped[key].append(dict(row))
                node_names[key[0]].add(a)
                node_names[key[1]].add(b)
                outgoing[key[0]].add(key[1])
                incoming[key[1]].add(key[0])
    except (sqlite3.Error, OSError, ValueError) as exc:
        raise TollRatesError("料金データベースを読み込めません。配置先とテーブル構成を確認してください。") from exc

    cache = {}

    def direct(pair):
        if pair in cache:
            return cache[pair]
        rows = grouped.get((_key(pair[0]), _key(pair[1])), [])
        exact = [row for row in rows if
                 (_name(row["from_ic_jct_name"]), _name(row["to_ic_jct_name"]))
                 == (_name(pair[0]), _name(pair[1]))]
        if exact:
            rows = exact
        raw_pairs = {(_name(row["from_ic_jct_name"]), _name(row["to_ic_jct_name"])) for row in rows}
        if not rows:
            result = LookupResult(None, "not_found")
        elif len(raw_pairs) != 1:
            result = LookupResult(None, "ambiguous_names")
        else:
            result = _quote(rows, fare, allow_normal_fallback, time_unit)
        cache[pair] = result
        return result

    results = {}
    for pair in pairs:
        result = direct(pair)
        # A conflicting or invalid direct record is not silently bypassed.
        if result.reason == "not_found":
            start, end = _key(pair[0]), _key(pair[1])
            candidates = []
            if start != end:
                for middle in sorted(outgoing[start] & incoming[end] - {start, end}):
                    # Do not connect different ICs that collapse to the same name.
                    if len(node_names[middle]) != 1:
                        continue
                    name = next(iter(node_names[middle]))
                    first = direct((pair[0], name)).quote
                    second = direct((name, pair[1])).quote
                    if first is None or second is None:
                        continue
                    def summed(a, b):
                        return round(a + b, 6) if a is not None and b is not None else None
                    toll = summed(first.toll_yen, second.toll_yen)
                    distance = summed(first.distance_km, second.distance_km)
                    duration = summed(first.duration_min, second.duration_min)
                    if all(value is None for value in (toll, distance, duration)):
                        continue
                    candidates.append(TollQuote(
                        toll, distance, (first.normal_fare or second.normal_fare) if toll is not None else False,
                        (name,), duration,
                    ))
            if candidates:
                # Prefer the shortest recorded distance, then fare and name for ties.
                quote = min(candidates, key=lambda q: (
                    q.distance_km if q.distance_km is not None else math.inf,
                    q.toll_yen if q.toll_yen is not None else math.inf, q.via_names))
                result = LookupResult(quote, "aggregated_two_segments")
        results[pair] = result
    return results
