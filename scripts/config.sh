#!/usr/bin/env bash
# 모든 스크립트가 source 하는 공통 설정. 환경변수로 덮어쓸 수 있다.
SERVER_NAME="${SERVER_NAME:-nfs-server}"
CLIENT_NAME="${CLIENT_NAME:-nfs-client}"
UBUNTU_IMAGE="${UBUNTU_IMAGE:-24.04}"
VM_CPUS="${VM_CPUS:-2}"
VM_MEMORY="${VM_MEMORY:-2G}"
VM_DISK="${VM_DISK:-10G}"
