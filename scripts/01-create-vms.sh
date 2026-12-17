#!/usr/bin/env bash
# NFS 서버/클라이언트 VM 2대를 만들고 커널 버전을 results/vm-info.txt 에 기록한다.
# 이미 있는 VM은 건너뛴다(멱등).
set -euo pipefail
cd "$(dirname "$0")"
source ./config.sh

command -v multipass >/dev/null || { echo "multipass가 없습니다: brew install --cask multipass" >&2; exit 1; }

existing="$(multipass list --format csv | cut -d, -f1)"
for name in "$SERVER_NAME" "$CLIENT_NAME"; do
  if grep -qx "$name" <<<"$existing"; then
    echo "[skip] $name 이미 존재"
  else
    echo "[launch] $name (image=$UBUNTU_IMAGE cpus=$VM_CPUS mem=$VM_MEMORY disk=$VM_DISK)"
    multipass launch "$UBUNTU_IMAGE" --name "$name" --cpus "$VM_CPUS" --memory "$VM_MEMORY" --disk "$VM_DISK"
  fi
done

# 부팅 직후에는 ssh가 잠깐 안 붙는다. 접속될 때까지 재시도한 뒤 cloud-init 완료를 기다린다.
for name in "$SERVER_NAME" "$CLIENT_NAME"; do
  echo "[wait] $name 접속 대기"
  for i in $(seq 1 30); do
    multipass exec "$name" -- true >/dev/null 2>&1 && break
    [ "$i" -eq 30 ] && { echo "$name 에 접속하지 못했습니다" >&2; exit 1; }
    sleep 5
  done
  # cloud-init status --wait 는 multipass exec 에서 반환되지 않는 경우가 있어 폴링한다.
  for i in $(seq 1 60); do
    st="$(multipass exec "$name" -- cloud-init status 2>/dev/null || true)"
    case "$st" in *done*|*error*|*disabled*) break;; esac
    sleep 5
  done
done

# CSV 열 순서가 버전마다 달라서 헤더 이름으로 IPv4 열을 찾는다.
vm_ip() {
  multipass info "$1" --format csv | awk -F, 'NR==1{for(i=1;i<=NF;i++) if($i=="Ipv4") c=i} NR==2{print $c}'
}

mkdir -p ../results
out=../results/vm-info.txt
{
  echo "# recorded: $(date '+%Y-%m-%d %H:%M:%S')"
  for name in "$SERVER_NAME" "$CLIENT_NAME"; do
    echo "## $name"
    echo "ip:      $(vm_ip "$name")"
    echo "kernel:  $(multipass exec "$name" -- uname -r)"
    echo "os:      $(multipass exec "$name" -- bash -c '. /etc/os-release; echo $PRETTY_NAME')"
  done
} | tee "$out"
echo "기록: $out"
