# 실습 기록

날짜는 기록한 날 기준이다. 확인하지 못한 내용은 "미확인"으로 표시한다.

## 1. 환경 (2026-12-17)

### 호스트

| 항목 | 값 |
|---|---|
| 기기 | Mac, Apple Silicon (arm64), RAM 16GB |
| OS | macOS 27.2.1 |
| 가상화 | Multipass 1.17.2 (QEMU, hvf 가속, vmnet-shared 네트워크) |

### VM

| 항목 | nfs-server | nfs-client |
|---|---|---|
| 역할 | NFS 서버(NAS 대용) | NFS 클라이언트 |
| IP | 192.168.252.2 | 192.168.252.3 |
| OS | Ubuntu 24.04.5 LTS | Ubuntu 24.04.5 LTS |
| 커널 | 6.8.0-155-generic | 6.8.0-155-generic |
| 사양 | 2 CPU / 2GB RAM / 10GB 디스크 | 2 CPU / 2GB RAM / 10GB 디스크 |

### NFS 서버

- 패키지: `nfs-kernel-server` 1:2.6.4-3ubuntu5.1
- nfsd 지원 버전: `+3 +4 +4.1 +4.2` (`/proc/fs/nfsd/versions`)
- export: `/srv/nfs/share`
- `/etc/exports` 설정: `192.168.252.3(rw,sync,no_subtree_check,no_root_squash)`
  - 접근은 클라이언트 IP 하나로만 허용한다.
- delegation: 끔. `/etc/sysctl.d/90-nfs-lab.conf`에 `fs.leases-enable = 0`을 두어 재부팅 후에도 유지한다. (3절 참고)
  - 되돌리려면 `NFS_DELEGATIONS=on ./scripts/02-setup-server.sh`

### NFS 클라이언트 마운트

```
/mnt/nfs from 192.168.252.2:/srv/nfs/share
 Flags: rw,relatime,vers=4.2,rsize=262144,wsize=262144,namlen=255,hard,proto=tcp,
        timeo=600,retrans=2,sec=sys,clientaddr=192.168.252.3,local_lock=none,addr=192.168.252.2
```

- 요청한 마운트 옵션: `vers=4.2,proto=tcp,hard,timeo=600,retrans=2`
- 마운트는 `/etc/fstab`에 등록하지 않았다. VM을 재시작하면 `scripts/03-mount-client.sh`를 다시 실행해야 한다.
- 양방향 파일 공유를 확인했다. 클라이언트에서 쓴 파일이 서버에서 보이고, 서버에서 쓴 파일이 클라이언트에서 보인다.

## 2. 사용 가능한 측정 도구

두 VM에 이미 설치되어 있는 것:

| 도구 | 용도 |
|---|---|
| `tcpdump` | 2049 포트 패킷 캡처 |
| `strace` | `open()`/`close()` 시스템 콜 지연 (`-T`) |
| `nfsstat`, `nfsiostat`, `mountstats` | NFS 통계, 마운트별 상세 |
| `perf`, `bpftrace` | 커널 이벤트 추적 |
| `python3` | 측정 스크립트 작성 |

설치되어 있지 않은 것: `gcc`, `tshark`, `ltrace`.

### 커널 tracepoint

- 클라이언트 커널에 `nfs4` 이벤트가 109개 있다. root 권한으로 `/sys/kernel/tracing/events/nfs4`에서 확인했다.
- 일반 사용자 권한으로는 tracefs가 비어 보인다. 사용할 때는 `sudo`가 필요하다.
- open/close/stateid와 이름이 관련된 이벤트:
  - `nfs4_open_file`, `nfs4_cached_open`, `nfs4_close`
  - `nfs4_open_stateid_update`, `nfs4_open_stateid_update_skip`, `nfs4_open_stateid_update_wait`
  - `nfs4_close_stateid_update_wait`
