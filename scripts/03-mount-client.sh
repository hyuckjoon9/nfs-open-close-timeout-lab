#!/usr/bin/env bash
# 클라이언트 VM에서 서버의 export를 NFSv4로 마운트하고 협상 결과를 results/mount-info.txt 에 기록한다. (멱등)
set -euo pipefail
cd "$(dirname "$0")"
source ./config.sh

[ "$(vm_state "$CLIENT_NAME")" = "Running" ] || { echo "$CLIENT_NAME 이 실행 중이 아닙니다." >&2; exit 1; }
server_ip="$(vm_ip "$SERVER_NAME")"
[ -n "$server_ip" ] || { echo "$SERVER_NAME 의 IP를 찾지 못했습니다" >&2; exit 1; }

echo "[client] $CLIENT_NAME: ${server_ip}:${NFS_EXPORT_DIR} -> ${MOUNT_POINT} (${MOUNT_OPTS})"
multipass exec "$CLIENT_NAME" -- sudo env \
    SERVER_IP="$server_ip" EXPORT_DIR="$NFS_EXPORT_DIR" MOUNT_POINT="$MOUNT_POINT" MOUNT_OPTS="$MOUNT_OPTS" \
    DEBIAN_FRONTEND=noninteractive \
    bash -s <<'REMOTE'
set -euo pipefail
dpkg -s nfs-common >/dev/null 2>&1 || { apt-get update -qq; apt-get install -y -qq nfs-common; }

mkdir -p "$MOUNT_POINT"
if mountpoint -q "$MOUNT_POINT"; then
  echo "[skip] $MOUNT_POINT 이미 마운트됨"
else
  mount -t nfs4 -o "$MOUNT_OPTS" "${SERVER_IP}:${EXPORT_DIR}" "$MOUNT_POINT"
fi
REMOTE

# 마운트 지점이 실제로 NFSv4인지 검증한 뒤, 통과했을 때만 기록한다.
# (nfsstat -m 은 마운트별로 "<지점> from <서버>:<경로>" 줄과 Flags 줄을 낸다.)
mount_info="$(multipass exec "$CLIENT_NAME" -- nfsstat -m)"
mount_flags="$(awk -v m="$MOUNT_POINT" '$1==m && $2=="from" {f=1; next} f && /Flags:/ {print; exit} f && NF==0 {exit}' <<<"$mount_info")"
case "$mount_flags" in
  *vers=4*) ;;
  *) echo "$MOUNT_POINT 가 NFSv4로 마운트되지 않았습니다 (flags: ${mount_flags:-없음})" >&2; exit 1 ;;
esac
kernel="$(multipass exec "$CLIENT_NAME" -- uname -r)"

mkdir -p ../results
printf '# recorded: %s\n# client kernel: %s\n%s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$kernel" "$mount_info" | tee ../results/mount-info.txt
