# nfs-open-close-timeout-lab

NFSv4 open/close 경합으로 생기는 타임아웃을 Multipass Ubuntu 환경에서 재현하고 분석하는 실습 레포.

## 출처

- 원글: [토스 기술 블로그 - NFS open/close 타임아웃](https://toss.tech/article/nfs-open-close-timeout)
- 정리글: [velog - toss-nfs-open-close-timeout-review](https://velog.io/@revo3325/toss-nfs-open-close-timeout-review)

> 이 레포의 배경 설명은 velog 정리글을 기준으로 썼습니다. 원글(toss.tech)과의 대조는 아직 하지 않았습니다.

## 배경 (velog 글 기준)

NFS 마운트 파일의 `open()`이 간헐적으로 멈춰 9초 타임아웃(HTTP 500)이 발생했습니다. NAS 지표는 정상이었습니다. 아래 세 조건이 동시에 맞을 때 생깁니다.

1. 같은 pod에서 같은 파일의 OPEN과 CLOSE가 몇 ms 간격으로 엇갈린다.
2. NAS가 이미 지난 seqid의 CLOSE를 거절하지 않고 OK로 받아 준다. RFC 8881 §8.2.2는 `NFS4ERR_OLD_STATEID`를 요구한다.
3. 커널 클라이언트가 오지 않을 seqid 응답을 기다리고, 대기가 깨어날 때마다 5초 타임아웃이 리셋된다.

해결은 경로 해시 기반 1,024개 `ReentrantLock`으로 pod 안의 open/close를 직렬화하는 것이었습니다. 노드당 pod가 1개일 때만 유효합니다.

## 실습 계획

환경: Mac(Apple Silicon)에서 Multipass Ubuntu VM 2대(NFS 서버, 클라이언트).

### 1단계: 관찰

- 다중 스레드 open/close 경합 스크립트로 최대 지연을 측정합니다.
- `strace -T`, `nfsstat`, `/proc/self/mountstats`, `tcpdump`(2049)로 stateid/seqid를 확인합니다.
- 경로별 락 적용 전후의 꼬리 지연을 비교합니다.

Linux `nfsd`는 표준대로 `OLD_STATEID`로 거절하므로 이 단계에서 버그가 재현되지 않는 것이 정상입니다. velog 글에서도 Linux nfsd는 낡은 CLOSE를 모두 거절했다고 합니다. 이 단계는 정상 동작의 기준선을 잡는 용도입니다.

### 2단계 (선택): 재현 시도

낡은 CLOSE를 받아 주는 서버가 필요합니다. go-nfs는 NFSv4.0만 지원하며, 수정 이전 버전(`4aab2bf^`)이 낡은 CLOSE를 받아 줍니다. 클라이언트의 5초 대기는 NFSv4.1 이상에서만 돌기 때문에, go-nfs로는 멈춤(조건 3)을 재현할 수 없습니다. 실제로 수정 전 go-nfs를 서버로 NFSv4.0 마운트해 보았지만, 4.0에서는 클라이언트가 open-owner의 요청을 직렬화해 낡은 CLOSE가 생기지 않았습니다. 5초 리셋 수정은 v6.18 이후 master에 있어서, 6.8 커널은 수정 이전 코드입니다. 실험마다 `uname -r`을 기록합니다. 조사 내용은 [`doc/lab-notes.md`](doc/lab-notes.md) 7절, 시도 결과는 [`doc/experiments.md`](doc/experiments.md) 7절을 참고하세요.

### 3단계: 개선 방식 비교

멈춤이 재현되지 않으므로, 낡은 CLOSE 비율, 서버로 나간 OPEN/CLOSE 수, 지연을 대리 지표로 방식별 효과와 대가를 비교합니다. 안전성 게이트(낡은 CLOSE에 `OK` 응답)가 0인지도 함께 봅니다.

- 프로세스를 나눴을 때 프로세스 안 락의 한계
- 핸들 재사용, delegation
- 락 안의 지연과 네트워크 지연(`tc netem`, 포트 2049만) 아래에서의 락 범위 비용
- 락 대기 제한(OPEN만 제한, CLOSE는 항상 대기)
- `bpftrace`로 `OLD_STATEID`를 세는 가벼운 관측

조건과 결과는 [`doc/experiments.md`](doc/experiments.md), 요약은 [`doc/lab-notes.md`](doc/lab-notes.md) 9절에 있습니다. 서버가 표준대로 거절하는 환경이라 "멈춤이 사라졌다"는 결론은 내지 못했습니다.

### 스크립트

| 스크립트 | 용도 |
|---|---|
| `scripts/01-create-vms.sh`, `99-destroy-vms.sh` | VM 생성, 삭제 |
| `scripts/02-setup-server.sh`, `03-mount-client.sh` | NFS 서버 설정(`NFS_DELEGATIONS=on` 지원), 클라이언트 마운트 |
| `scripts/04-measure.sh` | open/close 부하와 지연 측정 (`--lock`, `--procs`, `--mode reuse`, `--lock-timeout-ms` 등) |
| `scripts/05-capture.sh` | 측정 + 패킷 캡처 + 분석을 한 번에 실행하고 `results/run-*.json`에 기록 |
| `scripts/06-netem.sh` | 클라이언트에서 NFS 포트(2049)로 나가는 패킷에만 지연 추가/제거 |
| `scripts/07-trace-oldstateid.sh` | `bpftrace`로 `nfs4_close` 응답 코드별 개수 확인 |
| `scripts/lib/summarize_runs.py` | 반복 실행 결과를 라벨별 평균 [최소~최대]로 요약 |

## 진행 상황

- [x] Multipass 설치
- [x] VM 2대 생성 스크립트
- [x] NFS export / 마운트 스크립트
- [x] open/close 지연 측정 스크립트
- [x] stateid/seqid 패킷 캡처 및 분석 스크립트
- [x] 경로별 락 적용 전후 비교 (지연, 패킷)
- [x] 낡은 CLOSE 분류(확정/후보/판정 불가)와 반복 실행 요약
- [x] 프로세스 분리 실험(프로세스 안 락의 한계)
- [x] 핸들 재사용, delegation 비교
- [x] 락 안 지연, 네트워크 지연(`tc netem`) 아래 락 비교
- [x] 락 대기 제한(OPEN 한정) 비교
- [x] bpftrace로 `OLD_STATEID` 세기
- [x] (선택) stale CLOSE 서버 재현 시도: 수정 전 go-nfs(NFSv4.0)에서는 낡은 CLOSE가 생기지 않아 재현하지 못함
- [ ] (미해결) 낡은 CLOSE를 받아 주는 NFSv4.1+ 서버에서의 멈춤 재현 및 개선 효과 확인