- `nfs4_open_stateid_update_wait`는 커널 v6.8 소스(`fs/nfs/nfs4proc.c`의 `nfs_set_open_stateid_locked()`)에서 `schedule_timeout(5*HZ)` 대기 직전에 호출되는 것을 확인했다(소스를 읽어서 확인했고, 이 이벤트가 실제로 발생하는 것을 측정으로 본 적은 없다).
- 이 대기 루프는 세션이 있는 NFSv4.1 이상에서만 돈다. NFSv4.0이면 루프를 타지 않고 빠져나간다(7절).
- `nfs4_close`에는 `error`, `stateid_seq`, `stateid_hash` 필드가 있다. 패킷 없이 `OLD_STATEID` 발생 수를 셀 수 있을 것으로 보이나 시험하지 않았다.

## 3. 진행하며 만난 문제

### VM 생성 직후 `multipass exec`가 `No route to host`로 실패

- 증상: `multipass launch`는 성공하고 `multipass list`에도 `Running`과 IP가 보이는데, 바로 `multipass exec`를 하면 SSH 연결이 실패한다.
- 확인: 브리지(`bridge100`)와 ARP 항목은 정상이었고, 처음 `ping`은 100% 손실이었다. 약 20초 뒤에는 `ping`과 `exec`가 모두 성공했다.
- 해석: VM 부팅 직후 네트워크가 안정되기 전의 타이밍 문제로 보인다. 정확한 내부 원인은 확인하지 않았다.
- 대응: 접속될 때까지 5초 간격으로 최대 30회 재시도한다.

### `cloud-init status --wait`가 반환되지 않음

- 증상: `multipass exec <vm> -- cloud-init status --wait`를 스크립트 안에서 실행하면 5분 넘게 멈췄다.
- 확인: 같은 VM에서 `cloud-init status`(`--wait` 없음)는 즉시 `status: done`을 반환했다.
- 원인: 미확인.
- 대응: `--wait`를 쓰지 않고 `cloud-init status`를 5초 간격으로 확인하는 횟수 제한 폴링으로 바꿨다.

### 첫 측정에서 open/close가 서버로 거의 나가지 않음 (delegation)

- 증상: 8스레드로 10초간 open을 약 4만 9천 번 했는데, `/proc/self/mountstats`의 RPC 증가분은 `OPEN_NOATTR` 13개, `CLOSE` 5개뿐이었다. open p50은 0.018ms로, 네트워크를 타지 않는 값이었다. 스레드를 1개로 줄여도 서버로 나가는 RPC는 0이었다.
- 가설: 서버(nfsd)가 delegation(열기 상태를 클라이언트에 위임)을 주어서 open/close를 클라이언트가 로컬에서 처리한다.
- 확인: 서버에서 `fs.leases-enable=0`으로 바꾸고 클라이언트를 다시 마운트했더니, 스레드 1개에서 open 7,964번에 `OPEN_NOATTR` 7,964개, `CLOSE` 7,964개로 1:1로 나갔다.
- 의미: delegation이 켜져 있으면 OPEN/CLOSE 경합 자체가 생기지 않으므로, 이 실험에서는 끈 상태가 전제 조건이다. 측정기는 서버로 나간 OPEN이 전체 open의 절반 미만이면 경고를 출력한다.
- 미확인: 토스 환경의 NAS가 delegation을 주었는지, 주었다면 사례에 영향이 있었는지는 알 수 없다.

### CSV 열 위치가 바뀜

- `multipass info --format csv`에서 IP를 3번째 열로 읽었더니 `zone1`이 나왔다. 이 버전(1.17.2)에는 `Zone` 열이 있어 `Ipv4` 열 위치가 바뀌어 있었다.
- 대응: 헤더 이름으로 열을 찾는다.

### `echo "$(cmd)"`가 `set -e`에서 실패를 삼킴

- `echo "ip: $(vm_ip ...)"` 형태는 `vm_ip`가 실패해도 종료 코드가 `echo`의 것(0)이 되어 스크립트가 계속 진행된다.
- 대응: 값을 먼저 변수에 대입하고 출력한다.

## 4. 측정 (2026-12-17)

### 측정기

