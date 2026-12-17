# nfs-open-close-timeout-lab

NFSv4에서 같은 파일을 몇 ms 간격으로 열고 닫을 때 생기는 **낡은 CLOSE(stale CLOSE)** 를 Multipass VM 두 대에서 만들고, 락·핸들 재사용·delegation 같은 개선 방식의 효과와 대가를 비교하는 실습 레포입니다.

> **멈춤(타임아웃)은 재현하지 못했습니다.** 실험 서버가 Linux nfsd라서 낡은 CLOSE를 표준대로 `NFS4ERR_OLD_STATEID`로 즉시 거절합니다. 그래서 모든 비교는 낡은 CLOSE 비율, 서버로 나간 OPEN/CLOSE 수, 지연 같은 **대리 지표**로 했습니다. "타임아웃이 사라졌다"는 결론은 내지 않습니다.

## 출처와 배경

- 원글: [토스 기술 블로그 - NFS open/close 타임아웃](https://toss.tech/article/nfs-open-close-timeout)
- 정리글: [velog - toss-nfs-open-close-timeout-review](https://velog.io/@revo3325/toss-nfs-open-close-timeout-review)

배경 설명은 velog 정리글을 기준으로 썼고, 원글과의 대조는 하지 않았습니다. 사례에서는 NFS 마운트 파일의 `open()`이 간헐적으로 멈춰 9초 타임아웃(HTTP 500)이 발생했습니다. 아래 세 조건이 동시에 맞을 때 생깁니다.

1. 같은 pod에서 같은 파일의 OPEN과 CLOSE가 몇 ms 간격으로 엇갈린다.
2. NAS가 이미 지난 seqid의 CLOSE를 거절하지 않고 OK로 받아 준다. RFC 8881 §8.2.2는 `NFS4ERR_OLD_STATEID`를 요구한다.
3. 커널 클라이언트가 오지 않을 seqid 응답을 기다리고, 대기가 깨어날 때마다 5초 타임아웃이 리셋된다.

해결은 경로 해시 기반 1,024개 `ReentrantLock`으로 pod 안의 open/close를 한 번에 하나씩만 실행되도록 줄 세우는 것이었고, 노드당 pod가 1개일 때만 유효합니다. 이 레포는 이 사례를 똑같이 재현하는 것보다, 해법의 한계와 다른 개선 방식을 실험으로 따져 보는 데 목적을 둡니다.

## 주요 결과

같은 조건(스레드 8개, 파일 4개, 3초, 조건당 3회 반복)에서 비교한 값입니다. 자세한 조건과 표는 [`doc/experiments.md`](doc/experiments.md)에 있습니다.

| 방식 | 낡은 CLOSE 비율(CLOSE 대비) | 서버로 나간 OPEN | 비고 |
|---|---|---|---|
| 락 없음 (기준선) | 21.1% | 12,212 | 서버가 모두 `OLD_STATEID`로 거절 |
| 프로세스 안 락, 1프로세스 × 8스레드 | 0.0% | 11,860 | |
| 프로세스 안 락, 2프로세스 × 4스레드 | 11.9% | 12,095 | 프로세스를 나누면 락이 서로를 막지 못함 |
| 핸들 재사용 | 0.0% | 4 ~ 160 | 앱 설계 변경 필요. 일관성 비용은 측정 못 함 |
| delegation 켬 | 0.0% | 0 ~ 6 | 클라이언트 1대에서만 확인 |

| 조건 | 관찰 |
|---|---|
| 요청 방향 20ms 지연(`tc netem`) | 낡은 CLOSE 53% → 락을 걸면 0%. 대신 처리량 44% 감소, 락 대기 포함 open p99 152ms → 440ms |
| 락 안의 인위적 지연 | 락 범위를 파일별로 나누면 다른 파일 open p99가 1.1ms, 전역 락 하나면 93.6ms. 처리량은 어느 쪽이든 크게 감소 |
| 락 대기 100ms 제한(tryLock) | 실패 처리·재시도는 낡은 CLOSE 0% 유지, **락 없이 진행하면 24%로 되살아남** |
| `bpftrace` 관측 | `nfs4_close`의 응답 코드별 개수가 패킷 캡처와 4회 모두 일치 |
| 낡은 CLOSE를 받아 주는 서버(수정 전 go-nfs, NFSv4.0) | 낡은 CLOSE 자체가 생기지 않아 안전성 게이트를 시험하지 못함 |

## 한계

- 멈춤(5초 단위 대기, 9초 이상 지연)을 재현하지 못했습니다. 어떤 조건에서도 1초를 넘는 `open()`이 없었습니다.
- 낡은 CLOSE를 받아 주는 NFSv4.1+ 서버를 구하지 못했습니다. go-nfs는 NFSv4.0만 지원하고, 클라이언트의 5초 대기 루프는 4.1 이상에서만 돕니다. 이 서버로는 안전성 게이트(낡은 CLOSE에 `OK` 응답)가 실제로 경고하는지도 확인하지 못했습니다.
- 클라이언트 1대, 합성 부하(파일 4개를 스레드 8개가 반복)입니다. 실제 NAS나 실제 트래픽 패턴에서의 값이 아닙니다.
- 지연 비교는 잡음이 커서 큰 차이만 의미가 있습니다. 이 VM에서는 `sleep`이 5ms 이상에서 3~6배 길게 잡히는 현상이 있어, 인위적 지연 실험은 절댓값이 아니라 조건 간 상대 비교로만 읽어야 합니다.
- 클라이언트 커널은 6.8.0-155이며, 5초 리셋 수정(v6.18 이후 master)은 포함되어 있지 않습니다. Ubuntu의 백포트 여부는 확인하지 못했습니다.

## 환경과 준비물

- Mac(Apple Silicon), [Multipass](https://multipass.run) 1.17.2, Python 3, Wireshark(`tshark`, 패킷 분석용)
- VM: `nfs-server`, `nfs-client` (Ubuntu 24.04, 2 CPU / 2G / 10G). 클라이언트는 NFSv4.2로 마운트하고, 서버의 delegation은 기본적으로 끕니다(`fs.leases-enable=0`).
- `multipass exec`는 stderr를 `/dev/null`로 돌리면 CPU 100%로 멈춥니다(1.17.2에서 재현). 스크립트를 고칠 때 `2>/dev/null`을 쓰지 마세요.

## 사용법

```bash
cd scripts
./01-create-vms.sh          # VM 2대 생성
./02-setup-server.sh        # NFS 서버 설정 (delegation 켜기: NFS_DELEGATIONS=on ./02-setup-server.sh)
./03-mount-client.sh        # 클라이언트에서 NFSv4 마운트

./04-measure.sh --lock none                       # 지연 측정 (락 없음)
./04-measure.sh --lock striped --procs 2          # 프로세스 안 락, 2프로세스
./04-measure.sh --mode reuse --reuse-idle-ms 2    # 핸들 재사용
./05-capture.sh --label nolock --lock none        # 측정 + 패킷 캡처 + 분석 (results/run-*.json)
./06-netem.sh on 20                               # NFS 포트(2049) 송신에만 20ms 지연 (끄기: ./06-netem.sh off)
./07-trace-oldstateid.sh                          # bpftrace로 응답 코드별 개수 확인

python3 lib/summarize_runs.py --labels nolock,... --markdown   # 반복 실행 요약(평균 [최소~최대])
./99-destroy-vms.sh         # VM 삭제
```

`results/`(측정 결과, pcap)는 `.gitignore` 대상입니다.

## 스크립트

| 스크립트 | 용도 |
|---|---|
| `scripts/01-create-vms.sh`, `99-destroy-vms.sh` | VM 생성, 삭제 |
| `scripts/02-setup-server.sh`, `03-mount-client.sh` | NFS 서버 설정, 클라이언트 마운트 |
| `scripts/04-measure.sh` | open/close 부하와 지연 측정 (`--lock`, `--procs`, `--mode reuse`, `--lock-timeout-ms`, `--slow-open-ms` 등) |
| `scripts/05-capture.sh` | 측정 + 패킷 캡처 + 분석을 한 번에 실행하고 기록 |
| `scripts/06-netem.sh` | 클라이언트에서 NFS 포트(2049)로 나가는 패킷에만 지연 추가/제거 |
| `scripts/07-trace-oldstateid.sh` | `bpftrace`로 `nfs4_close` 응답 코드별 개수 확인 |
| `scripts/lib/` | 벤치(`openclose_bench.py`), pcap 분석(`analyze_pcap.py`), 요약(`summarize_runs.py`) |

## 문서

- [`doc/lab-notes.md`](doc/lab-notes.md): 환경, 도구, 만난 문제, 기준선 측정, 패킷 캡처, 2단계(재현) 가능성 조사, 개선 실험 요약(9절)
- [`doc/experiments.md`](doc/experiments.md): 실험별 조건·결과·한계 (지표 정의, 프로세스 분리, 핸들 재사용, delegation, 락 안 지연, 네트워크 지연, tryLock, go-nfs, bpftrace)

## 진행 상황

- [x] Multipass 환경, NFS export/마운트 스크립트
- [x] open/close 지연 측정, stateid/seqid 패킷 캡처 및 분석
- [x] 낡은 CLOSE 분류(확정/후보/판정 불가)와 반복 실행 요약
- [x] 락 전후 비교, 프로세스 분리 실험(프로세스 안 락의 한계)
- [x] 핸들 재사용, delegation 비교
- [x] 락 안 지연, 네트워크 지연(`tc netem`) 아래 락 비교
- [x] 락 대기 제한(OPEN 한정) 비교
- [x] `bpftrace`로 `OLD_STATEID` 세기
- [x] (선택) 수정 전 go-nfs(NFSv4.0)로 낡은 CLOSE 서버 재현 시도: 재현하지 못함
- [ ] (미해결) 낡은 CLOSE를 받아 주는 NFSv4.1+ 서버에서의 멈춤 재현 및 개선 효과 확인
