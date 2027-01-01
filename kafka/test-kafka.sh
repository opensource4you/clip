#!/bin/bash

# 在獨立的 Podman 容器裡跑 Kafka 測試。四種用法：
#   1. 完整測試：./test-kafka.sh
#      跑 ./gradlew test，失敗的測試自動重試一次
#   2. 指定測試：./test-kafka.sh -t ProducerConfigTest
#      只給測試名稱，module 自動找
#   3. 壓力測試：./test-kafka.sh -p 4 -r 30 -t ProducerConfigTest
#      同時開多個容器、每個重複跑多輪，用來驗證測試是否穩定
#   4. 互動模式：./test-kafka.sh -s
# 1 到 3 的 log 和測試報告都存在 ~/test-kafka/<時間>/，跑完會列出最慢的測試

# ==========================================
# 1. 自動偵測系統資源
# ==========================================
# 取得系統 CPU 核心數
if command -v nproc &> /dev/null; then
    TOTAL_CPU=$(nproc)
elif command -v sysctl &> /dev/null; then
    TOTAL_CPU=$(sysctl -n hw.ncpu)
else
    TOTAL_CPU=4 # 預設 fallback
fi

# 取得系統實體記憶體 (轉換為 MB)
if [ -f /proc/meminfo ]; then
    TOTAL_MEM_MB=$(( $(awk '/MemTotal/ {print $2}' /proc/meminfo) / 1024 ))
elif command -v sysctl &> /dev/null; then
    TOTAL_MEM_MB=$(( $(sysctl -n hw.memsize) / 1024 / 1024 ))
else
    TOTAL_MEM_MB=8192 # 預設 fallback 8GB
fi

# ==========================================
# 2. 設定預設變數
# ==========================================
DEFAULT_DIR="$HOME/project/kafka"
DEFAULT_LOG_ROOT="$HOME/test-kafka"
TARGET_CPU=""
TARGET_MEM=""
PROJECT_DIR_ARG=""
PARALLEL=1
ROUNDS=1
LOG_ROOT="$DEFAULT_LOG_ROOT"
INTERVAL=30
SHELL_MODE=false
DRY_RUN=false
# 完整測試時每個失敗的測試最多重試幾次，以及失敗超過幾個就不再重試 (多半是真的壞了)
FULL_TEST_RETRIES=1
FULL_TEST_RETRY_FAILURES=10
CMD_ARGS=()
TESTS=()

usage() {
    echo "用法: $(basename "$0") [選項] [本機專案目錄路徑]"
    echo ""
    echo "什麼都不帶時跑完整測試 (./gradlew test --continue)，失敗的測試會自動重試 ${FULL_TEST_RETRIES} 次。"
    echo "帶 -t 時只跑指定的測試，腳本會在專案目錄裡找出它屬於哪個 module 並組出 gradle 指令，不重試。"
    echo "再加上 -p 或 -r 就是壓力測試：同時開多個容器、每個重複執行多輪，任何一輪失敗就停掉所有容器，不重試。"
    echo "帶 -s 時進入容器的互動 shell，要跑其他 gradle 指令請用這個模式。"
    echo "除了 -s 以外，log 和測試報告 (reports.tar.gz) 都存在 log 根目錄下以啟動時間命名的目錄。"
    echo "跑完會列出最慢的測試；每一輪每個測試的耗時存在同一個目錄的 run-<編號>/times.tsv。"
    echo ""
    echo "選項:"
    echo "  -c, --cpus <數量>      每個容器的 CPU 核心數"
    echo "                         (預設: 單一容器用系統一半；多個容器時為系統核心數 / 容器數)"
    echo "  -m, --memory <大小>    每個容器的記憶體，支援單位 m, g"
    echo "                         (預設: 單一容器用系統一半；多個容器時為系統的 3/4 / 容器數)"
    echo "  -t, --test <測試>      要跑的測試：Class、Class.method 或只填 method，可重複指定，"
    echo "                         也可以用逗號或空白分開多個。名稱對應到多個檔案時全部都跑。"
    echo "                         abstract class 不會被執行，會自動略過。"
    echo "                         有 @Flaky 的會自動加上 -Pkafka.test.run.flaky=true"
    echo "  -p, --parallel <數量>  同時執行的容器數 (預設: 1)"
    echo "  -r, --rounds <次數>    每個容器重複執行的輪數 (預設: 1)"
    echo "  -s, --shell            進入容器的互動 shell，不跑測試"
    echo "  -l, --log-dir <路徑>   log 的根目錄 (預設: $DEFAULT_LOG_ROOT)"
    echo "  -i, --interval <秒>    壓力測試的進度回報間隔 (預設: 30)"
    echo "  -n, --dry-run          只印出 -t 解析出來的 gradle 指令，不啟動容器 (clip 的 kafka-junit workflow 也用這個)"
    echo "  -h, --help             顯示此幫助訊息"
    echo ""
    echo "範例:"
    echo "  $(basename "$0")"
    echo "  $(basename "$0") ~/project/kafka-3.9"
    echo "  $(basename "$0") -t ProducerConfigTest"
    echo "  $(basename "$0") -p 4 -r 30 -t ProducerConfigTest -t testClassicRebalanceCompletesWhenOverCapacityMemberIsRejected"
    echo "  $(basename "$0") -s -c 4 -m 8g ~/my-java-project"
    echo ""
    echo "若未提供路徑，預設使用: $DEFAULT_DIR"
    echo "重複執行時會自動在每個測試 task 後面加上 --rerun，否則第二輪起 Gradle 會直接跳過測試。"
}

