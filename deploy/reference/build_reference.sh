#!/usr/bin/env bash
# WSL Ubuntu build; does not change the existing surface/highway graphs.
set -euo pipefail
package=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
pbf=${1:-"$HOME/osrm-japan/downloads/japan-latest.osm.pbf"}
output=${REFERENCE_OUTPUT:-"$HOME/osrm-japan/data/reference"}
image=ghcr.io/project-osrm/osrm-backend:26.10.0-debian
[[ -s "$pbf" ]] || { echo "PBFがありません: $pbf" >&2; exit 1; }
docker info > /dev/null
mkdir -p "$output"
output=$(cd -- "$output" && pwd)
pbf=$(realpath -- "$pbf")
if [[ -n "$(find "$output" -mindepth 1 -print -quit)" ]]; then
  echo "出力先が空ではありません。別のREFERENCE_OUTPUTを指定してください: $output" >&2; exit 1
fi
logs="$HOME/osrm-japan/logs/reference-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$logs"
run_stage() {
  local stage=$1
  shift
  if docker run --rm --name osrm-build-reference \
    --user "$(id -u):$(id -g)" \
    -v "$(dirname -- "$pbf"):/input:ro" \
    -v "$package:/profiles:ro" -v "$output:/data" \
    "$image" "$@" 2>&1 | tee "$logs/$stage.log"; then
    echo 0 > "$logs/$stage.exit"
  else
    local status=${PIPESTATUS[0]}
    echo "$status" > "$logs/$stage.exit"
    echo "構築失敗: $stage。途中からの再開はできません。ログ: $logs" >&2
    return 1
  fi
}
run_stage extract osrm-extract --threads 1 -p /profiles/reference.lua \
  --output /data/japan.osrm "/input/$(basename -- "$pbf")"
run_stage partition osrm-partition --threads 1 /data/japan.osrm
run_stage customize osrm-customize --threads 1 /data/japan.osrm
cp "$package/reference.lua" "$output/reference-profile.lua"
printf '%s\n' "$image" > "$output/OSRM_IMAGE.txt"
(cd "$output" && sha256sum japan.osrm* reference-profile.lua OSRM_IMAGE.txt > SHA256SUMS)
echo "構築完了: $output"
echo "ログ: $logs"
