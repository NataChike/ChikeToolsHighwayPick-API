#!/usr/bin/env bash
# Run on ChikeProd-01, from a separately extracted release directory.
set -Eeuo pipefail
package=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
api_root=${1:-"$HOME/ChikeToolsHighwayPick-API"}
api_root=$(cd -- "$api_root" && pwd)
service=fastapi-chiketools-highway-pick-api.service
if [[ "$package" == "$api_root" ]]; then
  echo '更新パッケージは本番APIとは別のディレクトリへ展開してください。' >&2; exit 1
fi
for file in app/config.py main.py scripts/validate_toll_db.py data/highway_pick.db; do
  test -s "$package/$file" || { echo "パッケージに不足: $file" >&2; exit 1; }
done
test -f "$api_root/.env"
test -x "$api_root/venv/bin/python"
# Validate the supplied DB/code before stopping production. Do not load its .env.
(cd "$package" && env TOLL_RATES_DB_PATH="$package/data/highway_pick.db" \
  TOLL_RATES_VEHICLE_TYPE=普通車 TOLL_RATES_ROUTE_NO=1 \
  "$api_root/venv/bin/python" -m scripts.validate_toll_db)
# Preflight the new backends before stopping the old API.
# The operator supplies an actual address covered by their ABR installation.
: "${ABR_TEST_ADDRESS:?番地を含む検証住所をABR_TEST_ADDRESSに設定してください。}"
(
  cd "$package"
  API_ENV_PATH="$api_root/.env" "$api_root/venv/bin/python" - "$ABR_TEST_ADDRESS" <<'PY_CHECK'
import asyncio, os, sys
from dotenv import dotenv_values
# Keep the host's ABR/OSRM URLs. Settings have not been imported yet.
for key,value in dotenv_values(os.environ['API_ENV_PATH']).items():
    if value is not None: os.environ.setdefault(key,value)
from scripts.check_route_backends import check
asyncio.run(check(sys.argv[1]))
PY_CHECK
)
sudo -v
backup="$HOME/highway-pick-backups/tolls-refactor-$(date +%Y%m%d-%H%M%S)-$$"
mkdir -p "$backup"
sudo systemctl stop "$service"
# Copy all API data while the API is stopped, including local maintenance state.
if ! tar -czf "$backup/api-before.tar.gz" -C "$api_root" app scripts data main.py requirements.txt .env; then
  sudo systemctl start "$service"; echo 'バックアップに失敗したため中止しました。' >&2; exit 1
fi
rollback() {
  trap - ERR INT TERM
  set +e
  echo "反映失敗。復元します: $backup" >&2
  sudo systemctl stop "$service"
  rm -rf -- "$api_root/app" "$api_root/scripts"
  tar -xzf "$backup/api-before.tar.gz" -C "$api_root"
  sudo systemctl start "$service"
  echo '復元後の状態を systemctl status で確認してください。' >&2
  exit 1
}
trap rollback ERR INT TERM
# Copy code only; retain this host's access catalogue, OSRM cache and issue records.
cp -a "$package/app/." "$api_root/app/"
cp -a "$package/scripts/." "$api_root/scripts/"
cp "$package/main.py" "$api_root/main.py"
# Any previous highway_pick.db was captured in the backup, together with WAL files.
rm -f -- "$api_root/data/highway_pick.db-wal" "$api_root/data/highway_pick.db-shm"
install -m 644 "$package/data/highway_pick.db" "$api_root/data/highway_pick.db.new"
mv "$api_root/data/highway_pick.db.new" "$api_root/data/highway_pick.db"
cd "$api_root"
venv/bin/python <<'PY'
from pathlib import Path
import re
p=Path('.env'); text=p.read_text()
updates={'TOLL_RATES_DB_PATH':'data/highway_pick.db','TOLL_RATES_VEHICLE_TYPE':'普通車',
         'TOLL_RATES_ROUTE_NO':'1'}
# Respect an existing reference/ABR URL; otherwise use the local service defaults.
for key,default in [('ABR_GEOCODER_URL','http://127.0.0.1:3000'),
                    ('OSRM_REFERENCE_URL','http://127.0.0.1:5002'),
                    ('NOMINATIM_URL','http://127.0.0.1:8090')]:
    if not re.search(rf'^\s*(?:export\s+)?{key}\s*=', text, re.M): updates[key]=default
for k,v in updates.items():
    pattern=rf'^\s*(?:export\s+)?{re.escape(k)}\s*=.*$'
    if re.search(pattern,text,re.M): text=re.sub(pattern,f'{k}={v}',text,flags=re.M)
    else: text=text.rstrip('\n')+f'\n{k}={v}\n'
# Remove obsolete credentials/settings without printing secrets.
text=re.sub(r'^\s*(?:export\s+)?(?:HERE_[A-Z0-9_]+|GOOGLE_MAPS_API_KEY|TOLL_RATES_TIME_UNIT)\s*=.*(?:\n|$)', '',text,flags=re.M)
tmp=p.with_name('.env.tolls-new'); tmp.write_text(text); tmp.chmod(p.stat().st_mode & 0o777); tmp.replace(p)
PY
# Remove only known retired modules. Current runtime data and catalogues remain.
rm -f app/services/here_routes.py app/services/here_cache.py app/services/toll_store.py scripts/migrate_here_columns.py app/services/google_routes.py app/services/polyline_utils.py
venv/bin/python -m scripts.validate_toll_db
venv/bin/python -c 'from main import app; print("API import: OK")'
sudo systemctl start "$service"
ready=false
for attempt in {1..30}; do
  if curl -fsS --max-time 2 http://127.0.0.1:8084/health > /dev/null; then ready=true; break; fi
  sleep 1
done
[[ "$ready" == true ]]
# Retired databases are retained in the backup, removed from active data only.
rm -f data/here_route_cache.db data/here_route_cache.db-wal data/here_route_cache.db-shm \
  data/here_ic_coordinates.json data/tolls.db data/tolls.db-wal data/tolls.db-shm
# Previously distributed historical tariff backup, if present.
rm -f data/tolls.db.backup_20261004_103140_960383
trap - ERR INT TERM
echo "反映完了。バックアップ: $backup"
sudo systemctl --no-pager --full status "$service"
