#!/bin/bash
# 在一台機器上同時跑 Comet 的 Spark SQL 和 Iceberg 測試，照 Comet 自己的 dev/local-ci.sh。
#
# 用法: run_tests.sh <comet 目錄> <輸出目錄> <all|spark|iceberg> <要不要加跑 sql_hive: true|false>
#   需要 JAVA_HOME (JDK 17)、cargo、protoc、clang。版本和分組都由 local-ci.sh 從該分支的 ci.yml 讀，這裡不寫死。
#
# 輸出目錄裡會有:
#   status.tsv     每組一行: 名稱、passed/failed、秒數
#   usage.tsv      每 5 秒一行: 時間、階段、記憶體 (MB)、磁碟 (GB)、CPU (%)
#   logs/          每組的完整 log
#   reports/       每組的 JUnit XML
#
# 有任何一組失敗時 exit code 是 1。
#
# 跟 local-ci.sh 不同的地方只有 Iceberg：它一組跑完才跑下一組，大機器會閒著。
# 這裡先準備好一份，每組各複製一份同時跑，跟官方 CI 每組各用一台機器的意思一樣。
set -uo pipefail

comet=$(realpath "$1"); mkdir -p "$2"; out=$(realpath "$2"); suite=$3; hive=$4
work=${COMET_CI_WORK:-$PWD/comet-ci-work}
mkdir -p "$work" "$out/logs" "$out/reports"
work=$(realpath "$work")
: > "$out/status.tsv"
: > "$out/usage.tsv"

# 官方 CI 用的編譯參數 (.github/workflows/spark_sql_test_reusable.yml)
export RUSTFLAGS="-Ctarget-cpu=x86-64-v3 -Clink-arg=-fuse-ld=bfd" RUST_BACKTRACE=1
export COMET_LOCAL_CI_HOME="$work/base"

say() { printf '\n=== %s %s\n' "$(date -u +%H:%M:%S)" "$*"; }

# 決定機器大小用的紀錄
echo prepare > "$work/phase"
usage() {
    local a b idle total pidle=0 ptotal=0
    while sleep 5; do
        read -r _ a <<< "$(head -1 /proc/stat)"
        # shellcheck disable=SC2206  # 就是要照空白切開
        b=($a); idle=$(( b[3] + b[4] )); total=0
        for a in "${b[@]:0:8}"; do total=$(( total + a )); done
        printf '%s\t%s\t%s\t%s\t%s\n' "$(date +%s)" "$(cat "$work/phase")" \
            "$(free -m | awk '/^Mem:/{print $2-$7}')" "$(df -BG --output=used "$work" | tail -1 | tr -dc 0-9)" \
            "$(( 100 - 100 * (idle - pidle) / (total - ptotal > 0 ? total - ptotal : 1) ))" >> "$out/usage.tsv"
        pidle=$idle; ptotal=$total
    done
}
usage & usage_pid=$!
trap 'kill "$usage_pid" 2>/dev/null' EXIT

# --- 準備 -------------------------------------------------------------------

