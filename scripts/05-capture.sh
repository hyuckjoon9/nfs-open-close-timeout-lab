#!/usr/bin/env bash
# 클라이언트 VM에서 서버와의 NFS(2049) 트래픽을 캡처하면서 짧게 측정기를 돌리고,
# pcap을 results/ 로 가져와 분석한다. 인자는 04-measure.sh 로 그대로 전달된다.
# 기본값은 캡처가 너무 커지지 않도록 4스레드/파일 2개/3초.
set -euo pipefail
cd "$(dirname "$0")"
source ./config.sh

[ "$(vm_state "$CLIENT_NAME")" = "Running" ] || { echo "$CLIENT_NAME 이 실행 중이 아닙니다." >&2; exit 1; }
command -v tshark >/dev/null || { echo "tshark 가 없습니다 (Wireshark 설치 필요)" >&2; exit 1; }
[ "$(vm_state "$SERVER_NAME")" = "Running" ] || { echo "$SERVER_NAME 이 실행 중이 아닙니다." >&2; exit 1; }
server_ip="$(vm_ip "$SERVER_NAME")"
[ -n "$server_ip" ] || { echo "$SERVER_NAME 의 IP를 찾지 못했습니다" >&2; exit 1; }
remote_pcap=/tmp/nfs-capture.pcap
remote_pid=/tmp/nfs-capture.pid

stop_capture() {
  # 이 스크립트가 시작한 tcpdump 만 pid 로 종료한다.
  multipass exec "$CLIENT_NAME" -- sudo bash -c "
    if [ -f $remote_pid ]; then
      pid=\$(cat $remote_pid); kill -INT \$pid 2>/dev/null || true
      for i in \$(seq 1 20); do kill -0 \$pid 2>/dev/null || break; sleep 0.5; done
      rm -f $remote_pid
    fi" || true
}
trap stop_capture EXIT

iface="$(multipass exec "$CLIENT_NAME" -- bash -c "ip -o route get $server_ip | awk '{for(i=1;i<=NF;i++) if(\$i==\"dev\") print \$(i+1)}'")"
[ -n "$iface" ] || { echo "인터페이스를 찾지 못했습니다" >&2; exit 1; }
echo "[capture] $CLIENT_NAME iface=$iface host=$server_ip port=2049"

multipass exec "$CLIENT_NAME" -- sudo rm -f "$remote_pcap" "$remote_pid"
multipass exec "$CLIENT_NAME" -- sudo bash -c "
  nohup tcpdump -i $iface -s 0 -U -w $remote_pcap 'host $server_ip and tcp port 2049' >/tmp/tcpdump.log 2>&1 &
  echo \$! > $remote_pid"
sleep 2   # tcpdump 가 준비될 때까지 대기

# tcpdump 가 바로 죽었다면(미설치, 인터페이스/필터 오류 등) 측정을 돌리기 전에 원인을 보여 주고 중단한다.
if ! multipass exec "$CLIENT_NAME" -- sudo bash -c "kill -0 \$(cat $remote_pid) 2>/dev/null"; then
  echo "tcpdump 가 시작되지 못했습니다. /tmp/tcpdump.log:" >&2
  multipass exec "$CLIENT_NAME" -- cat /tmp/tcpdump.log >&2 || true
  exit 1
fi

./04-measure.sh --threads 4 --files 2 --duration 3 "$@"

sleep 1
stop_capture
trap - EXIT

mkdir -p ../results
out="../results/capture-$(date +%Y%m%d-%H%M%S).pcap"
multipass transfer "$CLIENT_NAME:$remote_pcap" "$out"
echo "기록: $out ($(du -h "$out" | cut -f1))"
python3 lib/analyze_pcap.py "$out"
