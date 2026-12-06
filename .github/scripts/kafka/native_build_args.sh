#!/bin/bash
# native 模式 (kafka_mode=native) build ducker image 時要帶的 build arg。
# kafka-e2e workflow 和本機的 kafka/test-kafka-e2e.sh 共用。
#
# 用法: native_build_args.sh <kafka 目錄>
#   stdout 印要放進 DOCKER_BUILD_ARGS 的內容 (不需要時是空的)，說明印到 stderr。
#
# tests/docker/Dockerfile 的 GRAALVM_URL 預設寫死 linux-aarch64，在 x86_64 的機器上 native-image 會
# Exec format error。這裡沿用 Dockerfile 裡的版本，只把架構換成這台機器的。
# 使用者自己在 DOCKER_BUILD_ARGS 帶了 GRAALVM_URL 時照用，不覆蓋。

kafka_dir="${1:?用法: native_build_args.sh <kafka 目錄>}"
dockerfile="$kafka_dir/tests/docker/Dockerfile"
ducker="$kafka_dir/tests/docker/ducker-ak"

if [[ "${DOCKER_BUILD_ARGS:-}" == *GRAALVM_URL=* ]]; then
    echo "native: DOCKER_BUILD_ARGS 已經有 GRAALVM_URL，照用" >&2
    echo "$DOCKER_BUILD_ARGS"
    exit 0
fi

case "$(uname -m)" in
    x86_64|amd64)  arch=x64 ;;
    aarch64|arm64) arch=aarch64 ;;
    *) echo "native: 不認得的架構 $(uname -m)，GRAALVM_URL 用 Dockerfile 的預設值" >&2; echo "${DOCKER_BUILD_ARGS:-}"; exit 0 ;;
esac

default_url=$(sed -n 's/^ARG GRAALVM_URL="\{0,1\}\([^"]*\)"\{0,1\}[[:space:]]*$/\1/p' "$dockerfile" 2>/dev/null | head -n1)
if [ -z "$default_url" ]; then
    echo "native: $dockerfile 沒有 ARG GRAALVM_URL，不帶 build arg" >&2
    echo "${DOCKER_BUILD_ARGS:-}"
    exit 0
fi

url=$(sed -E "s/linux-(aarch64|x64|amd64)/linux-$arch/" <<< "$default_url")
if [ "$url" = "$default_url" ]; then
    echo "native: Dockerfile 預設的 GraalVM 已經是 linux-$arch" >&2
    echo "${DOCKER_BUILD_ARGS:-}"
    exit 0
fi

# 舊分支的 ducker-ak 不讀 DOCKER_BUILD_ARGS，帶了也沒用
if ! grep -q 'DOCKER_BUILD_ARGS' "$ducker" 2>/dev/null; then
    echo "native: ⚠️  這個分支的 ducker-ak 不讀 DOCKER_BUILD_ARGS，GraalVM 會是 Dockerfile 預設的架構，native-image 可能跑不起來" >&2
fi

echo "native: GraalVM 改用 linux-$arch ($url)" >&2
echo "${DOCKER_BUILD_ARGS:+$DOCKER_BUILD_ARGS }--build-arg GRAALVM_URL=$url"
