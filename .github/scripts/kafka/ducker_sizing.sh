#!/bin/bash
# 決定 ducker-ak 的容器數 (KAFKA_NUM_CONTAINERS) 和 ducktape 的 --max-parallel。
# kafka-e2e workflow 和本機的 kafka/test-kafka-e2e.sh 共用，調係數只改這裡。
#
# 用法: ducker_sizing.sh [容器數] [max-parallel]
#   參數省略或給空字串的才自動算，有給的照用。
#   stdout 印一行 "<容器數> <max-parallel>"，算式印到 stderr。
#   要在關掉舊的 ducker 容器之後才呼叫，不然它們占的記憶體會被算成不可用。
#
# 容器數 = min((可用記憶體 - 預留) / 每個容器估的記憶體, CPU 核心數 x 1.5)，至少 MIN_CONTAINERS
# max-parallel = min(容器數 - 1, CPU 核心數)。ducker01 只跑 ducktape，所以扣 1；
# ducktape 本來就會等空閒 node 夠了才排下一個測試，max-parallel 只是上限
#
# 係數來自跑 connect_distributed_test 的實測：
# - 24 核 / 135GB 的實體機，49 個容器 (每核心約 2 個)：每個容器實際用約 0.7GB，CPU 平均約五成，128 個測試全過
# - 16 核的 VM，48 個容器 (每核心 3 個)：Connect worker 在 startup timeout 內等不到 "Joined group"
# - 48 核 / 150GB 的 VM，96 個容器 (每核心 2 個)、JDK 8：SASL_SSL 測試同時啟動時 JVM 要近 30 秒才印出第一行 log，
#   MiniKdc 連通過的那次都花了約 50 秒，4 次超過 60 秒的 startup timeout (clip run 47671645626)
# ducker 的 --memory (預設 2000m) 只是上限，實際用得少很多，所以記憶體估 1GB 留點餘裕；
# CPU 才是比較緊的資源，VM 的 vCPU 又比實體核心弱，所以每核心 1.5 個容器 (每 2 核心 3 個)

RESERVED_MB=4096       # 留給系統、runner 和 host 上的 gradle build
MB_PER_CONTAINER=1024
CONTAINERS_PER_2CPUS=3  # 每核心 1.5 個容器，bash 只有整數所以用 2 核心當單位
MIN_CONTAINERS=14      # ducker-ak 的預設值，部分測試需要十幾個 node

containers="${1:-}"
parallel="${2:-}"
for v in "$containers" "$parallel"; do
    if [ -n "$v" ] && ! [[ "$v" =~ ^[1-9][0-9]*$ ]]; then
        echo "ducker_sizing: 容器數和 max-parallel 必須是正整數，收到 '$v'" >&2
        exit 1
    fi
done

cpus=$(nproc 2>/dev/null || sysctl -n hw.ncpu 2>/dev/null || echo 4)
if [ -f /proc/meminfo ]; then
    avail_mb=$(( $(awk '/^MemAvailable:/ {print $2}' /proc/meminfo) / 1024 ))
else
    avail_mb=$(( $(sysctl -n hw.memsize) / 1024 / 1024 ))
fi
by_mem=$(( (avail_mb - RESERVED_MB) / MB_PER_CONTAINER ))
by_cpu=$(( cpus * CONTAINERS_PER_2CPUS / 2 ))

note=""
if [ -z "$containers" ]; then
    containers=$by_mem
    [ "$by_cpu" -lt "$containers" ] && containers=$by_cpu
    if [ "$containers" -lt "$MIN_CONTAINERS" ]; then
        note="，資源不夠，仍用最少的 ${MIN_CONTAINERS} 個"
        containers=$MIN_CONTAINERS
    fi
else
    note="，由參數指定"
fi

if [ -z "$parallel" ]; then
    parallel=$(( containers - 1 ))
    [ "$parallel" -gt "$cpus" ] && parallel=$cpus
    [ "$parallel" -lt 1 ] && parallel=1
    pnote="min(容器數 - 1, ${cpus} 核心)"
else
    pnote="由參數指定"
fi

{
    echo "🧮 容器數 ${containers}${note}"
    echo "   記憶體: (可用 ${avail_mb}MB - 預留 ${RESERVED_MB}MB) / ${MB_PER_CONTAINER}MB = ${by_mem}"
    echo "   CPU: ${cpus} 核心 x ${CONTAINERS_PER_2CPUS} / 2 = ${by_cpu}"
    echo "   max-parallel ${parallel} (${pnote})"
} >&2
echo "$containers $parallel"
