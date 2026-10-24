"""
環境変数から設定を読み込む。
GOOGLE_MAPS_API_KEY: Geocoding API・Routes APIを有効化したGoogle CloudプロジェクトのAPIキー。
OSRM_SURFACE_URL / OSRM_HIGHWAY_URL: 異なるプロファイルの自前OSRM。
HERE_API_KEYは旧設定との互換用。本実装の経路計算では使用しない。
"""
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field
from typing import Literal


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    google_maps_api_key: str = ""
    here_api_key: str = ""
    abr_geocoder_url: str = "http://127.0.0.1:3000"
    nominatim_url: str = "http://127.0.0.1:8090"
    # These are distinct self-hosted graphs, built with surface.lua / highway.lua.
    osrm_surface_url: str = "http://127.0.0.1:5000"
    osrm_highway_url: str = "http://127.0.0.1:5001"
    osrm_timeout_seconds: float = Field(default=180, gt=0, le=600)
    osrm_concurrency: int = Field(default=1, ge=1, le=8)
    osrm_max_pending_requests: int = Field(default=2, ge=1, le=32)
    osrm_queue_timeout_seconds: float = Field(default=5, gt=0, le=60)
    osrm_calculation_timeout_seconds: float = Field(default=300, gt=0, le=1800)
    osrm_access_points_path: str = "data/osrm_access_points.json"
    osrm_access_match_radius_m: float = Field(default=3000, gt=0, le=20000)
    osrm_endpoint_radius_m: float = Field(default=2, gt=0, le=50)
    osrm_station_radius_m: float = Field(default=200, gt=0, le=1000)
    osrm_connection_gap_m: float = Field(default=3, gt=0, le=50)
    osrm_corridor_radius_m: float = Field(default=1500, gt=0, le=10000)
    # No fallback to a single HERE/OSM IC centroid: it may be on the wrong road.
    osrm_max_endpoint_combinations: int = Field(default=256, ge=1, le=4096)
    osrm_table_enabled: bool = True
    osrm_table_batch_size: int = Field(default=24, ge=1, le=40)
    osrm_runtime_db_path: str = "data/osrm_runtime.sqlite3"
    # Change whenever either graph/profile/OSRM version changes. Empty disables cache.
    osrm_data_version: str = ""
    osrm_cache_ttl_seconds: int = Field(default=604800, ge=1, le=2592000)
    osrm_cache_max_bytes: int = Field(default=67108864, ge=1048576, le=536870912)
    osrm_cache_max_entries: int = Field(default=2000, ge=1, le=100000)
    geocoding_local_timeout_seconds: float = Field(default=3.0, gt=0, le=10)
    abr_min_score: float = Field(default=1.0, ge=0, le=1)
    toll_rates_db_path: str = "data/tolls.db"
    toll_rates_vehicle_type: str = "normal"
    toll_rates_fare: Literal["etc_toll", "normal_toll"] = "etc_toll"
    toll_rates_allow_normal_fallback: bool = True
    toll_rates_time_unit: Literal["minutes", "seconds"] = "minutes"
    # HERE Routes APIへの同時リクエスト数の上限(IC間の組み合わせ数分リクエストするため)
    here_toll_concurrency: int = Field(default=10, gt=0)
    # 事前取得したIC/JCTデータ(JSON、Overpassベースの単一座標)のパス。
    # 本線上に正確に乗っている座標のため、ルート上の位置判定・並び順の決定に使う。
    junctions_data_path: str = "data/motorway_junctions_japan.json"
    # scripts/fetch_junctions.py がIC/JCTデータを取得するOverpass APIのエンドポイント。
    # 406/429/タイムアウト時は overpass_mirror_urls に自動フォールバックする。
    overpass_api_url: str = "https://overpass-api.de/api/interpreter"
    overpass_mirror_urls: list[str] = [
        "https://overpass.kumi.systems/api/interpreter",
        "https://overpass.private.coffee/api/interpreter",
    ]
    # HERE Routing API向けの高精度entrance/exit座標データ(JSON)のパス。
    # 名前でマッチングし、料金・一般道区間の計算にのみ使う
    # (HERE側の座標は本線から数百m離れていることがあり、そのままではルート上の
    # 位置判定に使えないことが動作確認で分かったため、用途を分離している)。
    here_ic_coordinates_path: str = "data/here_ic_coordinates.json"
    # 経路とICの紐付け判定に使う許容距離(メートル)
    junction_match_radius_m: float = 80.0
    # Legacy settings retained for deployment compatibility; no thinning is applied.
    max_interchanges: int = 20
    min_interchange_spacing_km: float = 10.0
    frontend_origin: str = "http://localhost:5173"
    # レート制限: 同一IPからの/api/routeリクエストを一定時間内に一定回数までに制限する
    # (無駄なAPI課金・連打を防ぐため。個人利用を想定した緩めの制限)
    rate_limit_max_requests: int = 20
    rate_limit_window_seconds: int = 600  # 10分間


settings = Settings()
