#!/bin/bash

# 在本機跑 Kafka 的 e2e (ducktape 系統測試)，不動本機的 Kafka 目錄。三種用法：
#   1. 完整 e2e：./test-kafka-e2e.sh
#      跑整個 tests/kafkatest，要好幾個小時
#   2. 指定測試：./test-kafka-e2e.sh -t ConnectDistributedTest.test_exactly_once_source
#      1 和 2 失敗的測試用 --deflake 3 重跑，重跑後才過的算 flaky，結尾會列出來
#   3. 壓力測試：./test-kafka-e2e.sh -r 5 -t ConnectDistributedTest.test_exactly_once_source
#      用 --repeat 重複跑，不 deflake，第一個失敗就停 (--exit-first)
# 三種都可以加 --native，broker 改用 GraalVM 編出來的 native binary 跑 (kafka_mode=native)：
#      ./test-kafka-e2e.sh --native -t compression_test.py
#   改到 tests/docker/Dockerfile 的 native stage 或 docker/native/ 時才需要，image 要多花好幾分鐘編 native-image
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
# 容器數和平行度沒指定時依可用記憶體和 CPU 計算，算法在 ducker_sizing.sh，跟 kafka-e2e workflow 共用
NUM_CONTAINERS=""
MAX_PARALLEL=""
DEFLAKE=3
ROUNDS=1
EXTRA_OPTIONS=""
FULL_BUNDLE=false
NATIVE=false
TESTS=()

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
SUMMARY_PY="$SCRIPT_DIR/../.github/scripts/kafka/ducktape_summary.py"
SIZING_SH="$SCRIPT_DIR/../.github/scripts/kafka/ducker_sizing.sh"
DIGEST_PY="$SCRIPT_DIR/../.github/scripts/kafka/ducktape_log_digest.py"
NATIVE_ARGS_SH="$SCRIPT_DIR/../.github/scripts/kafka/native_build_args.sh"

usage() {
    echo "用法: $(basename "$0") [選項] [本機專案目錄路徑]"
    echo ""
    echo "什麼都不帶時跑完整 e2e (tests/kafkatest，要好幾個小時)；帶 -t 時只跑指定的測試。"
    echo ""
    echo "把專案目錄複製到工作目錄後跑 ducktape 系統測試，本機目錄在跑的期間可以繼續改。"
    echo "只跑一次時失敗的測試會用 --deflake ${DEFLAKE} 重跑；帶 -r 是壓力測試，用 --repeat 重複跑，不 deflake，第一個失敗就停。"
    echo "結果 (results/)、log、摘要 (summary.md) 和打包檔 (e2e-bundle.tar.gz) 都存在 log 根目錄下以啟動時間命名的目錄。"
    echo "打包檔預設只放 WARN / ERROR / FATAL 的 log (digest/)，完整的 DEBUG log 留在 results/；要整包請加 --full-bundle。"
    echo ""
    echo "選項:"
    echo "  -t, --test <測試>          要跑的測試，可重複指定，也可以用逗號或空白分開多個:"
    echo "                             Class、Class.method、只填 method、檔名 (xxx_test.py)，"
    echo "                             或 ducktape 路徑 (含 / 的原樣傳給 ducktape，例如 tests/kafkatest/tests/connect)"
    echo "                             名稱對應到多個測試時全部都跑"
    echo "  -r, --rounds <次數>        壓力測試：每個測試重複跑幾次 (ducktape --repeat，預設: 1)"
    echo "  -n, --containers <數量>    ducker 容器數 (KAFKA_NUM_CONTAINERS)"
    echo "                             (預設: min((可用記憶體 - 4GB) / 1GB, CPU 核心數 x 2)，至少 14，見 ducker_sizing.sh)"
    echo "  -j, --max-parallel <數量>  同時跑幾個測試 (ducktape --max-parallel，預設: 容器數 - 1 和 CPU 核心數取小的)"
    echo "      --native               broker 用 native binary 跑 (ducktape --globals kafka_mode=native)，"
    echo "                             GraalVM 依這台機器的架構選 (Dockerfile 預設寫死 aarch64)"
    echo "  -o, --options <選項>       額外的 ducktape 選項，例如 -o '--no-teardown'"
    echo "  -w, --work-dir <路徑>      工作目錄 (預設: <log 根目錄>/e2e-work)"
    echo "  -l, --log-dir <路徑>       log 的根目錄 (預設: $LOG_ROOT)"
    echo "      --full-bundle          打包完整的 results/，而不是只有 WARN / ERROR 的 digest (檔案會很大)"
    echo "  -h, --help                 顯示此幫助訊息"
    echo ""
    echo "範例:"
    echo "  $(basename "$0")"
    echo "  $(basename "$0") -t ConnectDistributedTest.test_exactly_once_source"
    echo "  $(basename "$0") -r 5 -t ConnectDistributedTest.test_exactly_once_source"
    echo "  $(basename "$0") -t test_performance_services.py"
    echo "  $(basename "$0") --native -t compression_test.py"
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
        --full-bundle) FULL_BUNDLE=true ;;
        --native) NATIVE=true ;;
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
[ -f "$SIZING_SH" ] || { echo "錯誤: 找不到 $SIZING_SH (這支腳本要放在 clip repo 的 kafka/ 底下)"; exit 1; }