# ==========================================
# 3. 解析命令列參數
# ==========================================
while [[ "$#" -gt 0 ]]; do
    case $1 in
        -c|--cpus) TARGET_CPU="$2"; shift ;;
        -m|--memory) TARGET_MEM="$2"; shift ;;
        -t|--test) read -ra _tests <<< "${2//,/ }"; TESTS+=("${_tests[@]}"); shift ;;
        -p|--parallel) PARALLEL="$2"; shift ;;
        -r|--rounds) ROUNDS="$2"; shift ;;
        -l|--log-dir) LOG_ROOT="$2"; shift ;;
        -i|--interval) INTERVAL="$2"; shift ;;
        -s|--shell) SHELL_MODE=true ;;
        -n|--dry-run) DRY_RUN=true ;;
        -h|--help) usage; exit 0 ;;
        --) echo "錯誤: '-- 指令' 已經移除。指定測試請用 -t，其他指令請用 -s 進容器執行"; exit 1 ;;
        -*) echo "錯誤: 不認得的選項 '$1'"; usage; exit 1 ;;
        *) PROJECT_DIR_ARG="$1" ;; # 捕捉路徑參數
    esac
    shift
done

for value in "$PARALLEL" "$ROUNDS" "$INTERVAL"; do
    if ! [[ "$value" =~ ^[1-9][0-9]*$ ]]; then
        echo "錯誤: -p、-r、-i 必須是正整數，收到 '$value'"
        exit 1
    fi
done

STRESS_MODE=false
if [ "$PARALLEL" -gt 1 ] || [ "$ROUNDS" -gt 1 ]; then
    STRESS_MODE=true
fi

if [ "$SHELL_MODE" = true ] && { [ "$STRESS_MODE" = true ] || [ "${#TESTS[@]}" -gt 0 ]; }; then
    echo "錯誤: -s 是互動模式，不能和 -t、-p、-r 一起用"
    exit 1
fi

# 只印指令時 stdout 只留指令本身，其他訊息都改到 stderr
if [ "$DRY_RUN" = true ]; then
    if [ "${#TESTS[@]}" -eq 0 ]; then
        echo "錯誤: -n 要和 -t 一起用"
        exit 1
    fi
    exec 3>&1 1>&2
fi

# 依容器數平分資源，避免多個容器互相搶 CPU 造成假的逾時
if [ -z "$TARGET_CPU" ]; then
    if [ "$PARALLEL" -gt 1 ]; then
        TARGET_CPU=$(( TOTAL_CPU / PARALLEL ))
    else
        TARGET_CPU=$(( TOTAL_CPU / 2 ))
    fi
    [[ $TARGET_CPU -lt 1 ]] && TARGET_CPU=1
fi
if [ -z "$TARGET_MEM" ]; then
    if [ "$PARALLEL" -gt 1 ]; then
        TARGET_MEM="$(( TOTAL_MEM_MB * 3 / 4 / PARALLEL ))m"
    else
        TARGET_MEM="$(( TOTAL_MEM_MB / 2 ))m"
    fi
fi

# ==========================================
# 4. 路徑與環境檢查
# ==========================================
# 如果沒有提供路徑參數，就使用預設路徑
PROJECT_DIR=$(realpath "${PROJECT_DIR_ARG:-$DEFAULT_DIR}")
GRADLE_USER_HOME="${HOME}/.gradle"

# 將工作目錄移至容器內所有使用者皆可寫入的 /tmp 目錄
CONTAINER_WORKDIR="/tmp/workspace"
CONTAINER_GRADLE_HOME="/tmp/gradle-cache"

if [ ! -d "$PROJECT_DIR" ]; then
  echo "錯誤: 找不到指定的專案目錄 '$PROJECT_DIR'"
  exit 1
fi

mkdir -p "$GRADLE_USER_HOME"