- `scripts/lib/openclose_bench.py`를 `scripts/04-measure.sh`로 클라이언트 VM에서 실행한다. 결과 JSON은 `results/measure-*.json`에 저장된다.
- 한 프로세스의 여러 스레드가 같은 파일들을 `open(O_RDWR)` → `pread` → 무작위 시간 보유 → `close()` 하며 반복한다.
- 지표: open/close의 syscall 지연(p50, p99, 최대), 락 대기를 포함한 open 지연, 1초/9초 초과 횟수, `/proc/self/mountstats`로 본 서버로 나간 RPC 증가분.
- "위험 쌍": 같은 파일에서 서로 다른 스레드의 OPEN과 CLOSE 시작 시각 차이가 ±5ms 이내인 쌍.
- `--lock striped`: 경로 해시로 고른 1,024개 락으로 같은 경로의 `open()`과 `close()` 호출을 각각 직렬화한다. 읽기와 보유 구간은 락 밖이다.

### 30초 측정 결과

조건: 8스레드, 파일 4개, open 후 최대 2ms 보유, close 후 최대 1ms 대기, delegation 꺼짐. 각 1회 실행.

| | 락 없음 | 락 있음 |
|---|---|---|
| open 횟수 | 122,285 | 118,799 |
| 서버로 나간 OPEN_NOATTR / CLOSE | 122,285 / 43,264 | 118,799 / 32,685 |
| open p50 / p99 / 최대 | 0.235 / 0.381 / 4.736ms | 0.23 / 0.366 / 7.55ms |
| open(락 대기 포함) 최대 | 4.736ms | 9.453ms |
| open 1초 초과 / 9초 초과 | 0 / 0 | 0 / 0 |
| 오류 | 0 | 0 |

### 해석과 한계

- 두 경우 모두 최대 지연이 수 ms이고 멈춤은 없었다. 낡은 CLOSE가 실제로 발생했고 서버가 어떻게 응답했는지는 5절의 패킷 캡처에서 확인했다.
- 락 있음/없음의 차이(최대 4.7ms와 7.6ms 등)는 각 1회 실행이라 오차 범위인지 구분할 수 없다. 반복 실행한 결과는 6절을 본다(1회 결과가 오차 범위였음을 확인했다).
- 위험 쌍은 락 없음 1,090,129쌍, 락 있음 1,028,694쌍으로 거의 모든 open이 해당했다. 작은 파일 4개를 8스레드로 빠르게 반복해 밀도가 과하게 높고, 서버로 나가지 않은 로컬 close(참조 수가 남아 있는 close)까지 센 값이다. 사례 글의 약 2%와 비교할 수 없다.
- 8스레드가 파일 4개를 공유하면 open마다 `OPEN_NOATTR`가 나가지만 `CLOSE`는 마지막 참조를 닫을 때만 나간다. 락 없음에서 open 122,285번에 `CLOSE` 43,264개였다.

## 5. 패킷 캡처 (2026-12-17)

### 방법

- `scripts/05-capture.sh`: 클라이언트 VM에서 `tcpdump -i eth0 'host 192.168.252.2 and tcp port 2049'`로 캡처하는 동안 측정기를 실행한다. 조건은 4스레드, 파일 2개, 3초, 락 없음, delegation 꺼짐.
- `scripts/lib/analyze_pcap.py`: Mac의 `tshark`(Wireshark 5.0.1)로 OPEN/CLOSE 호출과 응답 상태, stateid별 seqid를 집계한다. TCP에서는 한 프레임에 RPC가 여러 개 묶여 올 수 있어서 프레임이 아니라 RPC 단위로 센다. `--stateid 0x...`를 주면 해당 stateid의 호출/응답 흐름을 표로 출력한다.
- 캡처는 클라이언트 쪽에서 했으므로 프레임 순서는 클라이언트가 본 순서다.
- 사용한 `tshark` 필드: `nfs.opcode`, `nfs.stateid.seqid`, `nfs.stateid.other_hash`, `nfs.nfsstat4`, `rpc.xid`, `rpc.msgtyp` (pdml 출력에서 `rpc`/`nfs` 레이어 쌍마다 한 건으로 읽는다)

### 결과 (`results/capture-20261217-164916.pcap`, 6.2MB)

