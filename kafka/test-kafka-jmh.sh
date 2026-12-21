#!/bin/bash

# 在獨立的 Podman 容器裡確認 Kafka 的 JMH benchmark 還跑得起來 (冒煙測試)，不量效能。兩種用法：
#   1. 全部：./test-kafka-jmh.sh
#   2. 指定：./test-kafka-jmh.sh -t AuthorizerBenchmark
# CI 只會編譯 jmh-benchmarks，不會執行，所以 benchmark 壞了 (例如 setup 丟 NPE) 沒有人會發現。
#
# 做法：跟 test-kafka.sh 一樣把專案目錄複製進容器，jar 只建一次 (:jmh-benchmarks:shadowJar)，
# 再列出所有 benchmark，每個 @Param 取第一個值，用 single shot 模式 (-bm ss) 各跑一次，同時跑好幾個。
# 每個 benchmark 一個 log，結果存在 ~/test-kafka/jmh-<時間>/。
#
# 注意：這裡的數字沒有參考價值 (只跑一次、沒有暖機、好幾個同時跑)，要量效能請用 jmh-benchmarks/jmh.sh。

# ==========================================
# 1. 自動偵測系統資源
# ==========================================
if command -v nproc &> /dev/null; then
    TOTAL_CPU=$(nproc)
elif command -v sysctl &> /dev/null; then
    TOTAL_CPU=$(sysctl -n hw.ncpu)
else
    TOTAL_CPU=4
fi

if [ -f /proc/meminfo ]; then
    TOTAL_MEM_MB=$(( $(awk '/MemTotal/ {print $2}' /proc/meminfo) / 1024 ))
elif command -v sysctl &> /dev/null; then
    TOTAL_MEM_MB=$(( $(sysctl -n hw.memsize) / 1024 / 1024 ))
else
    TOTAL_MEM_MB=8192
fi

# ==========================================
# 2. 預設值
# ==========================================
DEFAULT_DIR="$HOME/project/kafka"
LOG_ROOT="$HOME/test-kafka"
TARGET_CPU=""
TARGET_MEM=""
PARALLEL=""
TIMEOUT=600
PROJECT_DIR_ARG=""
FILTERS=()

usage() {
    echo "用法: $(basename "$0") [選項] [本機專案目錄路徑]"
    echo ""
    echo "什麼都不帶時把所有 JMH benchmark 各跑一次，確認跑得起來；帶 -t 時只跑名稱符合的。"
    echo "每個 @Param 只取第一個值，用 single shot 模式跑一次，不暖機，所以數字沒有參考價值。"
    echo "結果 (summary.txt) 和每個 benchmark 的 log (logs/) 都存在 log 根目錄下以啟動時間命名的目錄。"
    echo ""
    echo "選項:"
    echo "  -t, --test <名稱>      要跑的 benchmark，是 JMH 的 regex，可重複指定，也可以用逗號或空白分開多個。"
    echo "                         例如 AuthorizerBenchmark 或 AuthorizerBenchmark.testAuthorizer"
    echo "  -j, --parallel <數量>  同時跑幾個 benchmark (預設: 容器的 CPU 核心數)"
    echo "      --timeout <秒>     單一 benchmark 的時間上限，超過算失敗 (預設: $TIMEOUT)"
    echo "  -c, --cpus <數量>      容器的 CPU 核心數 (預設: 系統的一半)"
    echo "  -m, --memory <大小>    容器的記憶體，支援單位 m, g (預設: 系統的一半)"
    echo "  -l, --log-dir <路徑>   log 的根目錄 (預設: $LOG_ROOT)"
    echo "  -h, --help             顯示此幫助訊息"
    echo ""
    echo "範例:"
    echo "  $(basename "$0")"
    echo "  $(basename "$0") -t AuthorizerBenchmark"
    echo "  $(basename "$0") -j 8 -t AuthorizerBenchmark,LRUCacheBenchmark ~/project/kafka-4.4"
    echo ""
    echo "若未提供路徑，預設使用: $DEFAULT_DIR"
    echo "記憶體不夠 (log 裡有 OutOfMemoryError) 時把 -j 調小或把 -m 調大：每個 benchmark 是一個獨立的 JVM。"
}

# ==========================================
# 3. 解析命令列參數
# ==========================================
while [[ "$#" -gt 0 ]]; do
    case $1 in
        -t|--test) read -ra _tests <<< "${2//,/ }"; FILTERS+=("${_tests[@]}"); shift ;;
        -j|--parallel) PARALLEL="$2"; shift ;;
        --timeout) TIMEOUT="$2"; shift ;;
        -c|--cpus) TARGET_CPU="$2"; shift ;;
        -m|--memory) TARGET_MEM="$2"; shift ;;
        -l|--log-dir) LOG_ROOT="$2"; shift ;;
        -h|--help) usage; exit 0 ;;
        -*) echo "錯誤: 不認得的選項 '$1'"; usage; exit 1 ;;
        *) PROJECT_DIR_ARG="$1" ;;
    esac
    shift
