#!/bin/bash
# 把測試名稱解析成 ducktape 的測試路徑。
# kafka-e2e workflow 的 tc_paths 和本機 kafka/test-kafka-e2e.sh 的 -t 共用，規則只改這裡。
#
# 用法: resolve_tests.sh <Kafka 目錄> <測試>...
#   測試可以是：
#     Class、Class.method                 ConnectDistributedTest.test_exactly_once_source
#     只填 method                         test_exactly_once_source
#     檔名，.py 可省略                    connect_distributed_test、connect_distributed_test.py
#     ducktape 路徑 (含 / 的原樣輸出)     tests/kafkatest/tests/connect
#   名稱對應到多個測試時全部輸出。
#   stdout 一行一個路徑 (tests/kafkatest/...py 或 tests/kafkatest/...py::Class.method)，
#   訊息印到 stderr；有任何一個找不到就 exit 1。

if [ "$#" -lt 2 ]; then
    echo "用法: $(basename "$0") <Kafka 目錄> <測試>..." >&2
    exit 1
fi
PROJECT_DIR="$1"; shift
if [ ! -d "$PROJECT_DIR/tests/kafkatest" ]; then
    echo "錯誤: $PROJECT_DIR 看起來不是 Kafka 專案 (找不到 tests/kafkatest)" >&2
    exit 1
fi

mapfile -t PY_FILES < <(cd "$PROJECT_DIR" && find tests/kafkatest -name '*.py' -not -path '*/__pycache__/*' | sort)

TC=()
add_tc() {
    [[ " ${TC[*]} " == *" $1 "* ]] && return
    TC+=("$1")
    echo "🔎 $1" >&2
}
fail() { echo "錯誤: $1" >&2; exit 1; }

for t in "$@"; do
    # 含 / 的是 ducktape 路徑，原樣傳過去
    if [[ "$t" == */* ]]; then
        path="${t%%::*}"
        [ -e "$PROJECT_DIR/$path" ] || fail "在 $PROJECT_DIR 找不到 $path"
        add_tc "$t"
        continue
    fi

    # 只給檔名
    if [[ "$t" == *.py ]]; then
        mapfile -t files < <(printf '%s\n' "${PY_FILES[@]}" | grep -E "(^|/)${t//./\\.}$" || true)
        [ "${#files[@]}" -gt 0 ] || fail "在 $PROJECT_DIR/tests/kafkatest 找不到 $t"
        for f in "${files[@]}"; do add_tc "$f"; done
        continue
    fi

    [[ "$t" =~ ^[A-Za-z0-9_.]+$ ]] || fail "看不懂「$t」：要填 Class、Class.method、method、檔名或 ducktape 路徑"

    if [[ "$t" =~ ^[A-Z] ]]; then
        # Class 或 Class.method
        cls="${t%%.*}"
        method=""; [[ "$t" == *.* ]] && method="${t#*.}"
        mapfile -t files < <(cd "$PROJECT_DIR" && grep -l -E "^class[[:space:]]+${cls}[[:space:]]*[(:]" "${PY_FILES[@]}" 2>/dev/null || true)
        [ "${#files[@]}" -gt 0 ] || fail "在 $PROJECT_DIR/tests/kafkatest 找不到測試 class ${cls}"
        for f in "${files[@]}"; do
            if [ -n "$method" ]; then
                if ! grep -q -E "^[[:space:]]+def[[:space:]]+${method}[[:space:]]*\(" "$PROJECT_DIR/$f"; then
                    echo "⚠️  在 $f 找不到 method ${method} (可能定義在父類別)，照樣交給 ducktape" >&2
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
            fail "在 $PROJECT_DIR/tests/kafkatest 找不到測試檔 ${t}.py 或測試 method ${t}"
        fi
        for f in "${files[@]}" "${found[@]}"; do add_tc "$f"; done
    fi
done

printf '%s\n' "${TC[@]}"
