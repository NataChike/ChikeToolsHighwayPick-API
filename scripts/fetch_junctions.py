"""
事前データ取得スクリプト。

日本全国の高速道路IC/JCT(motorway_junction)をOverpass APIから1回だけ取得し、
backend/data/motorway_junctions_japan.json に保存する。

以後、アプリ実行時はこのローカルファイルのみを参照するため、Overpass APIへの
アクセスはこのスクリプトを実行するときだけになる(406/レート制限の影響を受けない)。

使い方:
    cd backend
    python -m scripts.fetch_junctions

データが古くなった(新しいICが開通した等)場合は、再実行すれば上書きされる。
"""
import asyncio
import json
import sys
from pathlib import Path

import httpx

# backend/ をパスに通してapp.configをインポートできるようにする
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.config import settings  # noqa: E402

HEADERS = {
    "User-Agent": "highway-route-app/0.1 (personal project; contact: none)",
    "Accept": "application/json",
}

# 日本全国を対象に、ISO国コードで絞り込む(bboxより確実で漏れが少ない)
QUERY = """
[out:json][timeout:180];
area["ISO3166-1"="JP"][admin_level=2]->.jp;
node(area.jp)["highway"="motorway_junction"];
out body;
"""


async def fetch_all_junctions() -> list[dict]:
    urls = [settings.overpass_api_url, *settings.overpass_mirror_urls]
    last_error: Exception | None = None

    async with httpx.AsyncClient(timeout=200) as client:
        for url in urls:
            print(f"[fetch_junctions] 問い合わせ中: {url}")
            try:
                resp = await client.post(url, data={"data": QUERY}, headers=HEADERS)
                resp.raise_for_status()
                data = resp.json()
                elements = data.get("elements", [])
                print(f"[fetch_junctions] {len(elements)}件 取得成功: {url}")
                return elements
            except (httpx.HTTPStatusError, httpx.TransportError) as e:
                print(f"[fetch_junctions] 失敗 ({url}): {e}")
                last_error = e
                continue

    raise RuntimeError(f"すべてのOverpassエンドポイントで取得に失敗しました: {last_error}")


def _display_name(tags: dict) -> str | None:
    return tags.get("name") or tags.get("name:ja") or tags.get("ref")


def normalize(elements: list[dict]) -> list[dict]:
    result = []
    seen = set()
    for el in elements:
        tags = el.get("tags", {})
        name = _display_name(tags)
        if not name:
            continue
        key = (name, round(el["lat"], 5), round(el["lon"], 5))
        if key in seen:
            continue
        seen.add(key)
        result.append({"name": name, "lat": el["lat"], "lng": el["lon"]})
    return result


async def main():
    elements = await fetch_all_junctions()
    junctions = normalize(elements)

    out_path = Path(__file__).resolve().parent.parent / settings.junctions_data_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(junctions, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"[fetch_junctions] {len(junctions)}件のIC/JCTを {out_path} に保存しました")


if __name__ == "__main__":
    asyncio.run(main())