done

if [ -z "$TARGET_CPU" ]; then
    TARGET_CPU=$(( TOTAL_CPU / 2 ))
    [[ $TARGET_CPU -lt 1 ]] && TARGET_CPU=1
fi
[ -n "$TARGET_MEM" ] || TARGET_MEM="$(( TOTAL_MEM_MB / 2 ))m"
# -c 可以是小數 (例如 1.5)，平行數取整數部分
[ -n "$PARALLEL" ] || PARALLEL="${TARGET_CPU%%.*}"
[ "${PARALLEL:-0}" != 0 ] || PARALLEL=1

for value in "$PARALLEL" "$TIMEOUT"; do
    if ! [[ "$value" =~ ^[1-9][0-9]*$ ]]; then
        echo "錯誤: -j、--timeout 必須是正整數，收到 '$value'"
        exit 1
    fi
done
for f in "${FILTERS[@]}"; do
    # 這些名稱會原樣放進容器裡的指令，只收 regex 會用到的字元
    if ! [[ "$f" =~ ^[A-Za-z0-9_.*+?^$|()-]+$ ]]; then
        echo "錯誤: 看不懂「$f」：要填 benchmark 的 class、Class.method 或 regex"
        exit 1
    fi
done

# ==========================================
# 4. 路徑與環境檢查
# ==========================================
PROJECT_DIR=$(realpath "${PROJECT_DIR_ARG:-$DEFAULT_DIR}")
GRADLE_USER_HOME="${HOME}/.gradle"
CONTAINER_WORKDIR="/tmp/workspace"
CONTAINER_GRADLE_HOME="/tmp/gradle-cache"

if [ ! -d "$PROJECT_DIR/jmh-benchmarks" ]; then
    echo "錯誤: '$PROJECT_DIR' 裡沒有 jmh-benchmarks，不是 Kafka 的專案目錄"
    exit 1
fi

mkdir -p "$GRADLE_USER_HOME"

# ==========================================
# 5. 確保映像檔包含 Git (跟 test-kafka.sh 共用同一個映像檔)
# ==========================================
BASE_IMAGE="docker.io/library/eclipse-temurin:21-jdk"
CUSTOM_IMAGE="eclipse-temurin-21-jdk-with-git"

if ! podman image inspect "$CUSTOM_IMAGE" &> /dev/null; then
    echo "📦 首次執行或找不到自訂映像檔：正在建立包含 Git 的環境映像檔..."
    podman build -t "$CUSTOM_IMAGE" - <<EOF
