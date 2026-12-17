#!/usr/bin/env bash
# 클라이언트 VM에서 open/close 경합 측정을 실행하고 JSON 결과를 results/ 에 저장한다.
# 사용: ./04-measure.sh [--lock none|striped] [--threads N] [--files N] [--duration SEC] ...
# 옵션은 scripts/lib/openclose_bench.py 에 그대로 전달된다. (--help 참고)
set -euo pipefail
cd "$(dirname "$0")"
source ./config.sh

[ "$(vm_state "$CLIENT_NAME")" = "Running" ] || { echo "$CLIENT_NAME 이 실행 중이 아닙니다." >&2; exit 1; }
multipass exec "$CLIENT_NAME" -- mountpoint -q "$MOUNT_POINT" \
  || { echo "$MOUNT_POINT 가 마운트되어 있지 않습니다. 03-mount-client.sh 를 먼저 실행하세요." >&2; exit 1; }

remote_json=/tmp/openclose-bench.json
multipass exec "$CLIENT_NAME" -- rm -f "$remote_json"
# 스크립트는 stdin으로 전달한다(VM에 파일을 남기지 않음).
multipass exec "$CLIENT_NAME" -- python3 - --dir "$MOUNT_POINT/bench" --mount "$MOUNT_POINT" --out "$remote_json" "$@" < lib/openclose_bench.py

mkdir -p ../results
out="../results/measure-$(date +%Y%m%d-%H%M%S).json"
multipass exec "$CLIENT_NAME" -- cat "$remote_json" > "$out"
echo "기록: $out"
