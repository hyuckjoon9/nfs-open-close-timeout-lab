#!/usr/bin/env bash
# 클라이언트 VM에서 NFS 포트(2049)로 나가는 패킷에만 지연을 넣는다. SSH 등 다른 트래픽은 건드리지 않는다.
#   ./06-netem.sh on <지연ms> [지터ms]   적용
#   ./06-netem.sh off                    제거(원래 qdisc 로 복원)
#   ./06-netem.sh status                 현재 상태
# 구성: eth0 root = prio(3밴드), 밴드 3에만 netem, u32 필터로 dport 2049 -> 밴드 3. 나머지는 기본 밴드.
set -euo pipefail
cd "$(dirname "$0")"
source ./config.sh

# NFS 서버 방향 인터페이스를 라우팅에서 찾는다. DEV 환경 변수로 덮어쓸 수 있다.
if [ -z "${DEV:-}" ]; then
  server_ip="$(vm_ip "$SERVER_NAME")"
  [ -n "$server_ip" ] || { echo "서버 IP 를 찾지 못했습니다" >&2; exit 1; }
  DEV="$(multipass exec "$CLIENT_NAME" -- bash -c "ip -o route get $server_ip | awk '{for(i=1;i<=NF;i++) if(\$i==\"dev\") print \$(i+1)}'" </dev/null)"
fi
[ -n "$DEV" ] || { echo "인터페이스를 찾지 못했습니다" >&2; exit 1; }
# 주의: multipass exec 는 stderr 를 /dev/null 로 돌리면 CPU 를 100% 쓰며 멈춘다. 호출부에서 2>/dev/null 을 쓰지 말 것.
cx() { multipass exec "$CLIENT_NAME" -- sudo "$@" </dev/null; }

status() {
  echo "--- qdisc"; cx tc qdisc show dev "$DEV"
  echo "--- filter"; cx tc filter show dev "$DEV" parent 1: 2>&1 | grep -E 'flowid|match' || echo "(없음)"
}

off() {
  cx tc qdisc del dev "$DEV" root 2>&1 | cat >/dev/null || true   # 이미 없으면 오류가 나도 무시(출력은 파이프로 받는다)
  local now; now=$(cx tc qdisc show dev "$DEV")
  if grep -qE 'netem|prio' <<<"$now"; then
    echo "오류: netem/prio 가 아직 남아 있습니다." >&2; status >&2; return 1
  fi
  echo "netem 제거됨:"; cx tc qdisc show dev "$DEV"
}

on() {
  local delay="$1" jitter="${2:-0}"
  off | cat >/dev/null
  cx modprobe sch_netem; cx modprobe sch_prio; cx modprobe cls_u32
  cx tc qdisc add dev "$DEV" root handle 1: prio bands 3 priomap 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0
  cx tc qdisc add dev "$DEV" parent 1:3 handle 30: netem delay "${delay}ms" "${jitter}ms"
  cx tc filter add dev "$DEV" protocol ip parent 1:0 prio 1 u32 match ip dport 2049 0xffff flowid 1:3
  echo "netem 적용: NFS(dport 2049) 송신에만 ${delay}ms(지터 ${jitter}ms)"
  status
}

case "${1:-}" in
  on)     [ $# -ge 2 ] || { echo "사용법: $0 on <지연ms> [지터ms]" >&2; exit 2; }; on "$2" "${3:-0}" ;;
  off)    off ;;
  status) status ;;
  *)      echo "사용법: $0 on <지연ms> [지터ms] | off | status" >&2; exit 2 ;;
esac
