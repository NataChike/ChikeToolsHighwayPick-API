"""
環境変数から設定を読み込む。
GOOGLE_MAPS_API_KEY: Geocoding API・Routes APIを有効化したGoogle CloudプロジェクトのAPIキー。
HERE_API_KEY: HERE Developer Portal (https://developer.here.com/) で発行したAPIキー
            (通行料金の取得に使用)。
"""
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field
from typing import Literal


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    google_maps_api_key: str = ""
    here_api_key: str = ""
    here_cache_enabled: bool = True
    here_cache_db_path: str = "data/here_route_cache.db"
    here_cache_ttl_seconds: int = Field(default=3600, gt=0)
    here_cache_negative_ttl_seconds: int = Field(default=300, ge=0)
    abr_geocoder_url: str = "http://127.0.0.1:3000"
    nominatim_url: str = "http://127.0.0.1:8090"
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
