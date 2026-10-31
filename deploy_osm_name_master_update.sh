#!/usr/bin/env bash
# Preserve current tariff rows, all routing graphs and runtime records.
set -Eeuo pipefail
package=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
api_root=${1:-"$HOME/ChikeToolsHighwayPick-API"}
api_root=$(cd -- "$api_root" && pwd)
service=fastapi-chiketools-highway-pick-api.service
[[ "$package" != "$api_root" ]] || { echo '本番APIとは別フォルダーへ展開してください。' >&2; exit 1; }
files=(app/services/ic_jct_names.py app/services/toll_rates.py app/services/highway_pricing.py \
       app/services/route_service.py app/services/osm_junctions.py scripts/ic_jct_master.py)
for file in "${files[@]}"; do
  test -s "$package/$file" || { echo "必要ファイルがありません: $file" >&2; exit 1; }
done
test -x "$api_root/venv/bin/python"
test -f "$api_root/.env"
db_path=$(cd "$api_root" && venv/bin/python - <<'PY_PATH'
from pathlib import Path
from app.config import settings
print((Path.cwd()/settings.toll_rates_db_path).resolve())
PY_PATH
)
test -s "$db_path"
"$api_root/venv/bin/python" - "$package" "${files[@]}" <<'PY_CHECK'
import ast,sys
from pathlib import Path
root=Path(sys.argv[1])
for name in sys.argv[2:]:ast.parse((root/name).read_text())
print('更新コードの構文検査: OK')
PY_CHECK
sudo -v
backup="$HOME/highway-pick-backups/osm-name-master-$(date +%Y%m%d-%H%M%S)-$$"
mkdir -p "$backup"
sudo systemctl stop "$service"
if ! tar -czf "$backup/code-before.tar.gz" -C "$api_root" app scripts .env; then
  sudo systemctl start "$service"; exit 1
fi
rollback() {
  trap - ERR INT TERM
  set +e
  sudo systemctl stop "$service"
  # These two files are newly introduced by this update.
  rm -f "$api_root/app/services/ic_jct_names.py" "$api_root/scripts/ic_jct_master.py"
  tar -xzf "$backup/code-before.tar.gz" -C "$api_root"
  if [[ -s "$backup/highway_pick-before.db" ]]; then
    if ! "$api_root/venv/bin/python" - "$backup/highway_pick-before.db" "$db_path" <<'PY_RESTORE'
from contextlib import closing
from pathlib import Path
import sqlite3,sys
with closing(sqlite3.connect(Path(sys.argv[1]).resolve().as_uri()+'?mode=ro',uri=True)) as src:
    with closing(sqlite3.connect(Path(sys.argv[2]).resolve().as_uri()+'?mode=rw',uri=True)) as dst:
        src.backup(dst)
        if dst.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise RuntimeError('DB復元検査失敗')
PY_RESTORE
    then
      echo "DB復元に失敗しました。APIを停止したままにします。バックアップ: $backup" >&2
      exit 1
    fi
  fi
  sudo systemctl start "$service"
  echo "反映失敗。コードとDBを復元しました。状態を確認してください。バックアップ: $backup" >&2
  exit 1
}
trap rollback ERR INT TERM
cd "$api_root"
# Back up this host's current DB, including newly imported Shutoko fares and any WAL data.
venv/bin/python - "$backup/highway_pick-before.db" <<'PY_BACKUP'
from pathlib import Path
from contextlib import closing
import sqlite3,sys
from app.config import settings
source=(Path.cwd()/settings.toll_rates_db_path).resolve()
target=Path(sys.argv[1]); temporary=target.with_suffix('.db.tmp')
with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True)) as src:
    with closing(sqlite3.connect(temporary)) as dst:
        src.backup(dst)
        if dst.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise RuntimeError('DBバックアップ検査失敗')
temporary.replace(target)
print('現行料金DBのバックアップ: OK')
PY_BACKUP
for file in "${files[@]}"; do cp "$package/$file" "$api_root/$file"; done
venv/bin/python -m scripts.ic_jct_master --init
venv/bin/python -m scripts.validate_toll_db
venv/bin/python -c 'from main import app; print("API import: OK")'
sudo systemctl start "$service"
ready=false
for attempt in {1..30}; do
  if curl -fsS --max-time 2 http://127.0.0.1:8084/health > /dev/null; then ready=true; break; fi
  sleep 1
done
[[ "$ready" == true ]]
trap - ERR INT TERM
echo "OSM名称解決対応の反映完了。バックアップ: $backup"
echo '首都高を含むtollsの既存料金行、OSRM地図、接続点、不足記録は保持しています。'