| 항목 | 값 |
|---|---|
| NFS 프레임 / RPC 메시지 | 16,959 / 16,982 (RPC가 2개 묶인 프레임 23개) |
| NFS 호출 / 응답 | 8,491 / 8,491 (응답 없는 호출 없음) |
| OPEN 호출 | 6,178 (응답은 전부 `NFS4_OK`) |
| CLOSE 호출 | 2,307 |
| CLOSE 응답 | `NFS4_OK` 1,738 / `NFS4ERR_OLD_STATEID` 557 / `NFS4ERR_BAD_STATEID` 12 |
| 관찰된 stateid | 1,738개 (seqid가 5까지 올라간 것도 있음) |
| 같은 측정의 open 최대 지연 | 0.568ms |

- 낡은 seqid의 CLOSE가 실제로 발생한다. Linux nfsd는 이를 표준대로 `NFS4ERR_OLD_STATEID`로 거절했고, 이 측정에서 지연이나 멈춤으로 이어지지 않았다.
- 프레임 확인 예: stateid `0x3086cc51`에서 서버가 OPEN에 seqid 1(프레임 287), 2(프레임 295)로 응답한 직후(0.170761초)에 클라이언트가 seqid=1 CLOSE를 보냈다(프레임 297, 0.170797초). 간격은 약 36μs다.
- Wireshark에서 보려면 pcap을 열고 필터에 `nfs.stateid.other_hash == 0x3086cc51`을 쓴다.

### 한계와 미확인

- 스크립트가 "낡은 CLOSE 후보"로 잡은 것은 168건(응답을 본 뒤 낮은 seqid로 보낸 CLOSE)이고, `OLD_STATEID` 응답은 557건이다. 거절된 CLOSE 557건을 다시 분류해서 차이를 설명했다.
  - 389건: 같은 stateid에서 더 높은 seqid의 OPEN 응답이 CLOSE 호출보다 **늦게** 도착했다(CLOSE가 날아가는 동안 서버 상태가 앞서 나감, 비행 중).
  - 168건: 더 높은 seqid의 OPEN 응답을 이미 받은 뒤에 낮은 seqid로 보낸 CLOSE(후보와 같은 유형).
  - 합이 557건으로 정확히 맞는다. 분류는 일회용 코드로 했고 레포에는 없다. 판정 기준은 응답/호출 프레임 순서(클라이언트 쪽 캡처 기준)다.
- `NFS4ERR_BAD_STATEID` 12건은 전부 **이미 `CLOSE`(OK)로 지워진 stateid에 대해 다시 보낸 CLOSE**였다. 클라이언트가 왜 다시 보냈는지(예: `OLD_STATEID` 뒤 재시도)는 확인하지 않았다.
- 측정기의 서버 RPC 증가분(OPEN_NOATTR 6,178 / CLOSE 2,307)과 캡처의 OPEN 6,178 / CLOSE 2,307이 일치한다.
- 처음 분석 스크립트는 프레임 단위로 읽어서 RPC가 묶인 프레임 23개를 통째로 버렸다. 그 결과 호출이 8,487건, CLOSE가 2,305건으로 적게 나왔고(당시 문서에는 "캡처 시점 차이로 보인다"고 잘못 추정해 적었다), OPEN 응답 21건과 CLOSE 응답 19건이 매칭되지 않았다. RPC 단위로 고친 뒤 위 표의 숫자로 정정했다.
- 서버가 낡은 CLOSE를 `OK`로 받아 주는 경우는 이 환경에서 관찰하지 못했다. 사례의 핵심 조건 2번에 해당하며 2단계(선택)의 대상이다. 7절을 본다.
- 같은 조건으로 다시 캡처한 `results/capture-20261217-170605.pcap`에서도 호출 8,413 / 응답 8,413, OPEN 6,075 / CLOSE 2,332(측정기 증가분과 일치), CLOSE 응답은 `NFS4_OK` 1,776 / `OLD_STATEID` 547 / `BAD_STATEID` 9였다. 수치는 비슷하지만 같지는 않다.
- 캡처 파일은 `results/`에 있고 `.gitignore` 대상이라 git에 올라가지 않는다.

## 6. 락 적용 전후 비교 (2026-12-17)

