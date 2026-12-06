"""Read directed IC-to-IC quotes without changing the source SQLite database."""
import math
import sqlite3
import unicodedata
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from app.models.name_stats import NameStats
from app.services import ic_jct_names


class TollRatesError(RuntimeError):
    pass


@dataclass(frozen=True)
class TollQuote:
    toll_yen: int | None
    distance_km: float | None
    normal_fare: bool = False
    via_names: tuple[str, ...] = ()
    duration_min: float | None = None
    sources: tuple = ("DB", "DB", "DB")


@dataclass(frozen=True)
class LookupResult:
    quote: TollQuote | None
    reason: str


def _name(value: str) -> str:
    return "".join(unicodedata.normalize("NFKC", value).casefold().split())


def _alias_name(value: str) -> str:
    value = _name(value)
    # This DB uses a tariff-boundary label for the Tohoku side of Kawaguchi.
    # Keep other parentheses (road names, U-turn conditions) distinct.
    if value == _name("川口JCT(浦和本線)"):
        value = _name("川口JCT")
    return value


def _key(value: str) -> str:
    return ic_jct_names.tariff_key(value)


def _number(value, *, integer=False, positive=False):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value < 0 or (positive and value == 0)
            or (integer and int(value) != value)):
        return None
    return int(value) if integer else float(value)


def _consistent(values):
    unique = set(values)
    return unique.pop() if len(unique) == 1 and None not in unique else None


def _vehicle_type(value: str) -> str:
    # Accept the previous deployment's normal setting during migration.
    return "普通車" if value == "normal" else value


def _prepare_source(conn, route_no: int):
    if isinstance(route_no, bool) or not isinstance(route_no, int) or route_no < 1:
        raise TollRatesError("料金候補番号は1以上の整数で指定してください。")
    required = {"from_name", "to_name", "vehicle_type", "route_no", "normal_toll",
                "etc_toll", "distance_km", "normal_minutes", "searched_at"}
    columns = {row[1] for row in conn.execute("PRAGMA table_info(tolls)")}
    if not required <= columns:
        raise TollRatesError("tollsテーブルの必須列が不足しています: " +
                             ", ".join(sorted(required - columns)))
    # This connection-local view never modifies the read-only source database.
    conn.execute(f"CREATE TEMP VIEW selected_tolls AS SELECT * FROM tolls WHERE route_no={route_no}")


def _quote(rows, fare, allow_normal_fallback) -> LookupResult:
    dated = []
    for row in rows:
        try:
            stamp = datetime.fromisoformat(row["searched_at"].replace("/", "-"))
            if stamp.tzinfo is not None:
                stamp = stamp.astimezone(timezone.utc).replace(tzinfo=None)
        except (ValueError, TypeError, AttributeError):
            continue
        dated.append((stamp, row))
    latest = max((stamp for stamp, _ in dated), default=None)
    selected = [row for stamp, row in dated if stamp == latest]
    toll = _consistent([_number(row[fare], integer=True) for row in selected])
    distance = _consistent([_number(row["distance_km"], positive=True) for row in selected])
    duration = _consistent([_number(row["normal_minutes"], positive=True) for row in selected])
    normal_fare = fare == "normal_toll"
    if toll is None and fare == "etc_toll" and allow_normal_fallback:
        # A conflicting ETC fare is not permission to substitute a different fare.
        if selected and all(row["etc_toll"] is None for row in selected):
            normal = _consistent([_number(row["normal_toll"], integer=True) for row in selected])
            if normal is not None:
                toll, normal_fare = normal, True
    values = (toll, distance, duration)
    if all(value is None for value in values):
        return LookupResult(None, "invalid_or_conflicting_values")
    quote = TollQuote(toll, distance, normal_fare, duration_min=duration,
                      sources=tuple("DB" if value is not None else None for value in values))
    return LookupResult(quote, "matched" if all(v is not None for v in values) else "partial_match")