# 3.9 到 4.1 的 ducker-ak 只會呼叫 docker。機器上沒有真正的 docker、只有 podman 時，把 kafka-e2e workflow 用的同一個
# docker shim 放到這支腳本自己的 PATH 上 (只影響這次執行和它啟動的程序，不會改到 terminal)，
# 並設 CONTAINER_RUNTIME=podman 讓 4.2 以後的 ducker-ak 直接用 podman，不經過 shim
DOCKER_SHIM="$SCRIPT_DIR/../.github/scripts/kafka/docker-shim.sh"
# docker 只是 podman-docker 的別名時也算沒有 docker (別名不會加 --userns=keep-id)，規則跟 kafka-e2e workflow 一樣
if command -v podman &> /dev/null \
    && { ! command -v docker &> /dev/null || docker --version 2>/dev/null | grep -qi podman; }; then
    [ -f "$DOCKER_SHIM" ] || { echo "錯誤: 找不到 $DOCKER_SHIM"; exit 1; }
    SHIM_DIR="$LOG_ROOT/.docker-shim"
    mkdir -p "$SHIM_DIR" && install -m 755 "$DOCKER_SHIM" "$SHIM_DIR/docker"
    export PATH="$SHIM_DIR:$PATH"
    export CONTAINER_RUNTIME="${CONTAINER_RUNTIME:-podman}"
    echo "🐳 沒有 docker，用 podman (舊版 ducker-ak 經過 docker shim)"
fi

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

# run_tests.sh 看 _DUCKTAPE_OPTIONS 裡有沒有 kafka_mode 和 native 來決定 ducker-ak up 的模式。
# 用 -o 自己帶 --globals 的也算 native，一樣要處理 GraalVM 的架構
if [[ "$EXTRA_OPTIONS" == *kafka_mode* && "$EXTRA_OPTIONS" == *native* ]]; then
    NATIVE=true
elif [ "$NATIVE" = true ]; then
    if [[ "$EXTRA_OPTIONS" == *--globals* ]]; then
        echo "錯誤: --native 不能跟 -o 裡的 --globals 一起用，請把 \"kafka_mode\":\"native\" 寫進 -o 的 --globals"
        exit 1
    fi
    DUCKTAPE_OPTIONS+=" --globals '{\"kafka_mode\":\"native\"}'"
fi

# 要在關掉舊的 ducker 容器之後才呼叫，不然它們占的記憶體會被算成不可用
compute_parallelism() {
    local sizing
    # 算式同時印到終端機和 run.log，事後才查得到這次用了幾個容器
    sizing=$(bash "$SIZING_SH" "$NUM_CONTAINERS" "$MAX_PARALLEL" 2> >(tee -a "$LOG_FILE" >&2) 9>&-) || exit 1
    read -r NUM_CONTAINERS MAX_PARALLEL <<< "$sizing"
    DUCKTAPE_OPTIONS="--max-parallel $MAX_PARALLEL $DUCKTAPE_OPTIONS"
}