락 없음(`--lock none`)과 락 있음(`--lock striped`, 경로 해시 기반 1,024개 락)을 같은 조건으로 번갈아 반복했다. 라운드마다 실행 순서를 바꿔 순서 효과를 줄였다. delegation은 꺼져 있다. `--seed 7`을 주었으나 스레드 타이밍은 매번 달라 같은 실행이 재현되지는 않는다.

### 지연 비교 (8스레드, 파일 4개, open 보유 최대 2ms, close 후 대기 최대 1ms, 30초, 각 5회)

| 지표 | 락 없음 | 락 있음 |
|---|---|---|
| open 횟수 (평균) | 117,210 | 114,427 |
| 서버로 나간 CLOSE (평균) | 42,628 | 31,676 |
| open syscall p50 (ms) | 0.271 | 0.255 |
| open syscall p99 (ms) | 0.523 | 0.444 |
| open syscall p99.9 (ms), 5회 범위 | 1.80 (0.52~2.72) | 0.91 (0.44~1.79) |
| open syscall 최대 (ms), 5회 범위 | 28.1 (4.4~50.4) | 23.4 (1.2~55.1) |
| open p99, 락 대기 포함 (ms) | 0.523 | 0.789 |
| close syscall 최대 (ms), 5회 범위 | 28.6 (4.7~52.4) | 10.9 (0.7~23.7) |
| 1초 초과 / 9초 초과 open, 오류 | 0 / 0 / 0 | 0 / 0 / 0 |

- 라운드별 open 최대(ms): 락 없음 29.9, 50.4, 4.4, 21.8, 34.1 / 락 있음 55.1, 1.2, 1.5, 34.6, 24.8
- 최대 지연은 같은 조건에서도 1ms대에서 50ms대까지 흔들리고 두 그룹의 범위가 크게 겹친다. 표본 5개로는 지연에서 락의 효과를 구분할 수 없다. p99.9도 평균은 락 있음이 낮지만 범위가 겹친다.
- 락 대기를 포함한 open p99는 락 있음이 더 크다(0.79ms 대 0.52ms). 락의 비용은 관찰되며, 규모는 1ms 미만이다.
- 락 있음에서 서버로 나간 CLOSE가 약 26% 적었다. 원인은 확인하지 않았다.

### 패킷 비교 (4스레드, 파일 2개, 3초, 각 3회)

| | OPEN 호출 | CLOSE 호출 | `OLD_STATEID` | `BAD_STATEID` |
|---|---|---|---|---|
| 락 없음 (1/2/3회) | 6,136 / 6,141 / 6,142 | 2,278 / 2,258 / 2,280 | 490 / 534 / 508 | 9 / 8 / 8 |
| 락 있음 (1/2/3회) | 6,026 / 5,953 / 6,013 | 1,765 / 1,721 / 1,688 | 0 / 0 / 0 | 0 / 0 / 0 |

- 낡은 CLOSE 후보(응답을 본 뒤 낮은 seqid로 보낸 CLOSE)는 락 없음에서 135 / 159 / 149건, 락 있음에서 0 / 0 / 0건이었다.
- 락을 걸면 `OLD_STATEID`가 3회 모두 0이 되었다. 같은 경로에서 OPEN과 CLOSE가 겹치는 상황(사례의 트리거)을 락이 없앤다는 것이 패킷으로 확인된다.
- `BAD_STATEID`도 함께 0이 되었다. 락 없음에서 나온 `BAD_STATEID`는 이미 지워진 stateid에 다시 보낸 CLOSE였고(5절), 락으로 사라진다는 점에서 OPEN/CLOSE 겹침과 관련이 있어 보인다.
- 파일: `results/capture-20261217-172142.pcap` ~ `capture-20261217-172247.pcap` (6개), 지연 측정: `results/measure-20261217-171628.json` ~ `measure-20261217-172107.json` (10개). 모두 `.gitignore` 대상이다.

### 해석과 한계

