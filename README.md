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

### 2단계 (선택): 재현

낡은 CLOSE를 받아 주는 서버가 필요합니다. go-nfs는 NFSv4.0만 지원하며, 수정 이전 버전(`4aab2bf^`)이 낡은 CLOSE를 받아 줍니다. 클라이언트의 5초 대기는 NFSv4.1 이상에서만 돌기 때문에, go-nfs로는 사례의 조건 2까지만 재현할 수 있고 멈춤(조건 3)은 재현되지 않습니다. 5초 리셋 수정은 v6.18 이후 master에 있어서, 6.8 커널은 수정 이전 코드입니다. 실험마다 `uname -r`을 기록합니다. 자세한 조사 내용은 [`doc/lab-notes.md`](doc/lab-notes.md) 7절을 참고하세요.

## 진행 상황

- [x] Multipass 설치
- [x] VM 2대 생성 스크립트
- [x] NFS export / 마운트 스크립트
- [x] open/close 지연 측정 스크립트
- [x] stateid/seqid 패킷 캡처 및 분석 스크립트
- [x] 경로별 락 적용 전후 비교 (지연, 패킷)
- [ ] (선택) stale CLOSE 서버 재현
