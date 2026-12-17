#!/usr/bin/env bash
# NFS 서버/클라이언트 VM 2대를 만들고 커널 버전을 results/vm-info.txt 에 기록한다.
# 멱등: 없으면 생성, 중지/일시정지면 시작, 삭제 대기면 복구 후 시작, 실행 중이면 건너뛴다.
set -euo pipefail
cd "$(dirname "$0")"
source ./config.sh

command -v multipass >/dev/null || { echo "multipass가 없습니다: brew install --cask multipass" >&2; exit 1; }

for name in "$SERVER_NAME" "$CLIENT_NAME"; do
  state="$(vm_state "$name")"
  case "$state" in
    "")
      echo "[launch] $name (image=$UBUNTU_IMAGE cpus=$VM_CPUS mem=$VM_MEMORY disk=$VM_DISK)"
      multipass launch "$UBUNTU_IMAGE" --name "$name" --cpus "$VM_CPUS" --memory "$VM_MEMORY" --disk "$VM_DISK"
      ;;
    Running)
      echo "[skip] $name 이미 실행 중"
      ;;
    Deleted)
      echo "[recover] $name 삭제 대기 상태 -> 복구 후 시작"
      multipass recover "$name"
      multipass start "$name"
      ;;
    *)
      echo "[start] $name 상태=$state -> 시작"
      multipass start "$name"
      ;;
  esac
done

# 부팅 직후에는 ssh가 잠깐 안 붙는다. 접속될 때까지 재시도한 뒤 cloud-init 완료를 기다린다.
for name in "$SERVER_NAME" "$CLIENT_NAME"; do
  echo "[wait] $name 접속 대기"
  ok=0
  for i in $(seq 1 30); do
    if multipass exec "$name" -- true >/dev/null 2>&1; then ok=1; break; fi
    sleep 5
  done
  [ "$ok" -eq 1 ] || { echo "$name 에 접속하지 못했습니다 (150초 초과)" >&2; exit 1; }

  # cloud-init status --wait 는 multipass exec 에서 반환되지 않는 경우가 있어 폴링한다.
  st=""
  for i in $(seq 1 60); do
    st="$(multipass exec "$name" -- cloud-init status 2>/dev/null || true)"
    case "$st" in *done*|*error*|*disabled*) break;; esac
    sleep 5
  done
  case "$st" in
    *done*|*disabled*) ;;
    *error*) echo "$name 의 cloud-init 이 error 로 끝났습니다: $st" >&2; exit 1 ;;
    *)       echo "$name 의 cloud-init 이 300초 안에 끝나지 않았습니다: ${st:-응답 없음}" >&2; exit 1 ;;
  esac
done

# 값은 echo 밖에서 먼저 변수에 대입한다. echo "$(cmd)" 는 cmd 실패를 삼켜서
# set -e 가 동작하지 않는다. 수집 단계에서 실패하면 기록 파일을 쓰기 전에 중단된다.
info="# recorded: $(date '+%Y-%m-%d %H:%M:%S')"
for name in "$SERVER_NAME" "$CLIENT_NAME"; do
  ip="$(vm_ip "$name")"
  kernel="$(multipass exec "$name" -- uname -r)"
  os="$(multipass exec "$name" -- bash -c '. /etc/os-release; echo $PRETTY_NAME')"
  info+=$'\n'"## $name"$'\n'"ip:      $ip"$'\n'"kernel:  $kernel"$'\n'"os:      $os"
done

mkdir -p ../results
out=../results/vm-info.txt
printf '%s\n' "$info" | tee "$out"
echo "기록: $out"