# ==========================================
# 4.1 把 -t 的測試名稱解析成 gradle 指令
# ==========================================
# 從測試名稱找出 module 和 Gradle 指令，找的是本機的專案目錄
if [ "${#TESTS[@]}" -gt 0 ]; then
    mapfile -t TEST_FILES < <(cd "$PROJECT_DIR" && find . \( -name build -o -name .git -o -name .gradle -o -name results \) -prune \
        -o -type f -path '*/src/test/*' \( -name '*.java' -o -name '*.scala' \) -print | sed 's|^\./||' | sort)

    # 從檔案裡挑出 class 不是 abstract、interface 或 trait 的，第一個參數是 class 名稱，
    # 空字串表示用檔名當 class。Gradle 的 --tests 比對的是實際執行的 class，abstract 的父類別
    # 本身不會被執行 (繼承來的測試算在子類別名下)，留著的話那個 module 會因為「No tests found」而失敗
    concrete_files() {
        local cls="$1" f c
        shift
        for f in "$@"; do
            c="$cls"
            [ -n "$c" ] || { c=$(basename "$f"); c="${c%.*}"; }
            if grep -qE "((^|[^A-Za-z0-9_])abstract[[:space:]]([^(={]*[[:space:]])?class|(^|[^A-Za-z0-9_@])(interface|trait))[[:space:]]+${c}([^A-Za-z0-9_]|\$)" "$PROJECT_DIR/$f"; then
                echo "🔎 略過 abstract 的 ${c} (${f})" >&2
            else
                echo "$f"
            fi
        done
    }

    # 列出繼承某個 class 的測試 class，給「只找到 abstract class」時的錯誤訊息用
    subclasses_of() {
        (cd "$PROJECT_DIR" && printf '%s\0' "${TEST_FILES[@]}" \
            | xargs -0 grep -l -E "(extends|with)[[:space:]]+$1([^A-Za-z0-9_]|\$)" 2>/dev/null) \
            | sed 's|.*/||; s|\.[a-z]*$||' | sort -u | head -10 | paste -sd, - | sed 's/,/, /g'
    }

    declare -A BY_MODULE=()
    MODULES=()
    FLAKY_YES=()
    FLAKY_NO=()
    for t in "${TESTS[@]}"; do
        if ! [[ "$t" =~ ^[A-Za-z0-9_.]+$ ]]; then
            echo "錯誤: 看不懂「$t」：要填 Class、Class.method 或 method"
            exit 1
        fi
        # 第一個大寫開頭的段落當 class，前面是 package (可省略)，後面是 method (可省略)
        IFS=. read -ra parts <<< "$t"
        cls=""; pkg=""; method=""
        for idx in "${!parts[@]}"; do
            if [[ "${parts[$idx]}" =~ ^[A-Z] ]]; then
                cls="${parts[$idx]}"
                pkg=$(IFS=/; echo "${parts[*]:0:$idx}")
                method="${parts[$((idx + 1))]:-}"
                break
            fi
        done

        if [ -n "$cls" ]; then
            if [ -n "$pkg" ]; then
                re="/src/test/(java|scala)/${pkg}/${cls}\.(java|scala)$"
            else
                re="/src/test/(java|scala)/(.*/)?${cls}\.(java|scala)$"
            fi
            mapfile -t files < <(printf '%s\n' "${TEST_FILES[@]}" | grep -E "$re" || true)
            if [ "${#files[@]}" -eq 0 ]; then
                echo "錯誤: 在 $PROJECT_DIR 找不到測試 class ${cls}"
                exit 1
            fi
            mapfile -t files < <(concrete_files "$cls" "${files[@]}")
            if [ "${#files[@]}" -eq 0 ]; then
                echo "錯誤: ${cls} 是 abstract class，本身不會被執行，請改填子類別"
                subs=$(subclasses_of "$cls")
                [ -n "$subs" ] && echo "       例如: ${subs}"
                exit 1
            fi
            # 同名的 class 有好幾個時，指定了 method 就只留有宣告該 method 的檔案
            # (都沒有的話可能定義在父類別，全部保留)；其餘情況全部都跑
            if [ "${#files[@]}" -gt 1 ] && [ -n "$method" ]; then
                mapfile -t declaring < <(cd "$PROJECT_DIR" && grep -l -E "(void|def)[[:space:]]+${method}[[:space:]]*\(" "${files[@]}" 2>/dev/null || true)
                [ "${#declaring[@]}" -gt 0 ] && files=("${declaring[@]}")
            fi
        else
            # 沒有 class，整個當成 method 名稱，找出宣告它的測試檔
            method="$t"
            mapfile -t files < <(cd "$PROJECT_DIR" && printf '%s\0' "${TEST_FILES[@]}" \
                | xargs -0 grep -l -E "(void|def)[[:space:]]+${method}[[:space:]]*\(" 2>/dev/null || true)
            if [ "${#files[@]}" -eq 0 ]; then
                echo "錯誤: 在 $PROJECT_DIR 找不到測試 method ${method}"
                exit 1
            fi
            abstract_files=("${files[@]}")
            mapfile -t files < <(concrete_files "" "${files[@]}")
            if [ "${#files[@]}" -eq 0 ]; then
                echo "錯誤: method ${method} 只宣告在 abstract class 裡，請改填 子類別.${method}"
                for f in "${abstract_files[@]}"; do
                    c=$(basename "$f"); c="${c%.*}"
                    subs=$(subclasses_of "$c")
                    [ -n "$subs" ] && echo "       ${c} 的子類別: ${subs}"
                done
                exit 1
            fi
        fi
        if [ "${#files[@]}" -gt 1 ]; then
            echo "🔎 ${t} 對應到 ${#files[@]} 個檔案，全部都跑 (只想跑其中一個請加上 package 或 class)"
        fi
        bare_method=false; [ -z "$cls" ] && bare_method=true
        for file in "${files[@]}"; do
            if [ "$bare_method" = true ]; then
                cls=$(basename "$file"); cls="${cls%.*}"
                t="${cls}.${method}"
            fi
            # clients/clients-integration-tests/src/test/... -> :clients:clients-integration-tests
            dir="${file%%/src/test/*}"
            module=":${dir//\//:}"
            [ -n "${BY_MODULE[$module]:-}" ] || MODULES+=("$module")
            # 同一個 module 裡同名的 class 用同一個 --tests 就涵蓋了，不要重複加
            [[ " ${BY_MODULE[$module]:-} " == *" $t "* ]] || BY_MODULE[$module]+=" $t"
            echo "🔎 ${t} 在 ${file}"

            # Kafka 預設跳過 @Flaky 的測試，帶 -Pkafka.test.run.flaky=true 則「只跑」@Flaky 的，所以要先知道這個測試有沒有標。
            # @Flaky 可以標在 class 或 method 上。判斷方式：@Flaky 出現後、下一個敘述結束前碰到的宣告就是它標的對象
            scala=0; [[ "$file" == *.scala ]] && scala=1
            read -r class_flaky method_flaky method_found total < <(awk -v cls="$cls" -v m="$method" -v scala="$scala" '
                /@Flaky/ { f = 1; total++ }
                !seen && $0 ~ ("(class|object)[ \t]+" cls "([^A-Za-z0-9_]|$)") { seen = 1; if (f) cf = 1; f = 0; next }
                m != "" && $0 ~ ("(void|def)[ \t]+" m "[ \t]*\\(") { found = 1; if (f) mf = 1 }
                /;[ \t]*$/ || /^(import|package)[ \t]/ || (scala && /^[ \t]*}[ \t]*$/) { f = 0 }
                END { print cf + 0, mf + 0, found + 0, total + 0 }
            ' "$PROJECT_DIR/$file")
            if [ "$class_flaky" = 1 ] || [ "$method_flaky" = 1 ]; then
                FLAKY_YES+=("$t")
            else
                FLAKY_NO+=("$t")
                if [ -n "$method" ] && [ "$method_found" = 0 ]; then
                    echo "⚠️  在 ${file} 找不到 method ${method} (可能定義在父類別)，當作沒有 @Flaky"
                elif [ -z "$method" ] && [ "$total" -gt 0 ]; then
                    echo "⚠️  ${cls} 裡有 ${total} 個標了 @Flaky 的測試，這次不會跑到；要跑它們請填 ${cls}.method"
                fi
            fi
        done
    done

    CMD_ARGS=(./gradlew)
    for m in "${MODULES[@]}"; do
        CMD_ARGS+=("${m}:test")
        for t in ${BY_MODULE[$m]}; do CMD_ARGS+=(--tests "$t"); done
    done
    if [ "${#FLAKY_YES[@]}" -gt 0 ]; then
        # flaky 屬性是「只跑 @Flaky」，所以有標和沒標的不能放在同一次
        if [ "${#FLAKY_NO[@]}" -gt 0 ]; then
            echo "錯誤: 有 @Flaky 的 (${FLAKY_YES[*]}) 和沒有的 (${FLAKY_NO[*]}) 不能一起跑，請分兩次"
            exit 1
        fi
        CMD_ARGS+=(-Pkafka.test.run.flaky=true)
        echo "🔎 ${FLAKY_YES[*]} 有 @Flaky，自動加上 -Pkafka.test.run.flaky=true"
    fi