FROM $BASE_IMAGE
RUN apt-get update && apt-get install -y git && rm -rf /var/lib/apt/lists/*
EOF
    echo "✅ 自訂映像檔建置完成！"
fi

# ==========================================
# 6. 容器內要執行的腳本
# ==========================================
# 用 JMH_PARALLEL、JMH_TIMEOUT、JMH_FILTERS 三個環境變數傳參數，結果寫到 $JMH_OUT (預設 /out)
read -r -d '' INNER_SCRIPT <<'INNER'
set -u
OUT="${JMH_OUT:-/out}"
mkdir -p "$OUT/logs"

echo "🔨 建置 jmh-benchmarks 的 jar (只建這一次)"
./gradlew --no-daemon :jmh-benchmarks:shadowJar || { echo "BUILD FAILED"; exit 2; }
JAR=$(ls jmh-benchmarks/build/libs/kafka-jmh-benchmarks-*.jar | head -1)

# JMH 預設同一台機器只准一個在跑 (/tmp/jmh.lock)，平行跑要關掉這個檢查
JMH="java -Djmh.ignoreLock=true -jar $JAR"

# 一行一個 benchmark: "<名稱> -p <param>=<第一個值> ..."
# shellcheck disable=SC2086
$JMH -lp ${JMH_FILTERS:-} | awk '
    /^  param / { split($0, q, "\""); v = $0; sub(/^[^{]*\{/, "", v); sub(/[,}].*$/, "", v)
                  line = line " -p " q[2] "=" v; next }
    /^[A-Za-z_]/ && !/^Benchmarks:/ { if (line != "") print line; line = $1 }
    END { if (line != "") print line }' > "$OUT/list.txt"

TOTAL=$(wc -l < "$OUT/list.txt")
if [ "$TOTAL" -eq 0 ]; then
    echo "NO BENCHMARKS: 沒有符合的 benchmark (${JMH_FILTERS:-全部})"
    exit 3
fi
echo "🚀 共 $TOTAL 個 benchmark，同時跑 $JMH_PARALLEL 個，單一上限 ${JMH_TIMEOUT} 秒"

run_one() {
    local name=$1 start=$SECONDS rc
    shift
    # -bm ss: 只呼叫一次；-foe true: benchmark 丟例外時讓 JMH 以非 0 結束 (預設是印出例外後照樣回 0)
    timeout -k 10 "$JMH_TIMEOUT" $JMH -f 1 -wi 0 -i 1 -bm ss -foe true "$@" "^${name}\$" > "$OUT/logs/$name.log" 2>&1
    rc=$?
    if [ "$rc" -eq 0 ]; then
        echo "PASS $name ($(( SECONDS - start ))s)"
    elif [ "$rc" -eq 124 ]; then
        echo "FAIL $name (超過 ${JMH_TIMEOUT}s)"
    else
        echo "FAIL $name ($(( SECONDS - start ))s)"
    fi
}
export -f run_one
export JMH OUT JMH_TIMEOUT

# -L 1: 一行一個 benchmark，行內的字照空白切成參數，不經過 shell 再解讀一次
xargs -P "$JMH_PARALLEL" -L 1 bash -c 'run_one "$@"' _ < "$OUT/list.txt" | tee "$OUT/progress.txt"
sort "$OUT/progress.txt" > "$OUT/summary.txt"
rm -f "$OUT/progress.txt"
! grep -q '^FAIL ' "$OUT/summary.txt"
INNER

# ==========================================
# 7. 啟動 Podman (實體複製隔離，跟 test-kafka.sh 相同)
# ==========================================
RUN_ID="$(date +%Y%m%d-%H%M%S)"
LOG_DIR="$LOG_ROOT/jmh-$RUN_ID"
LOG_FILE="$LOG_DIR/run.log"
NAME="test-kafka-jmh-$RUN_ID"
mkdir -p "$LOG_DIR"

trap 'trap "" INT TERM; podman stop -t 0 "$NAME" &> /dev/null; echo ""; echo "🛑 已中斷，log 保留在 $LOG_DIR"; exit 130' INT TERM

echo "📂 專案目錄: $PROJECT_DIR"
echo "📝 log 目錄: $LOG_DIR"
echo "🧪 benchmark: ${FILTERS[*]:-全部}"
echo "⚙️  資源限制: CPU: $TARGET_CPU 核心, 記憶體: $TARGET_MEM, 同時跑 $PARALLEL 個"
echo "---------------------------------------------------"

podman run --rm \
  --name "$NAME" \
  --init \
  --stop-timeout=0 \
  --userns=keep-id \
  --cpus="$TARGET_CPU" \
  --memory="$TARGET_MEM" \
  --pids-limit=-1 \
  --ulimit nproc=16384:16384 \
  --ulimit nofile=65536:65536 \
  -e GRADLE_USER_HOME="$CONTAINER_GRADLE_HOME" \
  -e INNER_SCRIPT="$INNER_SCRIPT" \
  -e JMH_PARALLEL="$PARALLEL" \
  -e JMH_TIMEOUT="$TIMEOUT" \
  -e JMH_FILTERS="${FILTERS[*]}" \
  -v "$PROJECT_DIR":"/source_ro:ro,z" \
  -v "$GRADLE_USER_HOME":"$CONTAINER_GRADLE_HOME:O" \
  -v "$(realpath "$LOG_DIR"):/out:z" \
  "$CUSTOM_IMAGE" \
  bash -c "
    echo '🔄 正在建立獨立測試環境 (複製檔案中，略過 results)...'
    mkdir -p $CONTAINER_WORKDIR
    tar -C /source_ro --exclude=./results -cf - . | tar -C $CONTAINER_WORKDIR --no-same-owner -xf -
    cd $CONTAINER_WORKDIR
    exec bash -c \"\$INNER_SCRIPT\"
  " < /dev/null 2>&1 | tee "$LOG_FILE"
code="${PIPESTATUS[0]}"

# ==========================================
# 8. 摘要
# ==========================================
echo "---------------------------------------------------"
SUMMARY="$LOG_DIR/summary.txt"
if [ ! -f "$SUMMARY" ]; then
    echo "💥 沒有跑到 benchmark (結束碼 $code)，請看 $LOG_FILE"
    exit "${code:-1}"
fi

total=$(wc -l < "$SUMMARY")
mapfile -t failed < <(sed -n 's/^FAIL //p' "$SUMMARY")
if [ "${#failed[@]}" -gt 0 ]; then
    echo "❌ ${#failed[@]} / $total 個 benchmark 跑不起來:"
    for line in "${failed[@]}"; do
        name="${line%% *}"
        echo "     $line"
        # 列出第一個例外，通常就是原因
        grep -m1 -E '^[A-Za-z0-9_.$]+(Exception|Error)(:|$)' "$LOG_DIR/logs/$name.log" 2>/dev/null | cut -c1-200 | sed 's/^/       /'
    done
    echo "📝 各自的 log: $LOG_DIR/logs/"
    exit 1
fi
echo "🎉 $total 個 benchmark 都跑得起來"
echo "📝 log 目錄: $LOG_DIR"
exit 0