- 서버가 Linux nfsd라서 낡은 CLOSE는 거절되고, 락이 없어도 지연이나 멈춤이 생기지 않는다. 그래서 지연 지표로는 차이가 없고, 효과는 낡은 CLOSE가 사라지는 것으로만 보인다.
- 지연 비교(8스레드/30초)와 패킷 비교(4스레드/3초)는 조건이 다르다. 반복 횟수도 5회와 3회로 적다.
- 락은 파이썬 `threading.Lock` 1,024개이며 한 프로세스 안에서만 작동한다. 사례의 Java `ReentrantLock` 설계와 같지만 같은 구현은 아니다.
- 한 노드에 프로세스(파드)가 여러 개인 경우는 다루지 않았다. 같은 마운트에서 측정기 프로세스를 2개 동시에 실행하면 시험할 수 있어 보이나 하지 않았다.
- 집계는 일회용 파이썬 코드로 했고 레포에는 넣지 않았다.

## 7. 2단계 가능성 조사 (2026-12-17)

목표는 "낡은 CLOSE를 `OK`로 받아 주는 서버"로 사례의 조건 2, 3번을 재현할 수 있는지 따져 보는 것이다. 코드를 읽어서 판단한 것이며 실제로 돌려 보지는 않았다. 내려받은 소스는 읽기만 했고 실행하지 않았다.

### 서버 후보: go-nfs

- 저장소: `github.com/willscott/go-nfs`. README는 NFSv3만 명시하지만 About에는 "NFSv3/v4"가 적혀 있고, `nfs4_*.go` 파일들(`nfs4_onopen.go`, `nfs4_onclose.go`, `nfs4_state.go` 등)이 있다.
- 열린 이슈 #161 "Interest in NFSv4.0, byte-range locking and concurrent request handling?"(2026-09-18)이 있다. 닫힌 PR과 이슈는 확인하지 않았다.
- NFSv4.0이 들어온 커밋은 `45694e3`(2026-09-22)다.
- 낡은 seqid를 거절하는 수정은 `4aab2bf`(2026-12-06, 작성자 Seunghun Shin, "nfs4: reject CLOSE/OPEN_DOWNGRADE/LOCK/LOCKU with an old stateid seqid")에서 들어갔다. 커밋 메시지는 "stateid를 `Other` 필드로만 찾아서 낡은 seqid가 받아들여졌고, CLOSE의 경우 클라이언트가 방금 받은 open을 지워 버렸다"고 설명한다.
- 수정 직전(`4aab2bf^`)의 `close()`는 `findLocked`(Other 필드만 비교)를 쓰므로, 낡은 seqid의 CLOSE를 받아 주고 상태를 지운다. 현재 최신 코드는 수정된 상태다.
- 이 커밋 작성자가 사례 글의 저자와 같은 사람인지는 확인하지 않았다.
- 세션 관련 코드(`EXCHANGE_ID`, `CREATE_SESSION`, `SEQUENCE`)는 없고, `nfs4.go:235`에 minor version이 0이 아닌 요청을 따로 다루는 분기가 있다(본문은 읽지 않았다). NFSv4.0만 지원하는 것으로 보인다.
- 빌드하려면 Go 1.25 이상이 필요하다(`go.mod`). Mac에는 Go가 없다.

### 클라이언트 커널: 5초 대기 코드

`nfs_set_open_stateid_locked()`의 `schedule_timeout(5*HZ)`를 `raw.githubusercontent.com`의 `torvalds/linux` 태그별 `fs/nfs/nfs4proc.c`에서 확인했다.

| 커널 | deadline 없는 `schedule_timeout(5*HZ)` |
|---|---|
| v5.4, v6.1, v6.6, v6.8, v6.12, v6.17, v6.18 | 있음 |
| master | 없음 (`deadline = jiffies + 5 * HZ`를 한 번만 계산) |

- 수정은 v6.18 이후 master에 있다. 정확한 커밋과 릴리스 버전은 찾지 못했다.
- 실습 VM의 커널은 6.8.0-155로, 메인라인 v6.8 기준으로는 수정이 없다. Ubuntu가 따로 백포트했는지는 확인하지 않았다.
- v5.15와 v6.14 소스는 요청 제한(429)으로 받지 못해 확인하지 못했다.
- v6.8 코드 1724~1726행: `/* Rely on seqids for serialisation with NFSv4.0 */`, `if (!nfs4_has_session(...)) break;`. 5초 대기 루프는 **세션이 있는 NFSv4.1 이상에서만** 돈다.

### 판단