elif [ "$SHELL_MODE" = false ]; then
    # 沒指定測試就跑完整測試。--continue 讓某個 module 失敗後其他 module 照跑
    CMD_ARGS=(./gradlew test --continue)
    # 只有跑一次時才重試：壓力測試就是要抓不穩定的測試，重試會把它蓋掉
    if [ "$STRESS_MODE" = false ]; then
        CMD_ARGS+=("-PmaxTestRetries=$FULL_TEST_RETRIES" "-PmaxTestRetryFailures=$FULL_TEST_RETRY_FAILURES")
    fi
fi

if [ "$DRY_RUN" = true ]; then
    echo "${CMD_ARGS[*]}" >&3
    exit 0
fi

# ==========================================
# 5. 確保映像檔包含 Git (動態建置)
# ==========================================
BASE_IMAGE="docker.io/library/eclipse-temurin:21-jdk"
CUSTOM_IMAGE="eclipse-temurin-21-jdk-with-git"

# 檢查自訂映像檔是否已存在，若不存在則透過標準輸入 (stdin) 動態建置
if ! podman image inspect "$CUSTOM_IMAGE" &> /dev/null; then
    echo "📦 首次執行或找不到自訂映像檔：正在建立包含 Git 的環境映像檔..."
    podman build -t "$CUSTOM_IMAGE" - <<EOF
