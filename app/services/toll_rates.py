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
    toll_yen: int
    distance_km: float
    normal_fare: bool = False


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


def _quote(rows, fare, allow_normal_fallback) -> LookupResult:
    dated = []
    for row in rows:
        try:
            date = datetime.strptime(row["search_date"].replace("/", "-"), "%Y-%m-%d").date()
        except (ValueError, TypeError, AttributeError):
            return LookupResult(None, "invalid_date")
        dated.append((date, row))
    latest = max(date for date, _ in dated)
    quotes = set()
    for date, row in dated:
        if date != latest:
            continue
        toll = row[fare]
        normal_fare = fare == "normal_toll"
        if toll is None and fare == "etc_toll" and allow_normal_fallback:
            toll = row["normal_toll"]
            normal_fare = True
        distance = row["distance"]
        if (not isinstance(toll, (int, float)) or not math.isfinite(toll)
                or toll < 0 or int(toll) != toll
                or not isinstance(distance, (int, float)) or not math.isfinite(distance)
                or distance <= 0):
            return LookupResult(None, "invalid_or_missing_value")
        quotes.add(TollQuote(int(toll), float(distance), normal_fare))
    if len(quotes) != 1:
        return LookupResult(None, "conflicting_quotes")
    return LookupResult(quotes.pop(), "matched")


def lookup_many(db_path: Path, pairs: list[tuple[str, str]], *,
                vehicle_type: str = "normal", fare: str = "etc_toll",
                allow_normal_fallback: bool = False) -> dict[tuple[str, str], LookupResult]:
    if fare not in {"etc_toll", "normal_toll"}:
        raise TollRatesError("料金区分の設定が不正です。")
    wanted = {(_key(a), _key(b)) for a, b in pairs}
    grouped = defaultdict(list)
    try:
        # mode=ro prevents creating a new empty DB when deployment paths are wrong.
        with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT from_ic_jct_name, to_ic_jct_name, normal_toll, etc_toll, "
                "distance, search_date FROM toll_rates WHERE vehicle_type = ?",
                (vehicle_type,),
            )
            for row in rows:
                a, b = row["from_ic_jct_name"], row["to_ic_jct_name"]
                if not isinstance(a, str) or not isinstance(b, str) or not a or not b:
                    continue
                key = (_key(a), _key(b))
                if key in wanted:
                    grouped[key].append(dict(row))
    except (sqlite3.Error, OSError, ValueError) as exc:
        raise TollRatesError("料金データベースを読み込めません。配置先とテーブル構成を確認してください。") from exc

    results = {}
    for pair in pairs:
        rows = grouped.get((_key(pair[0]), _key(pair[1])), [])
        exact = [row for row in rows if
                 (_name(row["from_ic_jct_name"]), _name(row["to_ic_jct_name"]))
                 == (_name(pair[0]), _name(pair[1]))]
        if exact:
            rows = exact
        raw_pairs = {(_name(row["from_ic_jct_name"]), _name(row["to_ic_jct_name"])) for row in rows}
        if not rows:
            results[pair] = LookupResult(None, "not_found")
        elif len(raw_pairs) != 1:
            results[pair] = LookupResult(None, "ambiguous_names")
        else:
            results[pair] = _quote(rows, fare, allow_normal_fallback)
    return results
