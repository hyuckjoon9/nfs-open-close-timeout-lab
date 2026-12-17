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
- 위 이벤트가 stateid 갱신 대기 로직에 해당하는지는 이름으로 짐작한 것이고 미확인이다.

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

### CSV 열 위치가 바뀜

- `multipass info --format csv`에서 IP를 3번째 열로 읽었더니 `zone1`이 나왔다. 이 버전(1.17.2)에는 `Zone` 열이 있어 `Ipv4` 열 위치가 바뀌어 있었다.
- 대응: 헤더 이름으로 열을 찾는다.

### `echo "$(cmd)"`가 `set -e`에서 실패를 삼킴

- `echo "ip: $(vm_ip ...)"` 형태는 `vm_ip`가 실패해도 종료 코드가 `echo`의 것(0)이 되어 스크립트가 계속 진행된다.
- 대응: 값을 먼저 변수에 대입하고 출력한다.

## 4. 현재 상태와 다음 단계

| 단계 | 상태 |
|---|---|
| VM 2대 생성 | 완료 |
| NFS export와 NFSv4 마운트 | 완료 |
| open/close 지연 측정 스크립트 | 미착수 |
| 경로별 락 적용 전후 비교 | 미착수 |
| stale CLOSE 서버로 재현(선택) | 미착수 |

### 미확인 사항

- 클라이언트 커널 6.8.0-155에 "대기가 깨어날 때마다 5초가 리셋되는" 동작의 수정이 포함되어 있는지.
- go-nfs가 NFSv4를 지원하는지.
- 서버가 Linux nfsd이므로 낡은 CLOSE는 `OLD_STATEID`로 거절될 것으로 예상한다. 이 예상은 아직 측정으로 확인하지 않았다.