def registered_names(db_path: Path, names: list[str], *,
                     vehicle_type: str = "普通車", route_no: int = 1) -> set[str]:
    """Return requested names found at either endpoint for the selected vehicle."""
    if not names:
        return set()
    vehicle_type = _vehicle_type(vehicle_type)
    try:
        with closing(sqlite3.connect(db_path.resolve().as_uri()+"?mode=ro",uri=True,timeout=3)) as conn:
            index=ic_jct_names.NameIndex(conn,_key)
            requested = {name:index.resolve(name) for name in names}
    except (sqlite3.Error,OSError,ValueError,ic_jct_names.NameMasterError) as exc:
        raise TollRatesError("IC/JCT名称マスターを読み込めません。") from exc
    requested_keys = {_key(resolved or name) for name,(resolved,reason) in requested.items()
                      if reason not in {"ambiguous_alias","ambiguous_name","not_in_tariff"}}
    found_keys = set()
    try:
        with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)) as conn:
            _prepare_source(conn, route_no)
            rows = conn.execute(
                "SELECT from_name FROM selected_tolls WHERE vehicle_type = ? "
                "UNION SELECT to_name FROM selected_tolls WHERE vehicle_type = ?",
                (vehicle_type, vehicle_type),
            )
            for (name,) in rows:
                if isinstance(name, str) and name and _key(name) in requested_keys:
                    found_keys.add(_key(name))
    except (sqlite3.Error, OSError, ValueError) as exc:
        raise TollRatesError("料金データベースのIC/JCT名を確認できません。") from exc
    return {name for name,(resolved,reason) in requested.items()
            if reason not in {"ambiguous_alias","ambiguous_name","not_in_tariff"} and _key(resolved or name) in found_keys}


