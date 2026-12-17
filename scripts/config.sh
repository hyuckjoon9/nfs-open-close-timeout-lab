#!/usr/bin/env bash
# 모든 스크립트가 source 하는 공통 설정. 환경변수로 덮어쓸 수 있다.
SERVER_NAME="${SERVER_NAME:-nfs-server}"
CLIENT_NAME="${CLIENT_NAME:-nfs-client}"
UBUNTU_IMAGE="${UBUNTU_IMAGE:-24.04}"
VM_CPUS="${VM_CPUS:-2}"
VM_MEMORY="${VM_MEMORY:-2G}"
VM_DISK="${VM_DISK:-10G}"

# multipass list/info 의 CSV 열 순서는 버전마다 달라서 헤더 이름으로 열을 찾는다.
# 열을 못 찾으면 잘못된 값을 내지 않고 실패한다.

# vm_state NAME: 존재하는 VM이면 상태(Running, Stopped, Deleted ...)를 출력, 없으면 빈 문자열.
vm_state() {
  multipass list --format csv | awk -F, -v n="$1" '
    NR==1 { for (i=1;i<=NF;i++) { if ($i=="Name") a=i; if ($i=="State") b=i }
            if (!a || !b) exit 2; next }
    $a==n { print $b }'
}

# vm_ip NAME: IPv4 주소 출력.
vm_ip() {
  multipass info "$1" --format csv | awk -F, '
    NR==1 { for (i=1;i<=NF;i++) if (tolower($i)=="ipv4") c=i
            if (!c) exit 2; next }
    NR==2 { print $c }'
}

# --- NFS 설정 ---
NFS_EXPORT_DIR="${NFS_EXPORT_DIR:-/srv/nfs/share}"   # 서버가 내보내는 디렉터리
MOUNT_POINT="${MOUNT_POINT:-/mnt/nfs}"               # 클라이언트 마운트 지점
NFS_VERS="${NFS_VERS:-4.2}"                          # 마운트 시 요청할 NFSv4 마이너 버전
# 마운트 옵션: 커널의 재시도/대기 동작에 영향을 주므로 명시한다.
MOUNT_OPTS="${MOUNT_OPTS:-vers=${NFS_VERS},proto=tcp,hard,timeo=600,retrans=2}"

# delegation(열기 상태 위임)을 켜 두면 클라이언트가 open/close를 서버에 알리지 않고 로컬에서 처리해
# OPEN/CLOSE 경합 자체가 생기지 않는다. 실험에서는 기본으로 끈다(off). on 이면 서버 기본값을 따른다.
NFS_DELEGATIONS="${NFS_DELEGATIONS:-off}"
