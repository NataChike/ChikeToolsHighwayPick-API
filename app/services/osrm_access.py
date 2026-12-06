"""Country-wide directed access catalogue, resolved by name AND route location."""
import json
import re
from functools import lru_cache
from pathlib import Path

from app.config import settings
from app.services.osrm_routes import Endpoint, OsrmError, coordinates, gap_m
from app.services.access_names import access_key as _key

BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _bearing(value):
    if value is None:
        return None
    if (not isinstance(value,list) or len(value)!=2
            or any(isinstance(v,bool) or not isinstance(v,int) for v in value)
            or not 0 <= value[0] <= 360 or not 0 <= value[1] <= 180):
        raise ValueError("invalid bearing")
    return tuple(value)


@lru_cache(maxsize=4)
def _load(path):
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        if isinstance(raw,dict):
            if raw.get("schema_version") != 2 or raw.get("scope") not in {"national","regional"}:
                raise ValueError("catalogue not generated")
            rows, junctions = raw["interchanges"],raw["junctions"]
            if not isinstance(rows,list) or not rows or not isinstance(junctions,list):
                raise ValueError("empty catalogue")
        elif isinstance(raw,list):
            # Explicit custom legacy catalogues remain supported; the distributed
            # default is a not-generated marker, never a hidden two-IC whitelist.
            rows,junctions = raw,[]
        else:
            raise ValueError("expected catalogue")
        result = {}
        for row in rows:
            if not isinstance(row["name"],str) or not row["name"].strip():
                raise ValueError("missing name")
            value = {}
            for field in ("entrances","exits"):
                endpoints,ids,signatures = [],set(),set()
                for item in row.get(field,[]):
                    lat,lng = coordinates(item["lat"],item["lng"])
                    identity = str(item["id"])
                    if not identity or identity in ids:
                        raise ValueError("duplicate endpoint id")
                    ids.add(identity)
                    sb, hb = _bearing(item.get("surface_bearing")), _bearing(item.get("highway_bearing"))
                    signature = (lat,lng,sb,hb)
                    if signature not in signatures:
                        endpoints.append(Endpoint(identity,lat,lng,sb,hb))
                        signatures.add(signature)
                value[field] = tuple(endpoints)
            anchors = tuple(coordinates(p["lat"],p["lng"]) for p in row.get("anchors",[]))
            if not anchors:
                anchors = tuple(p.coordinates for p in (*value["entrances"],*value["exits"]))
            if not anchors:
                continue
            value["anchors"] = anchors
            aliases = row.get("aliases",[])
            if not isinstance(aliases,list) or any(not isinstance(a,str) for a in aliases):
                raise ValueError("invalid aliases")
            for name in {row["name"],*aliases}:
                records = result.setdefault(_key(name),[])
                if value not in records:
                    records.append(value)
        return dict(registry=result,junctions=junctions)
    except (OSError,ValueError,TypeError,KeyError,AttributeError) as exc:
        raise OsrmError(
            "全国OSRM接続点データが未生成または不正です。全国PBFからbuild_osrm_access_pointsを実行し、生成JSONを配置してください。",
            reason="access_data",status_code=503) from exc


def catalogue_data():
    path = str((BACKEND_ROOT/settings.osrm_access_points_path).resolve())
    return _load(path)


def catalogue_junctions():
    return catalogue_data()["junctions"]

# ========================================
# IC一覧の名前を基に接続点を取得
# ========================================
def resolve_interchange(name, *, anchor=None):
    registry = catalogue_data()["registry"]
    records = []
    # IC名の整理　例）東京IC;東京インターチェンジ→東京IC, 東京インターチェンジ
    for candidate in [name, *re.split(r"[;；]", name)]:
        # 整理されたIC名をKeyとし、レジストリを検索
        for record in registry.get(_key(candidate), []):
            # レジストリからヒットしたレコードを追加（重複排除しながら）
            if not any(record is prior for prior in records):
                records.append(record)

    # 名前に対応するICが接続点データになかった場合は、空の接続点と理由を返す。
    empty = {"entrances": (), "exits": ()}
    if not records:
        return empty, "name_not_found"
    if anchor is None:
        if len(records) != 1:
            return empty, "ambiguous_name"
        chosen = records[0]
    else:
        ranked = sorted((min(gap_m(anchor, p) for p in r["anchors"]), i, r)
                        for i, r in enumerate(records))
        if ranked[0][0] > settings.osrm_access_match_radius_m:
            return empty, "outside_match_radius"
        if len(ranked) > 1 and ranked[1][0] - ranked[0][0] < 100:
            return empty, "ambiguous_location"
        chosen = ranked[0][2]
    return {field: chosen[field] for field in ("entrances", "exits")}, None

# ========================================
# IC一覧の名前を基に接続点を取得
# ========================================
def for_interchange(name, *, anchor=None):
    return resolve_interchange(name, anchor=anchor)[0]