# local-ci.sh 沒有「只準備、不測試」的選項，複製一份，在兩個「prepare took」後面加上提早結束。
# 對不到兩個地方表示它改過了，要回來看這裡
prepare_sh="$comet/dev/.clip-local-ci-prepare.sh"
sed '/^ *ok "prepare took /a\    exit 0' "$comet/dev/local-ci.sh" > "$prepare_sh"
if [ "$(grep -A1 '^ *ok "prepare took ' "$prepare_sh" | grep -c '^    exit 0$')" -ne 2 ]; then
    echo "::error::這個分支的 dev/local-ci.sh 跟預期的不一樣，要更新 clip 的 .github/scripts/comet/run_tests.sh"
    exit 1
fi

# 每台 VM 都是全新的，依賴全部重新下載，偶爾會被 Maven Central 擋或斷線。只有下載失敗才重試，編譯失敗不重試
prepare() {
    local log="$out/logs/prepare-$1.log" attempt
    for attempt in 1 2 3; do
        say "準備 $1 (第 $attempt 次)"
        bash "$prepare_sh" "$@" 2>&1 | tee "$log" && return 0
        grep -qE 'could not retrieve sbt|ResolveException|Error downloading|download error|Connection reset|Could not transfer artifact|could not download|spurious network error|status code: (429|5[0-9][0-9])' "$log" || break
        sleep $(( attempt * 20 ))
    done
    echo "::error::準備 $1 失敗，還沒開始測試"
    printf 'prepare-%s\tfailed\t0\n' "$1" >> "$out/status.tsv"
    exit 1
}

spark_target=core
[ "$hive" = true ] && spark_target=all
# Spark 放後面：它會清掉 Maven repo 裡不完整的依賴再編譯，之後不能再有人動 Maven repo
[ "$suite" = spark ] || prepare iceberg
[ "$suite" = iceberg ] || prepare spark "$spark_target"

# --- 測試 -------------------------------------------------------------------

echo test > "$work/phase"
export SKIP_PREPARE=1
pids=()

if [ "$suite" != spark ]; then
    shards=$(python3 "$comet/dev/ci/local-ci-config.py" --print | jq -r .iceberg_shards)
    targets=(extensions runtime)
    for (( i = 1; i <= shards; i++ )); do targets+=("shard-$i"); done
    for t in "${targets[@]}"; do
        mkdir -p "$work/iceberg-$t"
        cp -a --reflink=auto "$work"/base/apache-iceberg-* "$work/iceberg-$t/" || exit 1
    done
    for t in "${targets[@]}"; do
        (
            start=$SECONDS result=passed
            COMET_LOCAL_CI_HOME="$work/iceberg-$t" bash "$comet/dev/local-ci.sh" iceberg "$t" \
                > "$out/logs/iceberg-$t.log" 2>&1 || result=failed
            printf 'iceberg-%s\t%s\t%s\n' "$t" "$result" $(( SECONDS - start )) >> "$out/status.tsv"
            say "iceberg-$t $result，$(( (SECONDS - start) / 60 )) 分鐘"
        ) &
        pids+=($!)
    done
    say "Iceberg 開始: ${targets[*]}"
fi

if [ "$suite" != iceberg ]; then
    # 各組的 log 由 local-ci.sh 寫在 logs-spark-<版本>/，這裡印的是它的進度
    (
        bash "$comet/dev/local-ci.sh" spark "$spark_target" 2>&1 | tee "$out/logs/spark.log"
        # "[local-ci] spark-sql-<名稱> passed in 1h 05m 12s"
        sed 's/\x1b\[[0-9;]*m//g' "$out/logs/spark.log" | awk '
            $1 == "[local-ci]" && $2 ~ /^spark-sql-/ && ($3 == "passed" || $3 == "failed") && $4 == "in" {
                s = 0
                for (i = 5; i <= NF; i++) {
                    v = $i + 0
                    if ($i ~ /h/) s += v * 3600; else if ($i ~ /m/) s += v * 60; else if ($i ~ /s/) { s += v; break }
                }
                printf "%s\t%s\t%d\n", $2, $3, s
            }' >> "$out/status.tsv"
    ) &
    pids+=($!)
fi
wait "${pids[@]}"

# --- 收結果 -----------------------------------------------------------------

echo collect > "$work/phase"
shopt -s nullglob
# <樹> <名稱>：把樹裡的 JUnit XML 收到 reports/<名稱>/
collect() {
    mkdir -p "$out/reports/$2"
    find "$1" \( -path '*/target/test-reports/TEST-*.xml' -o -path '*/build/test-results/*/TEST-*.xml' \) \
        -exec cp -t "$out/reports/$2" {} +
}
for log in "$work"/base/logs-spark-*/*.log; do
    name=$(basename "$log" .log)
    cp "$log" "$out/logs/spark-sql-$name.log"
    for tree in "$work"/base/apache-spark-*-"$name"; do
        collect "$tree" "spark-sql-$name"
        # Spark 測試裡的 log4j 輸出很大，失敗才留
        if grep -q "^spark-sql-$name	failed" "$out/status.tsv"; then
            find "$tree" -path '*/target/unit-tests.log' -exec gzip -c {} + > "$out/logs/spark-sql-$name.unit-tests.log.gz"
        fi
    done
    # local-ci.sh 自己中途掛掉時不會印結果，不能當成通過
    grep -q "^spark-sql-$name	" "$out/status.tsv" || printf 'spark-sql-%s\tfailed\t0\n' "$name" >> "$out/status.tsv"
done
for tree in "$work"/iceberg-*/; do collect "$tree" "$(basename "$tree")"; done
if [ "$suite" != iceberg ] && ! grep -q '^spark-sql-' "$out/status.tsv"; then
    printf 'spark-sql\tfailed\t0\n' >> "$out/status.tsv"
fi

! grep -q '	failed	' "$out/status.tsv"
