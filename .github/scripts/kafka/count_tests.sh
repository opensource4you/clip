#!/bin/bash
# 估計這次會跑幾個 ducktape 測試，給 kafka-e2e 決定要開多大的 VM。
#
# 用法: count_tests.sh <Kafka 目錄> [ducktape 路徑...]
#   路徑是 resolve_tests.sh 的輸出：目錄、檔案、檔案::Class、檔案::Class.method；不給就是整個 tests/kafkatest。
#   stdout 印一個數字。
#
# 只數原始碼裡的 `def test_`、`@parametrize` 和 `@matrix`，不啟動 ducktape，所以幾秒就好。
# 每個 `@matrix` 只算一個，展開的組合數 (參數清單的乘積、metadata_quorum 的種類) 數不到，會低估；
# 低估只是讓小機器跑久一點，不會失敗。不數 `@matrix` 的話，像 compatibility_test_new_broker_test.py
# 只有一個 def test_ 和 26 行 @matrix，實際約 50 個測試，會被估成 1
set -euo pipefail

if [ "$#" -lt 1 ] || [ ! -d "$1/tests/kafkatest" ]; then
    echo "用法: $(basename "$0") <Kafka 目錄> [ducktape 路徑...]" >&2
    exit 1
fi
cd "$1"; shift
[ "$#" -gt 0 ] || set -- tests/kafkatest

# 一個檔案或目錄裡的測試數：每個 def test_ 算一個，每個 @parametrize 和 @matrix 各再算一個
count_in() {
    local defs params matrices
    defs=$( { grep -rhE --include='*.py' '^[[:space:]]+def test_' "$1" || true; } | wc -l)
    params=$( { grep -rhE --include='*.py' '^[[:space:]]+@parametrize\(' "$1" || true; } | wc -l)
    matrices=$( { grep -rhE --include='*.py' '^[[:space:]]+@matrix\(' "$1" || true; } | wc -l)
    echo $(( defs + params + matrices ))
}

total=0
for p in "$@"; do
    file=${p%%::*}
    [ -e "$file" ] || { echo "count_tests: 找不到 $file" >&2; exit 1; }
    if [[ "$p" == *::*.* ]]; then
        n=1                      # 檔案::Class.method
    else
        n=$(count_in "$file")    # 目錄、檔案、檔案::Class（一個檔案通常只有一個測試 class）
    fi
    total=$(( total + n ))
done
echo "$total"
