#!/usr/bin/env bash
# 실습 VM 2대를 삭제하고 purge 한다. 이 스크립트가 만든 이름만 대상.
set -euo pipefail
cd "$(dirname "$0")"
source ./config.sh
multipass delete "$SERVER_NAME" "$CLIENT_NAME" --purge
