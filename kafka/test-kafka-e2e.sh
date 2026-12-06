#!/bin/bash

# 在本機跑 Kafka 的 e2e (ducktape 系統測試)，不動本機的 Kafka 目錄。三種用法：
#   1. 完整 e2e：./test-kafka-e2e.sh
#      跑整個 tests/kafkatest，要好幾個小時
#   2. 指定測試：./test-kafka-e2e.sh -t ConnectDistributedTest.test_exactly_once_source
#      1 和 2 失敗的測試用 --deflake 3 重跑，重跑後才過的算 flaky，結尾會列出來
#   3. 壓力測試：./test-kafka-e2e.sh -r 5 -t ConnectDistributedTest.test_exactly_once_source
#      用 --repeat 重複跑，不 deflake，第一個失敗就停 (--exit-first)
#
# 做法：先把專案目錄 rsync 到固定的工作目錄 (預設 ~/test-kafka/e2e-work)，
# 再從工作目錄執行 tests/docker/run_tests.sh。ducker-ak 掛進容器的是它所在的那份 Kafka，
# 所以跑的期間本機目錄可以繼續改 (例如 pr-review 下一個 PR)。
# 結果、log、摘要和打包檔都存在 ~/test-kafka/<時間>/。
#
# 注意：ducker 的容器名稱 (ducker01...) 和 network 是全域的，一台機器同時只能跑一組 e2e。
# 腳本開始前會用 ducker-ak down 關掉所有 ducker 容器 (包括手動起的)，結束後也會關掉。

# ==========================================
# 1. 預設值
# ==========================================
DEFAULT_DIR="$HOME/project/kafka"
LOG_ROOT="$HOME/test-kafka"
WORK_DIR=""
PROJECT_DIR_ARG=""
# 容器數和平行度沒指定時依可用記憶體計算 (見 compute_parallelism)
NUM_CONTAINERS=""
MAX_PARALLEL=""
RESERVED_MB=4096    # 留給系統和 host 上的 gradle build
MIN_CONTAINERS=14   # ducker-ak 的預設值，部分測試需要十幾個 node
# 以下兩個是在 24 核 / 135GB 的機器跑 connect_distributed_test 量到的：49 個容器時
# 每個容器實際用約 0.7GB，CPU 平均約五成。估 1GB 留點餘裕；每核心 3 個容器 CPU 約七成五
MB_PER_CONTAINER=1024
CONTAINERS_PER_CPU=3
DEFLAKE=3
ROUNDS=1
EXTRA_OPTIONS=""
TESTS=()

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
SUMMARY_PY="$SCRIPT_DIR/../.github/scripts/kafka/ducktape_summary.py"

usage() {
    echo "用法: $(basename "$0") [選項] [本機專案目錄路徑]"
    echo ""
    echo "什麼都不帶時跑完整 e2e (tests/kafkatest，要好幾個小時)；帶 -t 時只跑指定的測試。"
    echo ""
    echo "把專案目錄複製到工作目錄後跑 ducktape 系統測試，本機目錄在跑的期間可以繼續改。"
    echo "只跑一次時失敗的測試會用 --deflake ${DEFLAKE} 重跑；帶 -r 是壓力測試，用 --repeat 重複跑，不 deflake，第一個失敗就停。"
    echo "結果 (results/)、log、摘要 (summary.md) 和打包檔 (e2e-bundle.tar.gz) 都存在 log 根目錄下以啟動時間命名的目錄。"
    echo ""
    echo "選項:"
    echo "  -t, --test <測試>          要跑的測試，可重複指定，也可以用逗號或空白分開多個:"
    echo "                             Class、Class.method、只填 method、檔名 (xxx_test.py)，"
    echo "                             或 ducktape 路徑 (含 / 的原樣傳給 ducktape，例如 tests/kafkatest/tests/connect)"
    echo "                             名稱對應到多個測試時全部都跑"
    echo "  -r, --rounds <次數>        壓力測試：每個測試重複跑幾次 (ducktape --repeat，預設: 1)"
    echo "  -n, --containers <數量>    ducker 容器數 (KAFKA_NUM_CONTAINERS)"
    echo "                             (預設: min((可用記憶體 - ${RESERVED_MB}MB) / ${MB_PER_CONTAINER}MB, CPU 核心數 x ${CONTAINERS_PER_CPU})，至少 ${MIN_CONTAINERS})"
    echo "  -j, --max-parallel <數量>  同時跑幾個測試 (ducktape --max-parallel，預設: 容器數 - 1 和 CPU 核心數取小的)"
    echo "  -o, --options <選項>       額外的 ducktape 選項，例如 -o '--no-teardown'"
    echo "  -w, --work-dir <路徑>      工作目錄 (預設: <log 根目錄>/e2e-work)"
    echo "  -l, --log-dir <路徑>       log 的根目錄 (預設: $LOG_ROOT)"
    echo "  -h, --help                 顯示此幫助訊息"
    echo ""
    echo "範例:"
    echo "  $(basename "$0")"
    echo "  $(basename "$0") -t ConnectDistributedTest.test_exactly_once_source"
    echo "  $(basename "$0") -r 5 -t ConnectDistributedTest.test_exactly_once_source"
    echo "  $(basename "$0") -t test_performance_services.py"
    echo "  $(basename "$0") -t tests/kafkatest/tests/connect"
    echo ""
    echo "若未提供路徑，預設使用: $DEFAULT_DIR"
}

