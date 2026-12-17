#!/usr/bin/env bash
# 클라이언트 VM 에서 nfs4_close 트레이스포인트로 CLOSE 응답을 오류 코드별로 세고(bpftrace),
# 같은 실행의 패킷 캡처 집계와 비교한다. 패킷 캡처 없이 낡은 CLOSE(OLD_STATEID)를 가볍게 세는 방법을 시험하는 스크립트다.
#   ./07-trace-oldstateid.sh [05-capture.sh 에 넘길 인자...]   (기본: --lock none --label bpf)
# 주의: multipass exec 는 stderr 를 /dev/null 로 돌리면 멈추므로 쓰지 않는다.
set -euo pipefail
cd "$(dirname "$0")"
source ./config.sh

cx() { multipass exec "$CLIENT_NAME" -- "$@" </dev/null; }
OUT=/tmp/nfs-lab-bpf.out
PROG='tracepoint:nfs4:nfs4_close { @close = count(); @err[(int64)args->error] = count(); }'

[ $# -gt 0 ] || set -- --lock none --label bpf

cx sudo rm -f "$OUT"
# bpftrace 를 VM 안에서 백그라운드로 띄운다. 종료 시 SIGINT 를 받으면 맵을 출력한다.
cx sudo bash -c "setsid nohup bpftrace -o $OUT -e '$PROG' >/tmp/nfs-lab-bpf.log 2>&1 </dev/null &"
# stderr 를 /dev/null 로 직접 돌리면 multipass exec 가 멈추므로 파이프로 받는다.
cleanup() { cx sudo pkill -INT -f "bpftrace -o $OUT" 2>&1 | cat >/dev/null || true; }
trap cleanup EXIT
for _ in $(seq 1 20); do
  if cx sudo test -s "$OUT"; then break; fi   # "Attaching 1 probe..." 가 찍히면 준비 완료
  sleep 1
done
cx sudo test -s "$OUT" || { echo "오류: bpftrace 가 시작되지 않았습니다." >&2; cx sudo cat /tmp/nfs-lab-bpf.log >&2 || true; exit 1; }

cap_out=$(./05-capture.sh "$@" 2>&1 </dev/null) || { echo "$cap_out" >&2; exit 1; }
echo "$cap_out" | tr '\r' '\n' | grep -E '^ops:|^낡은 CLOSE:|^CLOSE 응답|^실행 기록: .*run-' || true

cleanup; trap - EXIT; sleep 2
echo "--- bpftrace 결과(nfs4_close NFS 상태 코드별. 10024=OLD_STATEID, 10025=BAD_STATEID, 0=OK)"
cx sudo cat "$OUT"
