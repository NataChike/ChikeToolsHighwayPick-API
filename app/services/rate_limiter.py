"""
シンプルなインメモリのレート制限。

/api/route はGoogle・HERE合わせて数十回のAPIリクエストを発生させるため、
連打や誤操作による無駄な課金を防ぐ目的で、同一クライアント(IPアドレス単位)
からのリクエスト回数を一定時間内に制限する。

個人利用規模を想定した簡易実装のため、プロセス再起動でリセットされる・
複数プロセス/サーバー間で共有されない、という制約がある
(本格的な複数ユーザー向け運用にはRedis等を使ったレート制限に置き換えること)。
"""
import time
from collections import defaultdict

from fastapi import HTTPException, Request

from app.config import settings

# {client_key: [リクエスト時刻(unix time), ...]}
_request_log: dict[str, list[float]] = defaultdict(list)


def check_rate_limit(request: Request) -> None:
    """
    レート制限を超えていたら429エラーを送出する。FastAPIのDependsとして使う。
    """
    client_key = request.client.host if request.client else "unknown"
    now = time.time()
    window_start = now - settings.rate_limit_window_seconds

    history = _request_log[client_key]
    # 直近のウィンドウ外の記録は捨てる
    while history and history[0] < window_start:
        history.pop(0)

    if len(history) >= settings.rate_limit_max_requests:
        retry_after_s = int(history[0] + settings.rate_limit_window_seconds - now) + 1
        raise HTTPException(
            status_code=429,
            detail=(
                f"検索回数の上限({settings.rate_limit_max_requests}回/"
                f"{settings.rate_limit_window_seconds // 60}分)に達しました。"
                f"しばらく待ってから再度お試しください(あと約{retry_after_s}秒)。"
            ),
        )

    history.append(now)