# 映像檔名稱跟著 tests/docker 的最後一個 commit，tests/docker 沒變就沿用同一個
IMAGE_NAME="ducker-ak:$(git -C "$PROJECT_DIR" log -1 --format=%h -- tests/docker 2>/dev/null || echo local)"
# native 的 image 多一個 native binary，跟 jvm 的分開 tag，來回切換時不會互相蓋掉
[ "$NATIVE" = true ] && IMAGE_NAME+="-native"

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
    if [ -d "$LOG_DIR/results" ]; then
        # 完整的 results 動輒幾百 MB (connect 測試的 worker 是 DEBUG)，預設只打包 WARN / ERROR 的 digest；
        # digest 失敗時退回整包
        if [ "$FULL_BUNDLE" = false ] && [ -f "$DIGEST_PY" ] \
            && python3 -I "$DIGEST_PY" "$LOG_DIR/results" "$LOG_DIR/digest" 9>&-; then
            parts+=(digest)
        else
            parts+=(results)
        fi
    fi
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

# build/ 和 .gradle/ 不同步，rsync 也不會刪掉它們，同一個 commit 上改 code 再跑時 gradle 可以增量編譯。
# 但換了 commit (切 branch、pr-review 別的 PR) 就要清掉：gradle 複製 dependency jar 時不會刪舊的，
# 舊版的 jar 留在 dependant-libs 裡，kafka-run-class.sh 會把新舊版本一起放進 classpath，
# 例如舊的 argparse4j 排在前面，StorageTool 就會 NoClassDefFoundError
# .git 也不同步 (很大)，build.gradle 找不到 .git 時 commitId 會是 unknown，不影響測試
echo "🔄 同步 $PROJECT_DIR -> $WORK_DIR"
mkdir -p "$WORK_DIR"
SOURCE_HEAD=$(git -C "$PROJECT_DIR" rev-parse HEAD 2>/dev/null || echo unknown)
if [ "$(cat "$WORK_DIR/.e2e-source-head" 2>/dev/null)" != "$SOURCE_HEAD" ]; then
    echo "🧽 原始碼的 commit 換了 (${SOURCE_HEAD:0:12})，清掉工作目錄裡舊的 build/ 和 .gradle/"
    find "$WORK_DIR" \( -name build -o -name .gradle \) -type d -prune -exec rm -rf {} + 2>/dev/null
fi
rsync -a --delete \
    --exclude '/.git' --exclude '/results' --exclude 'build/' --exclude '.gradle/' --exclude '__pycache__/' \
    "$PROJECT_DIR/" "$WORK_DIR/" || { echo "錯誤: rsync 失敗"; exit 1; }
rm -rf "$WORK_DIR/results"
echo "$SOURCE_HEAD" > "$WORK_DIR/.e2e-source-head"

# 先關掉已經在跑的 ducker 容器 (上一次留下的或手動起的)，不然 run_tests.sh 會沿用它們，
# 掛到的是別的目錄。放在 rsync 之後，第一次跑時工作目錄才有 ducker-ak 可以用
echo "🧹 關掉已經在跑的 ducker 容器"
down

compute_parallelism
echo "🧪 ducktape 選項: $DUCKTAPE_OPTIONS" | tee -a "$LOG_FILE"

if [ "$NATIVE" = true ]; then
    [ -f "$NATIVE_ARGS_SH" ] || { echo "錯誤: 找不到 $NATIVE_ARGS_SH"; exit 1; }
    DOCKER_BUILD_ARGS=$(bash "$NATIVE_ARGS_SH" "$WORK_DIR" 2> >(tee -a "$LOG_FILE" >&2) 9>&-)
    export DOCKER_BUILD_ARGS
fi

(
    cd "$WORK_DIR" && \
    KAFKA_NUM_CONTAINERS="$NUM_CONTAINERS" \
    image_name="$IMAGE_NAME" \
    _DUCKTAPE_OPTIONS="$DUCKTAPE_OPTIONS" \
    TC_PATHS="${TC[*]}" \
    tests/docker/run_tests.sh 9>&-
) < /dev/null 2>&1 | tee -a "$LOG_FILE"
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
echo "📦 打包: $LOG_DIR/e2e-bundle.tar.gz ($(du -h "$LOG_DIR/e2e-bundle.tar.gz" 2>/dev/null | cut -f1))"
exit "$code"
