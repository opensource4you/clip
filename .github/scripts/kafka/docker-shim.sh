#!/usr/bin/env bash
# 3.9 到 4.1 的 ducker-ak 只會呼叫 docker，e2e runner 上只有 rootless podman。
# run 的參數照 trunk ducker-ak 對 podman 的處理（KAFKA-19745）調整：
# - 拿掉 --memory-swappiness，podman 在 cgroups v2 上不支援
# - 加上 --userns=keep-id，容器裡的 ducker 才寫得進掛載的 kafka 目錄

if [[ "${1:-}" == run ]]; then
  shift
  args=()
  while (( $# )); do
    case "$1" in
      --) args+=("$@"); break ;;
      --memory-swappiness=*) ;;
      *) args+=("$1") ;;
    esac
    shift
  done
  exec podman run --userns=keep-id "${args[@]}"
fi

exec podman "$@"