| 사례의 조건 | go-nfs(4.0) + 6.8 클라이언트 |
|---|---|
| 1. 같은 파일 OPEN/CLOSE 겹침 | 가능 |
| 2. 서버가 낡은 CLOSE를 OK로 받아 줌 | 가능 (`4aab2bf^`) |
| 3. 클라이언트가 안 올 seqid를 5초씩 대기 | 불가능 (4.0은 이 루프를 타지 않음) |

- go-nfs로는 조건 2까지만 볼 수 있고, 사례의 9~28초 멈춤은 재현되지 않는다. 서버가 낡은 CLOSE를 받아 주면 4.0 클라이언트가 어떻게 반응하는지는 모른다.
- 4.1 이상 서버로 3조건을 모두 재현하려면 Linux nfsd를 고치거나 4.1을 지원하는 다른 서버(예: NFS-Ganesha)가 낡은 CLOSE를 받아 주는지 알아봐야 한다. Ganesha의 동작은 조사하지 않았다.

### 출처

- go-nfs 저장소를 내려받아 소스와 커밋 이력을 읽었다: https://github.com/willscott/go-nfs
- 커널 소스: https://github.com/torvalds/linux (`fs/nfs/nfs4proc.c`)
- 커널 수정 커밋 자체는 확인하지 못했다. SUSE 패치 사본(https://code.opensuse.org/kernel/kernel-source/blob/SLE12-SP5/f/patches.kabi/NFSv4-Fix-OPEN-CLOSE-race-FIX.patch)은 검색 결과로만 보았고 본문은 읽지 못했다.

## 8. 현재 상태와 다음 단계

| 단계 | 상태 |
|---|---|
| VM 2대 생성 | 완료 |
| NFS export와 NFSv4 마운트 | 완료 |
| open/close 지연 측정 스크립트 | 완료 |
| 경로별 락 적용 전후 비교 | 완료(지연 5회, 패킷 3회). 지연 차이는 구분 불가, `OLD_STATEID`는 490~534건에서 0건으로 감소 |
| stateid/seqid 패킷 확인 | 완료(1회 캡처). 낡은 CLOSE가 `OLD_STATEID`로 거절됨 |
| stale CLOSE 서버로 재현(선택) | 시도함. 수정 전 go-nfs(NFSv4.0)로는 낡은 CLOSE가 생기지 않아 재현하지 못했다. 조건 3(멈춤)은 4.1 이상 서버가 필요하다. `doc/experiments.md` 7절 |
| 개선 방식 비교(프로세스 분리, 핸들 재사용, delegation, 락 범위, 락 대기 제한) | 완료. `doc/experiments.md` 2~6절 |
| 네트워크 지연 아래 비교 | 완료(요청 방향 20ms 고정). `doc/experiments.md` 5-b절 |
| bpftrace로 `OLD_STATEID` 세기 | 완료. 패킷 캡처와 4회 모두 일치. `doc/experiments.md` 8절 |

### 미확인 사항

- 클라이언트 커널 6.8.0-155에 "대기가 깨어날 때마다 5초가 리셋되는" 동작의 수정이 포함되어 있는지. 메인라인 v6.8에는 없다(7절). Ubuntu의 백포트 여부는 미확인이다.
- 5초 리셋 수정의 커밋과 처음 들어간 릴리스 버전.
- `nfs4_open_stateid_update_wait` 이벤트가 이번 측정 중 실제로 발생했는지. 어떤 측정에서도 1초를 넘는 open은 없었지만, 이 이벤트를 직접 걸어 본 적은 없다.
- 거절된 CLOSE 뒤에 커널 클라이언트가 어떻게 처리하는지(재시도 여부). 모든 `BAD_STATEID`가 이미 `OK`로 닫힌 stateid에 대한 CLOSE였다는 것까지만 확인했다.
- 락을 걸었을 때 서버로 나가는 CLOSE가 약 24~26% 적은 이유(5절, 6절, `doc/experiments.md` 2절에서 반복해서 관찰됨).
- 낡은 CLOSE를 `OK`로 받아 주는 서버에서 안전성 게이트가 실제로 경고하는지(`doc/experiments.md` 7절에서 시험하지 못했다).
- (확인됨) 서버가 Linux nfsd일 때 낡은 CLOSE는 `OLD_STATEID`로 거절된다. 5절 참고.

## 9. 개선 실험 요약

실험 순서와 조건, 표는 [`experiments.md`](experiments.md)에 있다. 아래는 같은 조건(8스레드, 파일 4개, 3초, 각 3회)에서 비교한 요약이다. 이 환경의 서버는 Linux nfsd라 낡은 CLOSE가 `OLD_STATEID`로 거절되어 **멈춤은 어떤 조건에서도 나타나지 않았다**(1초 초과 open 0건). 따라서 아래 비교는 모두 낡은 CLOSE 비율, 서버로 나간 OPEN/CLOSE 수, 지연 같은 대리 지표다. "멈춤이 사라졌다"는 결론은 낼 수 없다.

| 방식 | 낡은 CLOSE 비율(CLOSE 대비) | 서버로 나간 OPEN | 대가 / 관찰 |
|---|---|---|---|
| 락 없음 (기준선) | 21.1% | 12,212 | |
| 프로세스 안 락, 1프로세스×8스레드 | 0.0% | 11,860 | 락 대기 포함 open p99 0.39 → 0.66ms |
| 프로세스 안 락, 2프로세스×4스레드 | 11.9% | 12,095 | 프로세스를 나누면 락이 서로를 막지 못해 되살아남. 프로세스 수를 1·2·3·4·8로 바꿔도 다른 프로세스 쌍의 비율에 따라 0 → 12.4 → 16.7 → 18.8 → 22.6%로 예측과 일치 |
| 핸들 재사용(유휴 2ms / 1,000ms) | 0.0% | 160 / 4 | 앱 설계 변경이 필요. 파일을 바꾸는 쓰기나 다른 클라이언트와의 일관성은 측정하지 않음 |
| delegation 켬 | 0.0% | 0~6 | 클라이언트 1대에서만 확인. 위임 회수는 측정하지 않음 |

| 조건 | 관찰 |
|---|---|
| 락 안에서 느린 open (인위적 지연, 5-a) | 락 범위를 파일별(스트라이프 1,024)로 하면 다른 파일의 open p99 1.1ms, 전역 락 하나면 93.6ms. 단, 어느 쪽이든 처리량은 크게 줄었다(파일별 락에서 스레드 시간의 55%가 대기, 그 97%가 느린 파일 하나의 락 앞). 지정한 50ms가 실제로는 약 200ms로 동작해 절대값 해석은 조심해야 한다 |
| 요청 방향 20ms 지연 (5-b) | 낡은 CLOSE 53% → 락 적용 시 0%. 대가로 처리량 44% 감소, 락 대기 포함 open p99 152 → 440ms |
| 락 대기 100ms 제한(6, 20ms 지연) | `fail`/`retry`는 낡은 CLOSE 0% 유지. `fail`은 시도의 약 3분의 1을 실패 처리, `retry`는 지연이 줄지 않음. 락 없이 진행(`unsafe`)은 24%로 되살아나므로 쓰지 않는다 |
| 낡은 CLOSE를 받아 주는 서버(7) | 수정 전 go-nfs(NFSv4.0)에서는 낡은 CLOSE 자체가 생기지 않아 게이트를 시험하지 못했다 |
| bpftrace(8) | `nfs4_close` 트레이스포인트의 오류 코드별 개수가 패킷 캡처와 4회 모두 일치 |

### 이 실험에서 하지 못한 것

- 멈춤(5초 단위 대기, 9초 이상 지연)의 재현과 제거. 서버가 표준대로 거절하는 환경에서는 일어나지 않았다.
- NFSv4.1 이상에서 낡은 CLOSE를 받아 주는 서버. go-nfs에는 4.1 코드가 없다.
- 클라이언트 2대 이상, 실제 NAS, 실제 트래픽 패턴. 위 표의 이득은 파일 4개를 8스레드가 계속 두드리는 합성 부하에서의 값이다.
- 지연 비교는 잡음이 커서(최대 지연이 같은 조건에서도 1ms대~50ms대) 큰 차이만 의미가 있다.
