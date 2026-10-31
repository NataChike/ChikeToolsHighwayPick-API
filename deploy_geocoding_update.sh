#!/usr/bin/env bash
# Geocoding-only update: does not replace databases or OSRM catalogues/graphs.
set -Eeuo pipefail
package=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
api_root=${1:-"$HOME/ChikeToolsHighwayPick-API"}
api_root=$(cd -- "$api_root" && pwd)
service=fastapi-chiketools-highway-pick-api.service
[[ "$package" != "$api_root" ]] || { echo '別フォルダーへ展開して実行してください。' >&2; exit 1; }
test -f "$api_root/.env"
test -x "$api_root/venv/bin/python"
# Fail before stopping the live service if Nominatim does not return station matches.
(
  cd "$package"
  API_ENV_PATH="$api_root/.env" "$api_root/venv/bin/python" <<'PY_CHECK'
import os, asyncio
from dotenv import dotenv_values
for k,v in dotenv_values(os.environ['API_ENV_PATH']).items():
    if v is not None: os.environ.setdefault(k,v)
from scripts.check_geocoding_fallback import check
asyncio.run(check(['東京駅','宇都宮駅']))
PY_CHECK
)
sudo -v
backup="$HOME/highway-pick-backups/geocoding-$(date +%Y%m%d-%H%M%S)-$$"
mkdir -p "$backup"
sudo systemctl stop "$service"
files=(app/config.py app/services/geocoding.py app/services/route_service.py .env)
if ! tar -czf "$backup/before.tar.gz" -C "$api_root" "${files[@]}"; then
  sudo systemctl start "$service"; exit 1
fi
rollback() {
  trap - ERR INT TERM
  set +e
  sudo systemctl stop "$service"
  tar -xzf "$backup/before.tar.gz" -C "$api_root"
  sudo systemctl start "$service"
  echo "反映失敗。復元しました。状態を確認してください。バックアップ: $backup" >&2
  exit 1
}
trap rollback ERR INT TERM
for file in app/config.py app/services/geocoding.py app/services/route_service.py; do
  cp "$package/$file" "$api_root/$file"
done
cp "$package/scripts/check_geocoding_fallback.py" "$api_root/scripts/check_geocoding_fallback.py"
cd "$api_root"
venv/bin/python <<'PY'
from pathlib import Path
from dotenv import dotenv_values
p=Path('.env');text=p.read_text();values=dotenv_values(p)
if not values.get('NOMINATIM_URL','').strip():
    # Append a usable default; dotenv uses the last assignment.
    text=text.rstrip('\n')+'\nNOMINATIM_URL=http://127.0.0.1:8090\n'
tmp=p.with_name('.env.geocoding-new');tmp.write_text(text)
tmp.chmod(p.stat().st_mode & 0o777);tmp.replace(p)
PY
venv/bin/python -c 'from main import app; print("API import: OK")'
venv/bin/python -m scripts.check_geocoding_fallback
sudo systemctl start "$service"
ready=false
for attempt in {1..30}; do
  if curl -fsS --max-time 2 http://127.0.0.1:8084/health > /dev/null; then ready=true; break; fi
  sleep 1
done
[[ "$ready" == true ]]
trap - ERR INT TERM
echo "住所検索APIの反映完了。バックアップ: $backup"
echo '画面側ではdetailの本文を表示する修正が別途必要です。'
