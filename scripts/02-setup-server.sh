#!/usr/bin/env bash
# 서버 VM에 nfs-kernel-server를 설치하고 클라이언트 VM에게만 디렉터리를 export 한다. (멱등)
set -euo pipefail
cd "$(dirname "$0")"
source ./config.sh

[ "$(vm_state "$SERVER_NAME")" = "Running" ] || { echo "$SERVER_NAME 이 실행 중이 아닙니다. 01-create-vms.sh 를 먼저 실행하세요." >&2; exit 1; }
client_ip="$(vm_ip "$CLIENT_NAME")"
[ -n "$client_ip" ] || { echo "$CLIENT_NAME 의 IP를 찾지 못했습니다" >&2; exit 1; }

echo "[server] $SERVER_NAME: nfs-kernel-server 설치, export=$NFS_EXPORT_DIR -> $client_ip"
multipass exec "$SERVER_NAME" -- sudo env \
    EXPORT_DIR="$NFS_EXPORT_DIR" CLIENT_IP="$client_ip" DEBIAN_FRONTEND=noninteractive \
    bash -s <<'REMOTE'
set -euo pipefail
dpkg -s nfs-kernel-server >/dev/null 2>&1 || { apt-get update -qq; apt-get install -y -qq nfs-kernel-server; }

mkdir -p "$EXPORT_DIR"
chmod 1777 "$EXPORT_DIR"          # 실습용: 누구나 쓸 수 있게

# 이 디렉터리에 대한 기존 export 줄을 지우고 다시 쓴다(멱등).
touch /etc/exports
sed -i "\#^${EXPORT_DIR}[[:space:]]#d" /etc/exports
echo "${EXPORT_DIR} ${CLIENT_IP}(rw,sync,no_subtree_check,no_root_squash)" >> /etc/exports

systemctl enable --now nfs-server >/dev/null   # stderr는 남겨서 실패 원인이 보이게 한다
exportfs -ra
echo "--- exportfs -v"
exportfs -v
echo "--- nfsd 지원 버전 (+가 활성)"
cat /proc/fs/nfsd/versions
REMOTE