# ==========================================
# 2. 解析命令列參數
# ==========================================
while [[ "$#" -gt 0 ]]; do
    case $1 in
        -t|--test) read -ra _tests <<< "${2//,/ }"; TESTS+=("${_tests[@]}"); shift ;;
        -r|--rounds) ROUNDS="$2"; shift ;;
        -n|--containers) NUM_CONTAINERS="$2"; shift ;;
        -j|--max-parallel) MAX_PARALLEL="$2"; shift ;;
        -o|--options) EXTRA_OPTIONS="$2"; shift ;;
        -w|--work-dir) WORK_DIR="$2"; shift ;;
        -l|--log-dir) LOG_ROOT="$2"; shift ;;
        -h|--help) usage; exit 0 ;;
        -*) echo "錯誤: 不認得的選項 '$1'"; usage; exit 1 ;;
        *) PROJECT_DIR_ARG="$1" ;;
    esac
    shift
done

for value in "$ROUNDS" "${NUM_CONTAINERS:-1}" "${MAX_PARALLEL:-1}"; do
    if ! [[ "$value" =~ ^[1-9][0-9]*$ ]]; then
        echo "錯誤: -r、-n、-j 必須是正整數，收到 '$value'"
        exit 1
    fi
done

# 沒指定測試就跑完整 e2e，跟 test-kafka 不帶參數跑完整測試一樣
if [ "${#TESTS[@]}" -eq 0 ]; then
    echo "🧪 沒有指定 -t，跑完整 e2e (tests/kafkatest)，要好幾個小時"
    TESTS=(tests/kafkatest)
fi

PROJECT_DIR=$(realpath "${PROJECT_DIR_ARG:-$DEFAULT_DIR}")
WORK_DIR=$(realpath -m "${WORK_DIR:-$LOG_ROOT/e2e-work}")
if [ ! -x "$PROJECT_DIR/tests/docker/run_tests.sh" ]; then
    echo "錯誤: $PROJECT_DIR 看起來不是 Kafka 專案 (找不到 tests/docker/run_tests.sh)"
    exit 1