FROM $BASE_IMAGE
RUN apt-get update && apt-get install -y git && rm -rf /var/lib/apt/lists/*
EOF
    echo "✅ 自訂映像檔建置完成！"
fi

# ==========================================
# 6. 組出容器內要執行的指令
# ==========================================
RUN_CMD=""
if [ "${#CMD_ARGS[@]}" -gt 0 ]; then
    # 重複執行 gradle 時必須強制重跑測試，否則第二輪起測試會被視為 up-to-date 而跳過。
    # 在每個測試 task 後面加 --rerun 只重跑該 task；--rerun-tasks 會連編譯都重來，每輪慢很多
    if [ "$ROUNDS" -gt 1 ] && [[ "${CMD_ARGS[0]}" == *gradlew ]] \
        && [[ " ${CMD_ARGS[*]} " != *" --rerun-tasks "* ]] && [[ " ${CMD_ARGS[*]} " != *" --rerun "* ]]; then
        NEW_ARGS=()
        FOUND_TEST_TASK=false
        PREV=""
        for arg in "${CMD_ARGS[@]}"; do
            NEW_ARGS+=("$arg")
            # --tests 後面那個是測試名稱 (常以 Test 結尾)，不是 task
            if [[ "$PREV" != "--tests" ]] && [[ "$arg" =~ ^:?([A-Za-z0-9_-]+:)*[A-Za-z]*[tT]est$ ]]; then
                NEW_ARGS+=(--rerun)
                FOUND_TEST_TASK=true
            fi
            PREV="$arg"
        done
        if [ "$FOUND_TEST_TASK" = true ]; then
            CMD_ARGS=("${NEW_ARGS[@]}")
        else
            # 認不出測試 task 時退回整個重跑
            CMD_ARGS=("${CMD_ARGS[0]}" --rerun-tasks "${CMD_ARGS[@]:1}")
        fi
    fi
    # 用 %q 把每個參數各自跳脫，帶引號或空白的參數才能原樣傳進容器
    RUN_CMD=$(printf '%q ' "${CMD_ARGS[@]}")
fi

# 把測試報告打包到 /out，容器結束後工作區就不見了
PACK_REPORTS="if [ -d /out ]; then
    find . -type d \\( -path '*/build/reports/tests' -o -path '*/build/test-results' \\) -print0 2>/dev/null \\
      | tar --null -czf /out/reports.tar.gz -T - 2>/dev/null
  fi"