def _lookup_many(db_path: Path, pairs: list[tuple[str, str]], *,
                vehicle_type: str = "普通車", fare: str = "etc_toll",
                allow_normal_fallback: bool = False,
                route_no: int = 1,
                route_names: list[str] | None = None, excluded_names=None) -> dict[tuple[str, str], LookupResult]:
    if fare not in {"etc_toll", "normal_toll"}:
        raise TollRatesError("料金区分の設定が不正です。")
    if not pairs:
        return {}
    vehicle_type = _vehicle_type(vehicle_type)
    grouped = defaultdict(list)
    node_names = defaultdict(set)
    outgoing = defaultdict(set)
    incoming = defaultdict(set)
    route_keys = [_key(name) for name in route_names] if route_names is not None else None
    try:
        # mode=ro prevents creating a new empty DB when deployment paths are wrong.
        with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)) as conn:
            conn.row_factory = sqlite3.Row
            _prepare_source(conn, route_no)
            # Load only the route corridor, or the legacy two-segment endpoints.
            aliases = defaultdict(set)
            endpoint_rows = conn.execute(
                "SELECT from_name AS name FROM selected_tolls WHERE vehicle_type = ? "
                "UNION SELECT to_name AS name FROM selected_tolls WHERE vehicle_type = ?",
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
                    f"from_name IN ({','.join('?' for _ in start_names)})"
                )
                params.extend(start_names)
            if end_names:
                conditions.append(
                    f"to_name IN ({','.join('?' for _ in end_names)})"
                )
                params.extend(end_names)
            if route_keys is not None:
                corridor_keys = set(route_keys)
                corridor_names = sorted({name for key in corridor_keys for name in aliases.get(key, ())})

                def corridor_rows():
                    # Small batches also work with SQLite's older variable limits.
                    for offset in range(0, len(corridor_names), 400):
                        batch = corridor_names[offset:offset + 400]
                        selected = conn.execute(
                            "SELECT from_name, to_name, normal_toll, etc_toll, "
                            "distance_km, normal_minutes, searched_at FROM selected_tolls WHERE vehicle_type = ? "
                            f"AND from_name IN ({','.join('?' for _ in batch)})",
                            [vehicle_type, *batch],
                        )
                        for row in selected:
                            if isinstance(row["to_name"], str) and _key(row["to_name"]) in corridor_keys:
                                yield row

                rows = corridor_rows()
            elif not conditions:
                rows = ()
            else:
                rows = conn.execute(
                    "SELECT from_name, to_name, normal_toll, etc_toll, "
                    "distance_km, normal_minutes, searched_at FROM selected_tolls WHERE vehicle_type = ? AND ("
                    + " OR ".join(conditions) + ")",
                    params,
                )
            for row in rows:
                a, b = row["from_name"], row["to_name"]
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
                 (_name(row["from_name"]), _name(row["to_name"]))
                 == (_name(pair[0]), _name(pair[1]))]
        if exact:
            rows = exact
        raw_pairs = {(_alias_name(row["from_name"]), _alias_name(row["to_name"])) for row in rows}
        if not rows:
            result = LookupResult(None, "not_found")
        elif len(raw_pairs) != 1:
            result = LookupResult(None, "ambiguous_names")
        else:
            result = _quote(rows, fare, allow_normal_fallback)
        cache[pair] = result
        return result

    def summed(a, b):
        return round(a + b, 6) if a is not None and b is not None else None

    def rank(quote):
        # Prefer known fares, then more DB fields, then fewer tariff segments.
        return (quote.toll_yen is None,
                sum(v is None for v in (quote.toll_yen, quote.distance_km, quote.duration_min)),
                len(quote.via_names),
                quote.distance_km if quote.distance_km is not None else math.inf,
                quote.toll_yen if quote.toll_yen is not None else math.inf,
                quote.via_names)

    route_positions = {_name(name): i for i, name in enumerate(route_names or [])}
    key_positions = defaultdict(list)
    for i, key in enumerate(route_keys or []):
        key_positions[key].append(i)

    def route_position(name):
        if _name(name) in route_positions:
            return route_positions[_name(name)]
        positions = key_positions.get(_key(name), ())
        return positions[0] if len(positions) == 1 else None
    route_cache = {}

    def route_connections(start_index):
        if start_index in route_cache:
            return route_cache[start_index]
        states = {start_index: {7: TollQuote(0, 0, duration_min=0)}}
        for end_index in range(start_index + 1, len(route_names)):
            candidates = {}
            for middle_index, variants in list(states.items()):
                if middle_index >= end_index:
                    continue
                middle_name = route_names[middle_index]
                if _key(middle_name) == _key(route_names[end_index]):
                    continue
                # Joining tariff segments at ordinary ICs can charge entry fees twice.
                if middle_index != start_index and not (
                    "jct" in _name(middle_name) or "ジャンクション" in middle_name
                ):
                    continue
                edge = direct((middle_name, route_names[end_index])).quote
                if edge is None:
                    continue
                for previous in variants.values():
                    quote = TollQuote(
                        summed(previous.toll_yen, edge.toll_yen),
                        summed(previous.distance_km, edge.distance_km),
                        previous.normal_fare or edge.normal_fare,
                        previous.via_names + ((middle_name,) if middle_index != start_index else ()),
                        summed(previous.duration_min, edge.duration_min),
                        sources=tuple("DB" if previous.sources[i] == edge.sources[i] == "DB" else None
                                      for i in range(3)),
                    )
                    mask = sum(1 << i for i, v in enumerate(
                        (quote.toll_yen, quote.distance_km, quote.duration_min)) if v is not None)
                    if mask and (mask not in candidates or rank(quote) < rank(candidates[mask])):
                        candidates[mask] = quote
            if candidates:
                states[end_index] = candidates
        route_cache[start_index] = states
        return states

    results = {}
    for pair in pairs:
        result = direct(pair)
        # A conflicting or invalid direct record is not silently bypassed.
        needs_segments = result.reason == "not_found" or (result.quote is not None and any(
            source != "DB" for source in result.quote.sources))
        if needs_segments and route_names is not None:
            start = route_position(pair[0])
            end = route_position(pair[1])
            if start is not None and end is not None and start < end:
                candidates = route_connections(start).get(end, {}).values()
                if candidates:
                    quote = min(candidates, key=rank)
                    if quote.via_names:
                        if result.quote is not None:
                            direct_quote = result.quote
                            fields = ("toll_yen", "distance_km", "duration_min")
                            use_segment = [getattr(quote, field) is not None and (
                                getattr(direct_quote, field) is None or
                                (direct_quote.sources[i] != "DB" and quote.sources[i] == "DB"))
                                for i, field in enumerate(fields)]
                            values = [getattr(quote if use_segment[i] else direct_quote, field)
                                      for i, field in enumerate(fields)]
                            quote = TollQuote(values[0], values[1],
                                quote.normal_fare if use_segment[0] else direct_quote.normal_fare,
                                quote.via_names if any(use_segment) else direct_quote.via_names,
                                values[2], sources=tuple(
                                    quote.sources[i] if use_segment[i] else direct_quote.sources[i]
                                    for i in range(3)))
                        result = LookupResult(quote, "aggregated_route_segments")
        elif result.reason == "not_found":
            start, end = _key(pair[0]), _key(pair[1])
            candidates = []
            if start != end:
                for middle in sorted(outgoing[start] & incoming[end] - {start, end}):
                    # Do not connect different ICs that collapse to the same name.
                    if len(node_names[middle]) != 1:
                        continue
                    name = next(iter(node_names[middle]))
                    if name in (excluded_names or set()):
                        continue
                    first = direct((pair[0], name)).quote
                    second = direct((name, pair[1])).quote
                    if first is None or second is None:
                        continue
                    toll = summed(first.toll_yen, second.toll_yen)
                    distance = summed(first.distance_km, second.distance_km)
                    duration = summed(first.duration_min, second.duration_min)
                    if all(value is None for value in (toll, distance, duration)):
                        continue
                    candidates.append(TollQuote(
                        toll, distance, (first.normal_fare or second.normal_fare) if toll is not None else False,
                        (name,), duration,
                        sources=tuple("DB" if first.sources[i] == second.sources[i] == "DB" else None for i in range(3)),
                    ))
            if candidates:
                # Prefer the shortest recorded distance, then fare and name for ties.
                quote = min(candidates, key=lambda q: (
                    q.distance_km if q.distance_km is not None else math.inf,
                    q.toll_yen if q.toll_yen is not None else math.inf, q.via_names))
                result = LookupResult(quote, "aggregated_two_segments")
        results[pair] = result
    return results