fi
if [[ "$WORK_DIR" == "$PROJECT_DIR" || "$WORK_DIR" == "$PROJECT_DIR"/* ]]; then
    echo "錯誤: 工作目錄不能在專案目錄裡面 ($WORK_DIR)"
    exit 1
fi
command -v rsync &> /dev/null || { echo "錯誤: 需要 rsync"; exit 1; }

# ==========================================
# 3. 把 -t 的名稱解析成 ducktape 的測試路徑
# ==========================================
# 找的是本機的專案目錄。輸出 tests/kafkatest/...py 或 tests/kafkatest/...py::Class.method
mapfile -t PY_FILES < <(cd "$PROJECT_DIR" && find tests/kafkatest -name '*.py' -not -path '*/__pycache__/*' | sort)

TC=()
add_tc() {
    [[ " ${TC[*]} " == *" $1 "* ]] || TC+=("$1")
    echo "🔎 $1"
}

for t in "${TESTS[@]}"; do
    # 含 / 的是 ducktape 路徑，原樣傳過去
    if [[ "$t" == */* ]]; then
        path="${t%%::*}"
        if [ ! -e "$PROJECT_DIR/$path" ]; then
            echo "錯誤: 在 $PROJECT_DIR 找不到 $path"
            exit 1
        fi
        add_tc "$t"
        continue
    fi

    # 只給檔名
    if [[ "$t" == *.py ]]; then
        mapfile -t files < <(printf '%s\n' "${PY_FILES[@]}" | grep -E "(^|/)${t//./\\.}$" || true)
        if [ "${#files[@]}" -eq 0 ]; then
            echo "錯誤: 在 $PROJECT_DIR/tests/kafkatest 找不到 $t"
            exit 1
        fi
        for f in "${files[@]}"; do add_tc "$f"; done
        continue
    fi

    if ! [[ "$t" =~ ^[A-Za-z0-9_.]+$ ]]; then
        echo "錯誤: 看不懂「$t」：要填 Class、Class.method、method、檔名或 ducktape 路徑"
        exit 1
    fi

    if [[ "$t" =~ ^[A-Z] ]]; then
        # Class 或 Class.method
        cls="${t%%.*}"
        method=""; [[ "$t" == *.* ]] && method="${t#*.}"
        mapfile -t files < <(cd "$PROJECT_DIR" && grep -l -E "^class[[:space:]]+${cls}[[:space:]]*[(:]" "${PY_FILES[@]}" 2>/dev/null || true)
        if [ "${#files[@]}" -eq 0 ]; then
            echo "錯誤: 在 $PROJECT_DIR/tests/kafkatest 找不到測試 class ${cls}"
            exit 1
        fi
        for f in "${files[@]}"; do
            if [ -n "$method" ]; then
                if ! grep -q -E "^[[:space:]]+def[[:space:]]+${method}[[:space:]]*\(" "$PROJECT_DIR/$f"; then
                    echo "⚠️  在 $f 找不到 method ${method} (可能定義在父類別)，照樣交給 ducktape"
                fi
                add_tc "$f::${cls}.${method}"
            else
                add_tc "$f::${cls}"
            fi
        done
    else
        # 小寫開頭：可能是不帶 .py 的檔名 (connect_distributed_test) 或 method 名稱，兩種都找，找到的全部都跑
        mapfile -t files < <(printf '%s\n' "${PY_FILES[@]}" | grep -E "(^|/)${t}\.py$" || true)
        mapfile -t found < <(cd "$PROJECT_DIR" && awk -v m="$t" '
            FNR == 1 { cls = "" }
            /^class[ \t]+[A-Za-z0-9_]+/ { cls = $2; sub(/[(:].*/, "", cls) }
            cls != "" && $0 ~ ("^[ \t]+def[ \t]+" m "[ \t]*\\(") { print FILENAME "::" cls "." m }
        ' "${PY_FILES[@]}")
        if [ "${#files[@]}" -eq 0 ] && [ "${#found[@]}" -eq 0 ]; then
            echo "錯誤: 在 $PROJECT_DIR/tests/kafkatest 找不到測試檔 ${t}.py 或測試 method ${t}"
            exit 1
        fi
        for f in "${files[@]}" "${found[@]}"; do add_tc "$f"; done
    fi
done

# ==========================================
# 4. 組出 ducktape 選項
# ==========================================
# --max-parallel 要等算出容器數後才加上
DUCKTAPE_OPTIONS="--compress"
if [ "$ROUNDS" -gt 1 ]; then
    # 壓力測試就是要抓不穩定的測試，deflake 會把它蓋掉
    DUCKTAPE_OPTIONS+=" --repeat $ROUNDS --exit-first"
else
    DUCKTAPE_OPTIONS+=" --deflake $DEFLAKE"
fi
[ -n "$EXTRA_OPTIONS" ] && DUCKTAPE_OPTIONS+=" $EXTRA_OPTIONS"

# 依目前可用的記憶體和 CPU 決定容器數和平行度。要在關掉舊的 ducker 容器之後才呼叫，
# 不然它們占的記憶體會被算成不可用。ducker 的 --memory (預設 2000m) 只是上限，實際用得少很多，
# 所以記憶體用 MB_PER_CONTAINER 估；CPU 才是比較緊的資源
compute_parallelism() {
    local avail_mb n by_mem by_cpu cpus note=""
    cpus=$(nproc 2>/dev/null || sysctl -n hw.ncpu 2>/dev/null || echo 4)
    if [ -f /proc/meminfo ]; then
        avail_mb=$(( $(awk '/^MemAvailable:/ {print $2}' /proc/meminfo) / 1024 ))
    else
        avail_mb=$(( $(sysctl -n hw.memsize) / 1024 / 1024 ))
    fi
    by_mem=$(( (avail_mb - RESERVED_MB) / MB_PER_CONTAINER ))
    by_cpu=$(( cpus * CONTAINERS_PER_CPU ))
    if [ -z "$NUM_CONTAINERS" ]; then
        n=$by_mem
        [ "$by_cpu" -lt "$n" ] && n=$by_cpu
        if [ "$n" -lt "$MIN_CONTAINERS" ]; then
            note="，資源不夠，仍用最少的 ${MIN_CONTAINERS} 個"
            n=$MIN_CONTAINERS
        fi
        NUM_CONTAINERS=$n
    else
        note="，由 -n 指定"
    fi
    # ducktape 本來就會等空閒 node 夠了才排下一個測試，max-parallel 只是上限。
    # 容器數 - 1 是因為 ducker01 只跑 ducktape；再用 CPU 核心數壓住，同時跑太多測試機器太忙會出現假的 timeout
    local pnote
    if [ -z "$MAX_PARALLEL" ]; then
        MAX_PARALLEL=$(( NUM_CONTAINERS - 1 ))
        [ "$MAX_PARALLEL" -gt "$cpus" ] && MAX_PARALLEL=$cpus
        [ "$MAX_PARALLEL" -lt 1 ] && MAX_PARALLEL=1
        pnote="min(容器數 - 1, ${cpus} 核心)"
    else
        pnote="由 -j 指定"
    fi
    echo "🧮 容器數 ${NUM_CONTAINERS}${note}"
    echo "   記憶體: (可用 ${avail_mb}MB - 預留 ${RESERVED_MB}MB) / ${MB_PER_CONTAINER}MB = ${by_mem}"
    echo "   CPU: ${cpus} 核心 x ${CONTAINERS_PER_CPU} = ${by_cpu}"
    echo "   max-parallel ${MAX_PARALLEL} (${pnote})"
    DUCKTAPE_OPTIONS="--max-parallel $MAX_PARALLEL $DUCKTAPE_OPTIONS"
}

# 映像檔名稱跟著 tests/docker 的最後一個 commit，tests/docker 沒變就沿用同一個
IMAGE_NAME="ducker-ak:$(git -C "$PROJECT_DIR" log -1 --format=%h -- tests/docker 2>/dev/null || echo local)"

# ==========================================
# 5. 一台機器同時只能跑一組 e2e
# ==========================================
mkdir -p "$LOG_ROOT"
# 會留下常駐程序的指令 (gradle daemon、podman) 一律用 9>&- 關掉這個 fd，
# 不然腳本結束後它們還握著 lock。萬一還是有程序繼承到 (例如舊版腳本留下的)，
# 檔案裡記的 PID 已經不是活著的 test-kafka-e2e，就當作殘留，換一個新的 lock 檔
LOCK_FILE="$LOG_ROOT/.e2e.lock"
lock_owner_alive() {
    local pid
    pid=$(cat "$LOCK_FILE" 2>/dev/null)
    [[ "$pid" =~ ^[0-9]+$ ]] && ps -p "$pid" -o args= 2>/dev/null | grep -q 'test-kafka-e2e'
}
exec 9>> "$LOCK_FILE"
if ! flock -n 9; then
    if lock_owner_alive; then
        echo "錯誤: 另一個 test-kafka-e2e 正在跑 (PID $(cat "$LOCK_FILE"))，ducker 容器是全域的，不能同時跑兩組"
        exit 1
    fi
    echo "🔓 lock 被殘留的程序握著 (不是 test-kafka-e2e)，換一個新的 lock 檔"
    exec 9>&-
    rm -f "$LOCK_FILE"
    exec 9>> "$LOCK_FILE"
    if ! flock -n 9; then
        echo "錯誤: 拿不到 lock，請用 fuser -v $LOCK_FILE 看是誰握著"
        exit 1
    fi
fi
echo $$ > "$LOCK_FILE"

RUN_ID="$(date +%Y%m%d-%H%M%S)"
LOG_DIR="$LOG_ROOT/e2e-$RUN_ID"
# 同一秒內啟動兩次 (例如前一次馬上失敗) 時不要共用目錄
n=1
while [ -e "$LOG_DIR" ]; do n=$(( n + 1 )); LOG_DIR="$LOG_ROOT/e2e-$RUN_ID-$n"; done
LOG_FILE="$LOG_DIR/run.log"
mkdir -p "$LOG_DIR"

DUCKER="$WORK_DIR/tests/docker/ducker-ak"

# 把工作目錄的 results 搬到 log 目錄，打包，並印出摘要
collect() {
    if [ -d "$WORK_DIR/results" ]; then
        mkdir -p "$LOG_DIR/results"
        find "$WORK_DIR/results" -mindepth 1 -maxdepth 1 -type d -exec mv -t "$LOG_DIR/results" {} +
        rm -rf "$WORK_DIR/results"
    fi
    if [ -f "$SUMMARY_PY" ]; then
        python3 "$SUMMARY_PY" "$LOG_DIR/results" "$LOG_FILE" > "$LOG_DIR/summary.md" 2>/dev/null
    fi
    local parts=(run.log)
    [ -f "$LOG_DIR/summary.md" ] && parts+=(summary.md)
    [ -d "$LOG_DIR/results" ] && parts+=(results)
    tar -C "$LOG_DIR" -czf "$LOG_DIR/e2e-bundle.tar.gz" "${parts[@]}" 2>/dev/null
}

# 放到獨立的 session 跑：中斷時使用者多按幾次 Ctrl+C 也打不斷它，不會只關掉一半的容器
down() {
    [ -x "$DUCKER" ] && setsid -w "$DUCKER" down -f -q < /dev/null &> /dev/null 9>&-
}

on_interrupt() {
    trap '' INT TERM
    echo ""
    echo "🛑 收到中斷，正在關掉 ducker 容器..."
    down
    collect
    echo "✅ 已停止，log 和目前的結果保留在 $LOG_DIR"
    exit 130
}
trap on_interrupt INT TERM

# ==========================================
# 6. 同步到工作目錄並執行
# ==========================================
echo "📂 專案目錄: $PROJECT_DIR"
echo "📦 工作目錄: $WORK_DIR"
echo "📝 log: $LOG_FILE"
echo "🐳 映像檔: $IMAGE_NAME"
echo "---------------------------------------------------"

# build/ 和 .gradle/ 不同步，rsync 也不會刪掉它們，第二次起 gradle 可以增量編譯。
# .git 也不同步 (很大)，build.gradle 找不到 .git 時 commitId 會是 unknown，不影響測試
echo "🔄 同步 $PROJECT_DIR -> $WORK_DIR"
mkdir -p "$WORK_DIR"
rsync -a --delete \
    --exclude '/.git' --exclude '/results' --exclude 'build/' --exclude '.gradle/' --exclude '__pycache__/' \
    "$PROJECT_DIR/" "$WORK_DIR/" || { echo "錯誤: rsync 失敗"; exit 1; }
rm -rf "$WORK_DIR/results"

# 先關掉已經在跑的 ducker 容器 (上一次留下的或手動起的)，不然 run_tests.sh 會沿用它們，
# 掛到的是別的目錄。放在 rsync 之後，第一次跑時工作目錄才有 ducker-ak 可以用
echo "🧹 關掉已經在跑的 ducker 容器"
down

compute_parallelism
echo "🧪 ducktape 選項: $DUCKTAPE_OPTIONS"

(
    cd "$WORK_DIR" && \
    KAFKA_NUM_CONTAINERS="$NUM_CONTAINERS" \
    image_name="$IMAGE_NAME" \
    _DUCKTAPE_OPTIONS="$DUCKTAPE_OPTIONS" \
    TC_PATHS="${TC[*]}" \
    tests/docker/run_tests.sh 9>&-
) < /dev/null 2>&1 | tee "$LOG_FILE"
code="${PIPESTATUS[0]}"

trap '' INT TERM
down
collect

echo "---------------------------------------------------"
[ -s "$LOG_DIR/summary.md" ] && cat "$LOG_DIR/summary.md"
# deflake 時重跑才過的測試狀態是 FLAKY，結束碼仍是 0，所以另外列出來
mapfile -t flaky < <(python3 -I - "$LOG_DIR/results" <<'PY' 2>/dev/null
import json, pathlib, sys
root = pathlib.Path(sys.argv[1])
for report in sorted(root.glob("*/report.json")):
    for r in json.loads(report.read_text()).get("results", []):
        if str(r.get("test_status", "")).lower() == "flaky":
            print(r.get("test_id", ""))
PY
)
if [ "${#flaky[@]}" -gt 0 ]; then
    echo "⚠️  ${#flaky[@]} 個測試重跑後才通過 (FLAKY):"
    printf '     %s\n' "${flaky[@]}"
fi
if [ "$code" = 0 ] && [ "${#flaky[@]}" -gt 0 ]; then
    echo "🎉 通過，但有 flaky"
elif [ "$code" = 0 ]; then
    echo "🎉 通過"
else
    echo "💥 失敗 (結束碼 $code)"
fi
echo "📝 log: $LOG_FILE"
[ -d "$LOG_DIR/results" ] && echo "📊 結果: $LOG_DIR/results"
echo "📦 打包: $LOG_DIR/e2e-bundle.tar.gz"
exit "$code"