# 在容器裡執行：從這一輪產生的 JUnit XML 取出每個測試的耗時，加到 /out/times.tsv。
# 每行是「輪數 <tab> 秒數 <tab> class > 測試名稱」。同一輪裡重試過的測試只留最久的那次。
# 只看比 /tmp/round-start 新的檔案，因為從本機複製進來的 build 目錄可能有以前的結果
TIME_FUNCTIONS=$(cat <<'EOF'
collect_times() {
  [ -d /out ] || return 0
  find . -path '*/build/test-results/*' -name 'TEST-*.xml' -newer /tmp/round-start \
      -exec grep -h '^ *<testcase ' {} + 2>/dev/null | awk -v round="$1" '
    function attr(key,    v) {
      if (!match($0, " " key "=\"[^\"]*\"")) return ""
      v = substr($0, RSTART + length(key) + 3, RLENGTH - length(key) - 4)
      gsub(/&lt;/, "<", v); gsub(/&gt;/, ">", v); gsub(/&quot;/, "\"", v)
      gsub(/&#[0-9]+;/, " ", v); gsub(/&amp;/, "\\&", v)
      return v
    }
    {
      test = attr("classname") " > " attr("name")
      t = attr("time") + 0
      if (!(test in slowest) || t > slowest[test]) slowest[test] = t
    }
    END { for (test in slowest) printf "%d\t%.3f\t%s\n", round, slowest[test], test }
  ' >> /out/times.tsv
}
show_round() {
  [ -f /out/times.tsv ] || return 0
  echo "⏱️  第 $1 輪最慢的測試:"
  awk -F'\t' -v round="$1" '$1 == round' /out/times.tsv | sort -t "$(printf '\t')" -k2,2rn | head -5 \
    | awk -F'\t' '{ sub(/^[^ ]*[.]/, "", $3); printf "     %8.3fs  %s\n", $2, substr($3, 1, 120) }'
}
EOF
)

if [ "$STRESS_MODE" = true ]; then
    RUN_CMD="$TIME_FUNCTIONS
I=0
while [ \$I -lt $ROUNDS ] && { touch /tmp/round-start; START=\$SECONDS; $RUN_CMD
}; do
  I=\$(( I + 1 ))
  echo \"Completed run: \$I (\$(( SECONDS - START ))s)\"
  collect_times \$I
  show_round \$I
done
if [ \$I -lt $ROUNDS ]; then
  echo \"STRESS FAILED in run \$(( I + 1 ))\"
  $PACK_REPORTS
  exit 1
fi
echo \"STRESS PASSED: \$I runs\""
elif [ -n "$RUN_CMD" ]; then
    # 只跑一次時不論成敗都留報告：通過的那次也看得出哪些測試是重試後才過的
    RUN_CMD="$TIME_FUNCTIONS
touch /tmp/round-start
$RUN_CMD
RC=\$?
  collect_times 1
  $PACK_REPORTS
exit \$RC"
fi

# ==========================================
# 7. 啟動 Podman (實體複製隔離)
# ==========================================
# run_container <容器名稱，可空> <掛載到 /out 的本機目錄，可空>
run_container() {
    local name="$1" output_dir="$2"
    local flags=()

    # 有終端機時才要求 TTY，這樣也能在背景執行並把輸出導到檔案
    if [ -t 0 ] && [ -t 1 ]; then
        flags+=(-it)
    fi
    [ -n "$name" ] && flags+=(--name "$name")
    if [ -n "$output_dir" ]; then
        mkdir -p "$output_dir"
        flags+=(-v "$(realpath "$output_dir"):/out:z")
    fi

    echo "🚀 啟動獨立並行測試容器 (實體複製隔離模式)..."
    echo "📂 唯讀掛載: $PROJECT_DIR -> /source_ro"
    echo "📦 專案工作區: $CONTAINER_WORKDIR (容器內獨立空間)"
    echo "⚙️  資源限制: CPU: $TARGET_CPU 核心, 記憶體: $TARGET_MEM"
    echo "---------------------------------------------------"

    podman run --rm "${flags[@]}" \
      --init \
      --stop-timeout=0 \
      --userns=keep-id \
      --cpus="$TARGET_CPU" \
      --memory="$TARGET_MEM" \
      --pids-limit=-1 \
      --ulimit nproc=16384:16384 \
      --ulimit nofile=65536:65536 \
      -e GRADLE_USER_HOME="$CONTAINER_GRADLE_HOME" \
      -e RUN_CMD="$RUN_CMD" \
      -v "$PROJECT_DIR":"/source_ro:ro,z" \
      -v "$GRADLE_USER_HOME":"$CONTAINER_GRADLE_HOME:O" \
      "$CUSTOM_IMAGE" \
      bash -c "
        echo '🔄 正在建立獨立測試環境 (複製檔案中，略過 results)...'
        mkdir -p $CONTAINER_WORKDIR
        # 用 tar 取代 cp 以便排除頂層的 results 目錄
        # --no-same-owner 避免容器內非 root 權限無法更改檔案擁有者
        tar -C /source_ro --exclude=./results -cf - . | tar -C $CONTAINER_WORKDIR --no-same-owner -xf -
        cd $CONTAINER_WORKDIR

        if [ -n \"\$RUN_CMD\" ]; then
          echo '✅ 環境準備完成！開始執行指定的指令'
          exec bash -c \"\$RUN_CMD\"
        fi

        echo '✅ 環境準備完成！現在可以執行測試 (建議使用 ./gradlew test --no-daemon)'
        echo '💡 Git 已安裝，可使用 git status 等指令進行版控操作。'
        exec bash
      "
}

# 互動模式：直接在前景跑一個容器，不留 log
if [ "$SHELL_MODE" = true ]; then
    if ! { [ -t 0 ] && [ -t 1 ]; }; then
        echo "錯誤: -s 需要終端機"
        exit 1
    fi
    run_container "" ""
    exit $?
fi

RUN_ID="$(date +%Y%m%d-%H%M%S)"
LOG_DIR="$LOG_ROOT/$RUN_ID"
mkdir -p "$LOG_DIR"

# 從 gradle 的輸出整理出失敗的測試。同一個測試先 FAILED 後來又 PASSED 就是重試後才過的
# 輸出兩種行: "flaky <測試>" 和 "failed <測試>"
test_outcomes() {
    awk '
        / > .* (PASSED|FAILED)$/ && !/^> Task / {
            status = $NF
            name = $0
            sub(/ (PASSED|FAILED)$/, "", name)
            sub(/^.*Gradle Test Executor [0-9]+ > /, "", name)
            if (status == "FAILED") failed[name] = 1; else passed[name] = 1
        }
        END {
            for (n in failed) print ((n in passed) ? "flaky " : "failed ") n
        }
    ' "$1" | sort
}

# 列出平均最慢的 10 個測試，參數是各容器的 times.tsv
slowest_tests() {
    local files=() f
    for f in "$@"; do
        [ -s "$f" ] && files+=("$f")
    done
    [ "${#files[@]}" -gt 0 ] || return 0
    echo "⏱️  最慢的測試 (平均 / 最短 / 最長，單位秒):"
    awk -F'\t' '
        {
            if (!($3 in count) || $2 < min[$3]) min[$3] = $2
            if (!($3 in count) || $2 > max[$3]) max[$3] = $2
            sum[$3] += $2
            count[$3]++
        }
        END { for (t in count) printf "%.3f\t%.3f\t%.3f\t%s\n", sum[t] / count[t], min[t], max[t], t }
    ' "${files[@]}" | sort -rn | head -10 \
        | awk -F'\t' '{ sub(/^[^ ]*[.]/, "", $4); printf "     %8.3f %8.3f %8.3f  %s\n", $1, $2, $3, substr($4, 1, 120) }'
}

# ==========================================
# 8. 只跑一次：輸出同時顯示在終端機並寫進 log
# ==========================================
if [ "$STRESS_MODE" = false ]; then
    NAME="test-kafka-$RUN_ID"
    LOG_FILE="$LOG_DIR/run-1.log"
    trap 'trap "" INT TERM; podman stop -t 0 "$NAME" &> /dev/null; echo ""; echo "🛑 已中斷，log 保留在 $LOG_FILE"; exit 130' INT TERM

    echo "📂 專案目錄: $PROJECT_DIR"
    echo "📝 log: $LOG_FILE"
    echo "🧪 指令: ${CMD_ARGS[*]}"
    run_container "$NAME" "$LOG_DIR/run-1" < /dev/null 2>&1 | tee "$LOG_FILE"
    code="${PIPESTATUS[0]}"

    echo "---------------------------------------------------"
    mapfile -t flaky < <(test_outcomes "$LOG_FILE" | sed -n 's/^flaky //p')
    mapfile -t broken < <(test_outcomes "$LOG_FILE" | sed -n 's/^failed //p')
    if [ "${#flaky[@]}" -gt 0 ]; then
        echo "⚠️  ${#flaky[@]} 個測試重試後才通過:"
        printf '     %s\n' "${flaky[@]}"
    fi
    if [ "${#broken[@]}" -gt 0 ]; then
        echo "❌ ${#broken[@]} 個測試失敗:"
        printf '     %s\n' "${broken[@]}"
    fi
    if [ "$code" = 0 ]; then
        echo "🎉 通過"
    else
        echo "💥 失敗 (結束碼 $code)"
    fi
    slowest_tests "$LOG_DIR/run-1/times.tsv"
    echo "📝 log: $LOG_FILE"
    [ -f "$LOG_DIR/run-1/reports.tar.gz" ] && echo "📊 測試報告: $LOG_DIR/run-1/reports.tar.gz"
    exit "$code"
fi

# ==========================================
# 9. 壓力測試：同時開多個容器並回報進度
# ==========================================
NAMES=()
PIDS=()
cleanup() {
    # 清理期間忽略後續的 Ctrl+C，避免重複觸發
    trap '' INT TERM
    echo ""
    echo "🛑 收到中斷，正在停止容器 (需要幾秒)..."
    podman stop -t 0 "${NAMES[@]}" &> /dev/null
    # 逐一 wait 自己啟動的容器。不帶參數的 wait 碰到已經收掉的 pid 會一直印
    # 「不是目前 shell 的子行程」並無限重試，而這裡又忽略了 Ctrl+C，會卡死
    for pid in "${PIDS[@]}"; do
        wait "$pid" 2>/dev/null
    done
    echo "✅ 已停止，log 保留在 $LOG_DIR"
    exit 130
}
trap cleanup INT TERM

echo "🚀 啟動 $PARALLEL 個容器，每個跑 $ROUNDS 輪 (每個容器 CPU: $TARGET_CPU 核心, 記憶體: $TARGET_MEM)"
echo "📂 專案目錄: $PROJECT_DIR"
echo "📝 log 目錄: $LOG_DIR"
echo "   即時輸出: tail -f $LOG_DIR/run-1.log"
echo "🧪 指令: ${CMD_ARGS[*]}"
echo "---------------------------------------------------"

for i in $(seq 1 "$PARALLEL"); do
    name="test-kafka-$RUN_ID-$i"
    NAMES+=("$name")
    run_container "$name" "$LOG_DIR/run-$i" < /dev/null &> "$LOG_DIR/run-$i.log" &
    PIDS+=($!)
done

completed() {
    grep -c '^Completed run: ' "$LOG_DIR/run-$1.log" 2>/dev/null || true
}

stress_failed() {
    grep -q '^STRESS FAILED in run ' "$LOG_DIR/run-$1.log" 2>/dev/null
}

# 每 2 秒檢查一次容器有沒有結束，每 $INTERVAL 秒印一次進度。
# 任何一個容器失敗就把其他容器都停掉：失敗一次就要去看 log 了，不用等其他容器跑完
declare -A EXIT_CODE=()
ABORTED=false
elapsed=$INTERVAL
while :; do
    alive=0
    for i in $(seq 1 "$PARALLEL"); do
        [ -n "${EXIT_CODE[$i]:-}" ] && continue
        pid="${PIDS[$((i-1))]}"
        if kill -0 "$pid" 2>/dev/null; then
            alive=$(( alive + 1 ))
            continue
        fi
        wait "$pid"
        EXIT_CODE[$i]=$?
        if [ "${EXIT_CODE[$i]}" -ne 0 ]; then
            ABORTED=true
            echo "[$(date +%H:%M:%S)]  #$i 失敗，停止其他容器..."
            # 已經印出 STRESS FAILED 的容器正在打包測試報告，讓它自己跑完，只停掉其他的
            to_stop=()
            for j in $(seq 1 "$PARALLEL"); do
                [ -n "${EXIT_CODE[$j]:-}" ] && continue
                stress_failed "$j" || to_stop+=("${NAMES[$((j-1))]}")
            done
            [ "${#to_stop[@]}" -gt 0 ] && podman stop -t 0 "${to_stop[@]}" &> /dev/null
            # 逐一 wait 收回每個容器的結束碼。不能用不帶參數的 wait：它會把子行程全部收掉，
            # 之後再 wait 某個 pid 就會出現「不是目前 shell 的子行程」，結束碼變成 127
            for j in $(seq 1 "$PARALLEL"); do
                [ -n "${EXIT_CODE[$j]:-}" ] && continue
                wait "${PIDS[$((j-1))]}"
                code=$?
                # 被停掉之前就已經失敗的，log 裡會有 STRESS FAILED，算真正的失敗；其餘的才是被我們中止的
                if [ "$code" -ne 0 ] && ! stress_failed "$j"; then
                    code=stopped
                fi
                EXIT_CODE[$j]=$code
            done
            break
        fi
    done
    [ "$ABORTED" = true ] && break

    if [ "$elapsed" -ge "$INTERVAL" ] || [ "$alive" -eq 0 ]; then
        line="[$(date +%H:%M:%S)]"
        for i in $(seq 1 "$PARALLEL"); do
            if [ -n "${EXIT_CODE[$i]:-}" ]; then
                line+="  #$i $(completed "$i")/$ROUNDS(結束)"
            else
                line+="  #$i $(completed "$i")/$ROUNDS"
            fi
        done
        echo "$line"
        elapsed=0
    fi
    [ "$alive" -eq 0 ] && break
    # sleep 放背景再 wait，Ctrl+C 才能立刻觸發 cleanup
    sleep 2 &
    wait $!
    elapsed=$(( elapsed + 2 ))
done

echo "---------------------------------------------------"
failed=0
stopped=0
for i in $(seq 1 "$PARALLEL"); do
    code="${EXIT_CODE[$i]:-1}"
    if [ "$code" = 0 ]; then
        echo "✅ #$i 通過 $(completed "$i")/$ROUNDS 輪"
    elif [ "$code" = stopped ]; then
        stopped=$(( stopped + 1 ))
        echo "⏹️  #$i 已中止，停下來之前通過 $(completed "$i")/$ROUNDS 輪"
    else
        failed=$(( failed + 1 ))
        echo "❌ #$i 在第 $(( $(completed "$i") + 1 )) 輪失敗 (結束碼 $code)，log: $LOG_DIR/run-$i.log"
        grep -E ' FAILED$' "$LOG_DIR/run-$i.log" | sort -u | head -20 | sed 's/^/     /'
        [ -f "$LOG_DIR/run-$i/reports.tar.gz" ] && echo "     測試報告: $LOG_DIR/run-$i/reports.tar.gz"
    fi
done

# 只統計通過的輪數；第 1 輪包含編譯，所以會比較久
sed -n 's/^Completed run: [0-9]* (\([0-9]*\)s)$/\1/p' "$LOG_DIR"/run-*.log | awk '
    { if (NR == 1 || $1 < min) min = $1; if ($1 > max) max = $1; sum += $1 }
    END { if (NR) printf "⏱️  每輪耗時: 平均 %d 秒，最短 %d 秒，最長 %d 秒 (第 1 輪包含編譯)\n", sum / NR, min, max }
'
slowest_tests "$LOG_DIR"/run-*/times.tsv

if [ "$failed" -eq 0 ]; then
    echo "🎉 全部通過: $PARALLEL 個容器 x $ROUNDS 輪"
    exit 0
fi
echo "💥 $failed / $PARALLEL 個容器失敗，另外 $stopped 個被中止"
exit 1