def lookup_many(db_path: Path, pairs: list[tuple[str,str]], *,
                vehicle_type="普通車", fare="etc_toll", allow_normal_fallback=False,
                route_no=1, route_names=None):
    if not pairs:
        return {}
    try:
        with closing(sqlite3.connect(db_path.resolve().as_uri()+"?mode=ro",uri=True,timeout=3)) as conn:
            _prepare_source(conn,route_no)
            index=ic_jct_names.NameIndex(conn,_key)
            def canonical(name):
                resolved,_=index.resolve(name)
                return resolved if resolved is not None else name
            mapped=[(canonical(a),canonical(b)) for a,b in pairs]
            mapped_route=[canonical(n) for n in route_names if n not in index.excluded_names] if route_names is not None else None
            # Never select a fare if the master explicitly maps an alias ambiguously.
            ambiguous={name for pair in pairs for name in pair
                       if index.resolve(name)[1] in {"ambiguous_alias","ambiguous_name","not_in_tariff"}}
    except (sqlite3.Error,OSError,ValueError,ic_jct_names.NameMasterError) as exc:
        raise TollRatesError("IC/JCT名称マスターまたは料金DBを読み込めません。") from exc
    results=_lookup_many(db_path,mapped,vehicle_type=vehicle_type,fare=fare,
                         allow_normal_fallback=allow_normal_fallback,route_no=route_no,
                         route_names=mapped_route,excluded_names=index.excluded_names)
    return {pair: LookupResult(None,"not_in_tariff") if any(n in index.excluded_names for n in pair)
            else LookupResult(None,"ambiguous_names") if any(n in ambiguous for n in pair)
            else results[resolved] for pair,resolved in zip(pairs,mapped)}


def record_route_names(db_path: Path, observations) -> NameStats:
    try:
        with closing(sqlite3.connect(db_path.resolve().as_uri()+"?mode=rw",uri=True,timeout=3)) as conn:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("BEGIN IMMEDIATE")
            try:
                stats: NameStats =ic_jct_names.observe(conn,observations,_key)
                conn.commit()
                return stats
            except BaseException:
                conn.rollback()
                raise
    except (sqlite3.Error,OSError,ValueError,ic_jct_names.NameMasterError) as exc:
        raise TollRatesError("不足IC/JCT名を保存できません。名称マスターの作成・DB書込権限を確認してください。") from exc
