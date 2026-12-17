#!/usr/bin/env bash
# 실습 VM을 삭제하고 purge 한다. 이 스크립트가 만든 이름만 대상이며,
# 한쪽만 있거나 둘 다 없어도(부분 실패 후 정리, 반복 실행) 에러 없이 끝난다.
set -euo pipefail
cd "$(dirname "$0")"
source ./config.sh

targets=()
for name in "$SERVER_NAME" "$CLIENT_NAME"; do
  state="$(vm_state "$name")"
  if [ -n "$state" ]; then targets+=("$name"); else echo "[skip] $name 없음"; fi
done

if [ "${#targets[@]}" -gt 0 ]; then
  echo "[delete] ${targets[*]}"
  multipass delete --purge "${targets[@]}"
fi
