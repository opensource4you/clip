#!/bin/bash
# 跑 Comet 在 PR 上的測試：Rust、Comet 自己的測試、Spark SQL、Iceberg、TPC 和各種檢查。
# comet-ci workflow 和 comet/test-comet.sh 都用這支。
#
# 用法: run_tests.sh <comet 目錄> <輸出目錄> <要跑的組>...
#   all        下面全部都跑：官方 pr_build_linux.yml 在 PR 上的每個 job、Spark SQL、Iceberg，
#              還有官方在合併前才跑的 sql_hive、PyArrow UDF、Delta 和 benchmark 的編譯檢查
#   rust       Rust 的 clippy 和測試
#   comet      Comet 自己的 Scala 測試
#   spark      Spark SQL 的 catalyst、sql_core 和 sql_hive
#   iceberg    Iceberg 的測試
#   pyarrow    PyArrow UDF 的測試，Spark 4.x 每個版本一組
#   tpc        TPC-H 和 TPC-DS 的查詢結果對不對
#   checks     格式檢查，和其他只編譯就好的檢查
#   或是一組的名字: comet-scans、catalyst、sql_core-1、iceberg-shard-1、tpch、lint ...
#   nightly    官方每天才跑的：其他 Spark 版本的 Spark SQL 和 Comet 測試、其他版本的 Iceberg、Delta、Miri。
#              all 不包含這些
#   full       all 加上 nightly
#   list       印出有哪些組就結束
#
# 環境變數:
#   JAVA_HOME          JDK 17。其他工具見 comet/test-comet.sh 的映像檔
#   COMET_CI_WORK      放原始碼和編譯結果的地方 (預設 ./comet-ci-work)，留著的話下次只編譯有改的
#   COMET_CI_PARALLEL  同時跑幾組，0 是全部一起跑 (預設 0)
#   COMET_CI_TIMEOUT   一組最多跑幾分鐘，超過就停掉算失敗，0 是不限制 (預設 0)
#   COMET_CI_TZ        進度的時間用哪個時區 (預設 UTC)，不影響測試
#   COMET_CI_PREPARE   1 就只下載和編譯，不跑測試，做映像檔用 (預設 0)
#   COMET_CI_USAGE     1 就記錄機器用量，整台機器只跑這個時才有意義 (預設 1)
#
# 輸出目錄裡會有:
#   status.tsv     每組一行: 名稱、passed/failed、秒數
#   progress.tsv   現在的狀況，每行一個: preparing/running/waiting、名稱、從什麼時候開始 (epoch 秒)
#   usage.tsv      每 5 秒一行: 時間、階段、記憶體 (MB)、磁碟 (GB)、CPU (%)、有工作在等 CPU 和等磁碟的時間 (%)
#   logs/          每組的完整 log
#   reports/       每組的 JUnit XML (rust 和檢查沒有，看 log)
#
# 有任何一組失敗時 exit code 是 1。
#
# 版本、分組和參數都從該分支讀，這裡不寫死：Spark SQL 和 Iceberg 用它的 dev/local-ci.sh，
# 其他的用 pr_build.py 讀官方的 workflow。
# local-ci.sh 的 Iceberg 是一組跑完才跑下一組，大機器會閒著，所以這裡只用它來準備和跑「一組」，
# 同時跑幾組由這裡決定。同時跑時每組各複製一份編譯好的原始碼，跟官方 CI 每組各用一台機器的意思一樣。
set -uo pipefail

[ $# -ge 3 ] || { sed -n '2,/^set /p' "$0" | sed '/^set /d; s/^# \{0,1\}//'; exit 2; }
comet=$(realpath "$1"); mkdir -p "$2"; out=$(realpath "$2"); shift 2
here=$(dirname "$(realpath "${BASH_SOURCE[0]}")")
work=${COMET_CI_WORK:-$PWD/comet-ci-work}
parallel=${COMET_CI_PARALLEL:-0}

say() { printf '\n=== %s %s\n' "$(TZ=${COMET_CI_TZ:-UTC0} date +%H:%M:%S)" "$*"; }

# --- 要跑哪些組 -------------------------------------------------------------

config=$(cd "$comet" && python3 dev/ci/local-ci-config.py --print) || { echo "::error::讀不到 Comet 的 CI 設定"; exit 1; }
mapfile -t rows < <(jq -r '.rows[]' <<< "$config")
own=$(cd "$comet" && python3 "$here/pr_build.py" list) || { echo "::error::讀不到 Comet 的 pr_build_linux.yml"; exit 1; }
declare -A kind=()
while IFS=$'\t' read -r g k; do kind[$g]=$k; done <<< "$own"
of_kind() { awk -F'\t' -v k="$1" '$2 == k { print $1 }' <<< "$own"; }
mapfile -t comet_own < <(of_kind comet)
mapfile -t tpc < <(of_kind tpc)
mapfile -t pyarrow < <(of_kind pyarrow)
mapfile -t checks < <(of_kind checks)
# 工作目錄留著時可能有好幾個版本的 Spark 和 Iceberg，只用這個分支要的那個
declare -A source_of=(
    [spark]="apache-spark-$(jq -r '.spark[.spark_default].full' <<< "$config")"
    [iceberg]="apache-iceberg-$(jq -r '.iceberg[.iceberg_default].full' <<< "$config")"
)
iceberg=(iceberg-extensions iceberg-runtime)
for (( i = 1; i <= $(jq -r .iceberg_shards <<< "$config"); i++ )); do iceberg+=("iceberg-shard-$i"); done
known=("${comet_own[@]}" "${rows[@]}" "${iceberg[@]}" rust "${pyarrow[@]}" "${tpc[@]}" "${checks[@]}")

# 官方每天才跑的。base_of 是預設版本裡對應的組，comet_of 是要用哪一份編譯好的 Comet (- 是預設的那份)，
# needs 是要等哪一個準備工作做完，version_of 是 Spark 或 Iceberg 的版本
nightly=()
declare -A base_of=() comet_of=() needs=() version_of=() build_opts=()
extra=$(cd "$comet" && python3 "$here/pr_build.py" list-nightly) || { echo "::error::讀不到 Comet 每天才跑的測試"; exit 1; }
while IFS=$'\t' read -r g k b; do
    [ -n "$g" ] || continue
    nightly+=("$g"); kind[$g]=$k comet_of[$g]=$b base_of[$g]=${g%-spark[0-9]*}
    [ "$b" = - ] || needs[$g]="comet-$b"
done <<< "$extra"
while IFS=$'\t' read -r b k; do [ -z "$b" ] || build_opts[$b]=$k; done < <(cd "$comet" && python3 "$here/pr_build.py" builds)
while read -r v full; do
    source_of[spark-$v]="apache-spark-$full"
    for g in "${rows[@]}"; do nightly+=("$g-spark$v"); version_of[$g-spark$v]=$v base_of[$g-spark$v]=$g needs[$g-spark$v]="spark-$v"; done
done < <(jq -r '.spark_default as $d | .spark | to_entries[] | select(.key != $d) | "\(.key) \(.value.full)"' <<< "$config")
while read -r v full; do
    source_of[iceberg-$v]="apache-iceberg-$full"
    for g in "${iceberg[@]}"; do nightly+=("$g-$v"); version_of[$g-$v]=$v base_of[$g-$v]=$g needs[$g-$v]="iceberg-$v"; done
done < <(jq -r '.iceberg_default as $d | .iceberg | to_entries[] | select(.key != $d) | "\(.key) \(.value.full)"' <<< "$config")

groups=()
add() {
    local g
    for g in "$@"; do [[ " ${groups[*]} " == *" $g "* ]] || groups+=("$g"); done
}
for want in "$@"; do
    case "$want" in
        list)    printf '%s\n' "${known[@]}" "${nightly[@]}"; exit 0 ;;
        all)     add "${known[@]}" ;;
        nightly) add "${nightly[@]}" ;;
        full)    add "${known[@]}" "${nightly[@]}" ;;
        comet)   add "${comet_own[@]}" ;;
        spark)   add "${rows[@]}" ;;
        iceberg) add "${iceberg[@]}" ;;
        pyarrow) add "${pyarrow[@]}" ;;
        tpc)     add "${tpc[@]}" ;;
        checks)  add "${checks[@]}" ;;
        *)
            want=${want#spark-sql-}
            if [[ " ${known[*]} ${nightly[*]} " != *" $want "* ]]; then
                echo "::error::沒有「$want」這一組，可以用: all nightly full comet spark iceberg pyarrow tpc checks ${known[*]} ${nightly[*]}"
                exit 1
            fi
            add "$want" ;;
    esac
done
[ ${#groups[@]} -gt 0 ] || { echo "::error::這個分支沒有「$*」的測試，可能太舊，要先跟 main 同步"; exit 1; }
# 久的先開始，最後才不會只剩一兩組在跑。順序照 2027-01-01 全部一起跑 (128 核) 的實測，不在裡面的 (新加的組) 放最後
slow_first=(miri-hash-kernels sql_core-1 sql_core-4 sql_core-3 sql_core-2 comet-expressions sql_hive-1 sql_hive-3 comet-exec iceberg-extensions
    sql_hive-4 comet-scans tpcds iceberg-shard-1 iceberg-shard-2 rust iceberg-shard-3 comet-shuffle iceberg-shard-4
    delta pyarrow-udf-spark-4.1 pyarrow-udf-spark-4.2 pyarrow-udf-spark-4.0 sql_hive-2 tpch delta-build-gate catalyst)
sorted=()
# 其他版本的照預設版本的那組排
for b in "${slow_first[@]}"; do
    for g in "${groups[@]}"; do [ "${base_of[$g]:-$g}" != "$b" ] || sorted+=("$g"); done
done
for g in "${groups[@]}"; do [[ " ${sorted[*]} " == *" $g "* ]] || sorted+=("$g"); done
groups=("${sorted[@]}")

spark_groups=() iceberg_groups=() comet_groups=() versions=()
for g in "${groups[@]}"; do
    [ -z "${needs[$g]:-}" ] || { [[ " ${versions[*]} " == *" ${needs[$g]} "* ]] || versions+=("${needs[$g]}"); continue; }
    case "${kind[$g]:-}" in
        rust | pyarrow | checks) ;;
        comet | tpc | delta) comet_groups+=("$g") ;;
        *) if [[ "$g" == iceberg-* ]]; then iceberg_groups+=("$g"); else spark_groups+=("$g"); fi; needs[$g]=default ;;
    esac
done
if [ "$parallel" -eq 0 ] || [ "$parallel" -gt ${#groups[@]} ]; then parallel=${#groups[@]}; fi

mkdir -p "$work" "$out/logs" "$out/reports"
work=$(realpath "$work")
: > "$out/status.tsv"

# 官方 CI 用的編譯參數 (.github/workflows/spark_sql_test_reusable.yml)
export RUSTFLAGS="-Ctarget-cpu=x86-64-v3 -Clink-arg=-fuse-ld=bfd" RUST_BACKTRACE=1
export COMET_LOCAL_CI_HOME="$work/base"

# --- 機器用量，決定機器大小用 ----------------------------------------------

echo prepare > "$work/phase"
usage() {
    local a b idle total cpu io pidle=0 ptotal=0 pcpu=0 pio=0
    while sleep 5; do
        read -r _ a <<< "$(head -1 /proc/stat)"
        # shellcheck disable=SC2206  # 就是要照空白切開
        b=($a); idle=$(( b[3] + b[4] )); total=0
        for a in "${b[@]:0:8}"; do total=$(( total + a )); done
        # 累計有多少微秒有工作在等，5 秒的差除以 50000 就是 %
        cpu=$(sed -n 's/^some.*total=//p' /proc/pressure/cpu 2> /dev/null); io=$(sed -n 's/^some.*total=//p' /proc/pressure/io 2> /dev/null)
        cpu=${cpu:-0} io=${io:-0}
        [ "$ptotal" -gt 0 ] && printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$(date +%s)" "$(cat "$work/phase")" \
            "$(free -m | awk '/^Mem:/{print $2-$7}')" "$(df -BG --output=used "$work" | tail -1 | tr -dc 0-9)" \
            "$(( 100 - 100 * (idle - pidle) / (total - ptotal > 0 ? total - ptotal : 1) ))" \
            "$(( (cpu - pcpu) / 50000 ))" "$(( (io - pio) / 50000 ))" >> "$out/usage.tsv"
        pidle=$idle; ptotal=$total; pcpu=$cpu; pio=$io
    done
}
if [ "${COMET_CI_USAGE:-1}" = 1 ]; then
    : > "$out/usage.tsv"
    usage & usage_pid=$!
    trap 'kill "$usage_pid" 2>/dev/null' EXIT
fi

# --- 準備 -------------------------------------------------------------------

# Comet 的 rust-toolchain.toml 會讓第一個 cargo 補裝元件，好幾組同時裝會壞掉，所以先裝好
(cd "$comet/native" && cargo --version) || { echo "::error::Rust 裝不起來"; exit 1; }

# Maven Central 會擋一次下載太多的 IP，每次都從頭下載的新機器很容易碰到。照官方 CI 的設定改用 Google 的鏡像站
mirror_env="$work/mirror.env"; : > "$mirror_env"
(cd "$comet" && python3 "$here/pr_build.py" mirror > "$work/mirror.sh" && GITHUB_ENV="$mirror_env" RUNNER_TEMP="$work" bash -eo pipefail "$work/mirror.sh") || exit 1
# 官方設定的鏡像站在美國，從台灣下載每個檔案都要等來回，準備時間會多十幾分鐘。Google 在亞洲也有一份一樣的，挑連得比較快的
mirror_us=https://maven-central.storage-download.googleapis.com/maven2 mirror_asia=https://maven-central-asia.storage-download.googleapis.com/maven2
mirror_ms() {
    local t total=0 file=org/scala-lang/scala-library/2.13.17/scala-library-2.13.17.pom
    for _ in 1 2 3; do
        t=$(curl -fsS -o /dev/null -m 10 -w '%{time_total}' "$1/$file" 2> /dev/null) || t=10
        total=$(( total + $(awk -v t="$t" 'BEGIN {print int(t * 1000)}') ))
    done
    echo "$total"
}
if grep -q "$mirror_us" "$mirror_env"; then
    ms_us=$(mirror_ms "$mirror_us") ms_asia=$(mirror_ms "$mirror_asia")
    echo "鏡像站下載 3 個小檔案：美國 $ms_us 毫秒，亞洲 $ms_asia 毫秒"
    if [ "$ms_asia" -lt "$ms_us" ]; then
        sed -i "s#$mirror_us#$mirror_asia#g" "$mirror_env" "$work/maven-central-mirror-settings.xml" \
            "$HOME/.sbt/repositories" "$HOME/.gradle/init.d/maven-central-mirror.gradle" || exit 1
    fi
fi
while IFS= read -r line; do export "${line?}"; done < "$mirror_env"
mirror_args=${MAVEN_ARGS:-}
if [ -n "${DEFAULT_ARTIFACT_REPOSITORY:-}" ]; then
    # 官方的設定不包含 coursier，跑 scalafix 時會用到。Spark 的 sbt 設定寫死美國的鏡像站，也一起換
    printf '%s\n' "central.from=https://repo1.maven.org/maven2" "central.to=${DEFAULT_ARTIFACT_REPOSITORY%/}" > "$work/coursier-mirror.properties"
    [ "${DEFAULT_ARTIFACT_REPOSITORY%/}" = "$mirror_us" ] || \
        printf '%s\n' "us.from=$mirror_us" "us.to=${DEFAULT_ARTIFACT_REPOSITORY%/}" >> "$work/coursier-mirror.properties"
    export COURSIER_MIRRORS="$work/coursier-mirror.properties"
fi
[ -n "$mirror_args" ] || echo "::warning::這個分支沒有鏡像站的設定，直接從 Maven Central 下載"

# local-ci.sh 沒有「只準備、不測試」的選項，複製一份，在兩個「prepare took」後面加上提早結束。
# 對不到兩個地方表示它改過了，要回來看這裡。
# local-ci.sh 的 Iceberg 準備時不編譯，會變成每組各自下載和編譯一次，所以在這裡先編譯好，工作寫在 CLIP_GRADLE。
# 另外加一個 comet：把 Comet 和它的測試編譯好，用自己的 Maven repo，因為 sbt 和 Gradle 用的那份後面會被清理。
# Iceberg 和 Spark 準備時不再重新編譯 Comet，見 reuse_comet.sh
prepare_sh="$comet/dev/.clip-local-ci-prepare.sh"
# shellcheck disable=SC2016  # 寫進複製的那份，執行時才展開
sed '/^ *ok "prepare took /a\    if [ -n "${CLIP_GRADLE:-}" ]; then target=prepare; gradlew ${CLIP_GRADLE//@/${SPARK}_$SCALA}; fi; exit 0' "$comet/dev/local-ci.sh" > "$prepare_sh"
if [ "$(grep -A1 '^ *ok "prepare took ' "$prepare_sh" | grep -c '; exit 0$')" -ne 2 ]; then
    echo "::error::這個分支的 dev/local-ci.sh 跟預期的不一樣，要更新 clip 的 .github/scripts/comet/run_tests.sh"
    exit 1
fi
maven_opts=$(cd "$comet" && python3 "$here/pr_build.py" maven-opts) || exit 1
sed -i "/^\[ \$# -ge 1 \] || usage/i\\
if [ \"\${1:-}\" = comet ]; then\\
  setup_jdk 17; build_native; export MAVEN_ARGS=\"$mirror_args -Dmaven.repo.local=$work/m2\"\\
  install_comet $maven_opts; exit 0\\
fi\\
. \"$here/reuse_comet.sh\"" "$prepare_sh"
if ! grep -q '^  install_comet .*; exit 0$' "$prepare_sh" || ! grep -q '^install_comet() {$' "$prepare_sh"; then
    echo "::error::這個分支的 dev/local-ci.sh 跟預期的不一樣，要更新 clip 的 .github/scripts/comet/run_tests.sh"
    exit 1
fi
# 其他版本的 sbt 從哪裡拿 Comet，見 reuse_comet.sh
# shellcheck disable=SC2016  # 寫進複製的那份，執行時才展開
sed -i 's/-Dsbt\.log\.noformat=true/& ${CLIP_REPO:+-Dmaven.repo.local=$CLIP_REPO}/' "$prepare_sh"
if [ "$(grep -c 'noformat=true .{CLIP_REPO' "$prepare_sh")" -ne 2 ]; then
    echo "::error::這個分支的 dev/local-ci.sh 跟預期的不一樣，要更新 clip 的 .github/scripts/comet/run_tests.sh"
    exit 1
fi
# Spark 4.1 和 4.2 用的 sbt (1.10 到 1.13.1) 在 Comet 的 jar 換掉後，會把 sql/core 的測試全部重編，多花七分多鐘：
# https://github.com/sbt/zinc/issues/1794。換成修好的版本，Spark 自己升級後這段就不會做事
# shellcheck disable=SC2016  # 寫進複製的那份，執行時才展開
sed -i '/^ *apply_diff "$dest" "$REPO\/dev\/diffs\/$FULL.diff"$/a\    sed -i -E "s/^sbt\\.version=1\\.(1[0-2]\\..*|13\\.[01])$/sbt.version=1.13.2/" "$dest/project/build.properties"' "$prepare_sh"
if ! grep -q 'sbt.version=1.13.2' "$prepare_sh"; then
    echo "::error::這個分支的 dev/local-ci.sh 跟預期的不一樣，要更新 clip 的 .github/scripts/comet/run_tests.sh"
    exit 1
fi
export CLIP_M2="$work/m2" CLIP_SCRIPTS="$here"

# 第一次要把依賴全部下載，偶爾會被 Maven Central 擋或斷線。只有下載失敗才重試，編譯失敗不重試
download_failed='could not retrieve sbt|ResolveException|Error downloading|download error|Connection reset|Could not transfer artifact|Could not (GET|HEAD) |[Cc]ould not download|Failed to fetch|spurious network error|npm (ERR|error) network|scalafix download failed|status code:? (429|5[0-9][0-9])'
prepare() { attempt_prepare "$1" bash "$prepare_sh" "$@"; }
attempt_prepare() {
    local name=$1 log="$out/logs/prepare-$1.log" attempt; shift
    for attempt in 1 2 3; do
        say "準備 $name (第 $attempt 次)"
        "$@" 2>&1 | tee "$log" && return 0
        grep -qE "$download_failed" "$log" || break
        sleep $(( attempt * 20 ))
    done
    echo "::error::準備 $name 失敗"
    printf 'prepare-%s\tfailed\t0\n' "$name" >> "$out/status.tsv"
    exit 1
}

# 其他版本的準備。跟預設版本分開放，才能同時準備：
#   versions/<Spark 和 Scala 版本>/comet、m2   用那個版本編譯好的 Comet，和它的 Maven repo
#   versions/repo                             只放編譯好的 Comet，sbt 和 Gradle 從這裡拿，其他依賴它們自己下載
versions_dir="$work/versions"
compile_comet() {
    local key=$1 dir="$versions_dir/$1" a
    mkdir -p "$dir/comet" "$versions_dir/repo/org/apache/datafusion" || return 1
    rsync -a --delete --filter=':- .gitignore' "$comet/" "$dir/comet/" || return 1
    mkdir -p "$dir/comet/native/target/ci" "$dir/comet/native/target/release"
    cp -p "$comet/native/target/ci/"lib*.so "$dir/comet/native/target/ci/" && cp -p "$comet/native/target/ci/"lib*.so "$dir/comet/native/target/release/" || return 1
    [ -d "$dir/m2" ] || { cp -a --reflink=auto "$work/m2" "$dir/m2.part" && mv "$dir/m2.part" "$dir/m2"; } || return 1
    # shellcheck disable=SC2086  # 好幾個參數
    (cd "$dir/comet" && MAVEN_ARGS="$mirror_args -Dmaven.repo.local=$dir/m2" ./mvnw -B install -Prelease -DskipTests ${build_opts[$key]}) || return 1
    for a in "$dir/m2/org/apache/datafusion/"*"$key"; do
        rm -rf "$versions_dir/repo/org/apache/datafusion/${a##*/}" && cp -a "$a" "$versions_dir/repo/org/apache/datafusion/" || return 1
    done
}
# 名字是 needs 裡的：comet-<key>、spark-<版本>、iceberg-<版本>
prepare_version() {
    local name=$1 v=${1#*-} g targets=()
    case "$name" in
        comet-*) attempt_prepare "$name" compile_comet "$v" ;;
        spark-*)
            for g in "${groups[@]}"; do [ "${needs[$g]:-}" != "$name" ] || targets+=("${base_of[$g]}"); done
            attempt_prepare "$name" env CLIP_REPO="$versions_dir/repo" bash "$prepare_sh" spark "$v" "${targets[@]}" ;;
        iceberg-*)
            for g in "${groups[@]}"; do [ "${needs[$g]:-}" != "$name" ] || targets+=("${base_of[$g]}"); done
            attempt_prepare "$name" env CLIP_REPO="$versions_dir/repo" CLIP_GRADLE="$(gradle_tasks "${targets[@]}")" bash "$prepare_sh" iceberg "$v" ;;
    esac
}

# --- 測試 -------------------------------------------------------------------

# 官方每組各用一台機器，所以有的測試把檔案寫在 /tmp 底下固定的名字，同時跑兩組就會互相蓋到。
# 讓每組有自己的 /tmp，要容器有 SYS_ADMIN (test-comet.sh 會給)，測試本身拿不到這個權限
private_tmp=""
if [ "$parallel" -gt 1 ]; then
    # shellcheck disable=SC2016  # 換好 /tmp 才展開
    if unshare -m bash -c 'mount --bind "$0" /tmp && setpriv --bounding-set=-sys_admin true' "$out" 2> /dev/null; then private_tmp=1
    else echo "不能讓每組有自己的 /tmp，同時跑的組可能互相影響"; fi
fi
# Gradle 的 daemon 會留給下一組用，但它還在上一組的 /tmp 和 CPU 裡，所以每組自己開一個，跑完就關
[ "$parallel" -le 1 ] || export GRADLE_OPTS="${GRADLE_OPTS:-} -Dorg.gradle.daemon=false"
# limited <組> <指令>...: 卡住的測試不要讓整台機器一直等它，超過時間就停掉。
# 有 CLIP_TREE 時，這一組在 CLIP_TREE_AT 看到的是它自己那份原始碼
limited() {
    local tmp="$work/tmp/$1"; shift
    if [ -z "$private_tmp" ]; then timeout -k 60 "${COMET_CI_TIMEOUT:-0}m" "$@"; return; fi
    rm -rf "$tmp"; mkdir -p "$tmp"; chmod 1777 "$tmp"
    # shellcheck disable=SC2016  # 換好 /tmp 才展開
    timeout -k 60 "${COMET_CI_TIMEOUT:-0}m" unshare -m \
        bash -c '{ [ -z "${CLIP_TREE:-}" ] || mount --bind "$CLIP_TREE" "$CLIP_TREE_AT"; } && mount --bind "$0" /tmp && exec setpriv --bounding-set=-sys_admin -- "$@"' "$tmp" "$@"
}

# 官方 pr_build_linux.yml 裡的 job
run_own_group() {
    local g=$1 tree=$2 bin="$work/bin/$1" from="$comet" m2="$work/m2"
    if [ "${comet_of[$g]:--}" != - ]; then from="$versions_dir/${comet_of[$g]}/comet" m2="$versions_dir/${comet_of[$g]}/m2"; fi
    # 官方每個 job 各用一台機器，這裡是同一台一起跑，會動到整台機器的步驟要換掉：
    # apt-get 等別組裝完；update-alternatives 換 gcc、npm install -g 和 git config --global 都只影響這一組
    rm -rf "$bin"; mkdir -p "$tree" "$bin"
    # shellcheck disable=SC2016  # 寫進檔案，執行時才展開
    printf '#!/bin/bash\nexec flock "%s" /usr/bin/apt-get "$@"\n' "$work/apt-get.lock" > "$bin/apt-get"
    # shellcheck disable=SC2016
    printf '#!/bin/bash\nwhile [ $# -gt 0 ]; do\n  case $1 in --install | --slave) ln -sf "$4" "$(dirname "$0")/$3"; shift 4 ;; *) shift ;; esac\ndone\n' > "$bin/update-alternatives"
    chmod +x "$bin"/*
    ln -s "$(command -v python3)" "$bin/python"
    export CLIP_TMP="$bin" NPM_CONFIG_PREFIX="$bin/npm" GIT_CONFIG_GLOBAL="$bin/gitconfig" PATH="$bin:$bin/npm/bin:$PATH"
    git config --global safe.directory '*'
    export MAVEN_ARGS="$mirror_args -Dmaven.repo.local=$work/m2"
    if [ "$g" = rust ]; then
        # 這份留著，裡面有 debug 版的編譯結果，下次只編譯有改的。編譯時產生的檔案都在 .gitignore 裡，不要動
        rsync -a --delete --filter=':- .gitignore' "$comet/" "$tree/" || return 1
        export MAVEN_ARGS="$mirror_args -Dmaven.repo.local=$work/rust/m2"
        export RUSTFLAGS="-Clink-arg=-fuse-ld=bfd"
        # 連結一個測試執行檔要好幾 GB 記憶體，同時連結太多個會被 OOM 砍掉：debug info 只留行號 (每個約 2 GB)，
        # 而且最多同時編譯 4 個，跟官方 4 核的機器一樣
        export CARGO_PROFILE_DEV_DEBUG=line-tables-only
        [ "$(nproc)" -le 4 ] || export CARGO_BUILD_JOBS=4
    elif [[ "${kind[$g]}" =~ ^(checks|pyarrow)$ ]]; then
        # 只要原始碼。有的檢查看編譯完有沒有檔案被改過，所以先把現在的樣子 commit 起來
        rsync -a --delete --exclude=/.git --exclude=/dev/.clip-local-ci-prepare.sh --filter=':- .gitignore' "$comet/" "$tree/" || return 1
        git -C "$tree" init -q && git -C "$tree" add -A && git -C "$tree" -c user.name=clip -c user.email=clip@localhost commit -q --allow-empty -m base || return 1
        export CARGO_PROFILE_DEV_DEBUG=line-tables-only  # 原因同上
        # PyArrow 的組會 install 用 debug 版編譯的 Comet，不能裝到大家共用的那份
        if [ "$parallel" -gt 1 ] || [ "${kind[$g]}" = pyarrow ]; then
            mkdir -p "$bin/m2"
            [ ! -d "$work/m2" ] || cp -a --reflink=auto "$work/m2/." "$bin/m2/" || return 1
            export MAVEN_ARGS="$mirror_args -Dmaven.repo.local=$bin/m2"
        fi
    elif [ "$tree" != "$comet" ]; then
        rsync -a --exclude=/native/target/ "$from/" "$tree/" || return 1
        # 每組自己一份 Maven repo，同時 install 才不會互相蓋到。maven.repo.local.tail 不能用，flatten plugin 看不懂
        # libcomet 旁邊還有一個給 CometNativeUdfSuite 用的 libcomet_test_udfs
        mkdir -p "$tree/native/target/release"
        cp "$comet/native/target/ci/"lib*.so "$tree/native/target/release/" || return 1
        # 測試啟動的 HDFS 預設用固定的 port (9866 等)，同時跑兩個 Comet 版本會搶，改成用沒人用的
        if [ "$parallel" -gt 1 ] && [ "${kind[$g]}" = comet ] && [ ! -e "$tree/spark/src/test/resources/hdfs-site.xml" ]; then
            {
                echo '<!-- Licensed to the Apache Software Foundation (ASF) under one or more contributor license agreements. Licensed under the Apache License, Version 2.0: http://www.apache.org/licenses/LICENSE-2.0 -->'
                echo '<configuration>'
                printf '  <property><name>dfs.datanode.%s</name><value>127.0.0.1:0</value></property>\n' address http.address ipc.address
                echo '</configuration>'
            } > "$tree/spark/src/test/resources/hdfs-site.xml" || return 1
        fi
        # Delta 的步驟從官方編譯的位置拿
        [ "${kind[$g]}" != delta ] || { mkdir -p "$tree/native/target/ci" && cp "$comet/native/target/ci/"lib*.so "$tree/native/target/ci/"; } || return 1
        cp -a --reflink=auto "$m2" "$tree/.clip-m2" || return 1
        export MAVEN_ARGS="$mirror_args -Dmaven.repo.local=$tree/.clip-m2"
    fi
    cd "$tree" && python3 "$here/pr_build.py" script "$g" > "$bin/steps.sh" && limited "$g" bash "$bin/steps.sh"
}

# 跑一組。同時跑時用自己的一份原始碼，跑完就刪；一組接一組跑時直接用準備好的那份。
# 檢查、PyArrow 和 TPC 會在原始碼裡留下東西，其他 Spark 版本的 Comet 在別的地方，所以都用自己的一份
run_group() {
    local g=$1 name=$1 what target home="$work/base" temp="" start=$SECONDS result tree marker attempt code
    local base=${base_of[$1]:-$1} v=${version_of[$1]:-} src local_ci=(bash "$comet/dev/local-ci.sh") CLIP_TREE="" CLIP_TREE_AT=""
    if [ -n "${kind[$g]:-}" ]; then what=own
    elif [[ "$base" == iceberg-* ]]; then what=iceberg target=${base#iceberg-}
    else what=spark target=$base name=spark-sql-$g; fi
    src=${source_of[$what${v:+-$v}]:-}
    # 其他版本的 sbt 和 Gradle 要知道去哪裡拿 Comet，只有改過的那份 local-ci.sh 會看
    [ -z "$v" ] || local_ci=(env CLIP_REPO="$versions_dir/repo" bash "$prepare_sh")
    { [ "$parallel" -gt 1 ] || [[ "${kind[$g]:-}" =~ ^(checks|pyarrow|tpc|delta)$ ]] || [ "${comet_of[$g]:--}" != - ]; } \
        && [ "$g" != rust ] && temp="$work/run/$name" && rm -rf "$temp" && mkdir -p "$temp"
    if [ $what = own ]; then
        tree=${temp:-$comet}; [ "$g" = rust ] && tree="$work/rust/comet"
    elif [ -n "$temp" ]; then
        home=$temp
        if ! cp -a --reflink=auto "$work/base/$src" "$home/"; then
            echo "複製原始碼失敗，磁碟可能滿了" | tee "$out/logs/$name.log"
            printf '%s\tfailed\t0\n' "$name" >> "$out/status.tsv"
            return
        fi
        # 最久的一組，用 Iceberg 自己的選項開兩個 JVM 同時跑，不然其他組都跑完了還要等它
        [ "$base" != iceberg-extensions ] || echo systemProp.testParallelism=2 >> "$home/$src/gradle.properties"
        # 路徑跟準備時不一樣，sbt 會把整個 Spark 重新編譯一次，所以讓這一組在原本的路徑看到自己那份
        if [ -n "$private_tmp" ]; then export CLIP_TREE="$temp/$src" CLIP_TREE_AT="$work/base/$src"; home="$work/base"; fi
    fi
    [ $what = own ] || tree="${temp:-$home}/$src"
    marker=$(mktemp)
    mkdir -p "$out/reports/$name"
    # 有些依賴到這裡才下載 (Iceberg 全部都是)。還沒跑到測試就因為下載失敗停掉的話，重來
    for attempt in 1 2 3; do
        result=passed
        if [ $what = own ]; then
            ( run_own_group "$g" "$tree" )
        else
            SKIP_PREPARE=1 COMET_LOCAL_CI_HOME="$home" limited "$g" "${local_ci[@]}" "$what" ${v:+"$v"} "$target"
        fi > "$out/logs/$name.log" 2>&1
        code=$?; [ "$code" -eq 0 ] || result=failed
        [[ "$code" != 124 && "$code" != 137 ]] || echo "::error::$name 跑超過 ${COMET_CI_TIMEOUT:-0} 分鐘或被砍掉" | tee -a "$out/logs/$name.log"
        find "$tree" -newer "$marker" \( -path '*/target/test-reports/TEST-*.xml' -o -path '*/build/test-results/*/TEST-*.xml' -o -path '*/target/surefire-reports/TEST-*.xml' \) \
            -exec cp -t "$out/reports/$name" {} +
        if [ $result = passed ] || [ "$attempt" -eq 3 ] || [ -n "$(ls "$out/reports/$name")" ] \
            || ! grep -qE "$download_failed" "$out/logs/$name.log"; then
            break
        fi
        say "$name 下載依賴失敗，$(( attempt * 30 )) 秒後重來"
        sleep $(( attempt * 30 ))
    done
    # Spark 測試裡的 log4j 輸出很大，失敗才留
    if [ "$what" != iceberg ] && [ "$result" = failed ]; then
        find "$tree" -newer "$marker" -path '*/target/unit-tests.log' -exec gzip -c {} + > "$out/logs/$name.unit-tests.log.gz"
    fi
    rm -f "$marker"
    [ -z "$temp" ] || rm -rf "$temp" "${work:?}/bin/$g"
    rm -rf "${work:?}/tmp/$g"
    printf '%s\t%s\t%s\n' "$name" "$result" $(( SECONDS - start )) >> "$out/status.tsv"
    say "$name $([ $result = passed ] && echo ✅ 通過 || echo ❌ 失敗)，$(( (SECONDS - start + 30) / 60 )) 分鐘"
}

# --- 排程 -------------------------------------------------------------------

# 大機器上每組只看得到 8 核，JVM 才不會每組都照整台的核心數開 GC 執行緒，互相搶 CPU。
# sql_core-2 在 4 核的機器單獨跑 23 分鐘，在 32 核的機器跟其他 11 組一起跑要 78 分鐘
slices=$(( $(nproc) / 8 )); [ "$parallel" -gt 1 ] && [ "$slices" -gt 1 ] || slices=0
declare -A running=() slice_of=() preparing=() ready=() since=()
load=()
for (( i = 0; i < slices; i++ )); do load[i]=0; done

# 現在的狀況，給 progress.py 看
note_progress() {
    local pid
    {
        for pid in "${!preparing[@]}"; do printf 'preparing\t%s\t%s\n' "${preparing[$pid]}" "${since[$pid]}"; done
        for pid in "${!running[@]}"; do printf 'running\t%s\t%s\n' "${running[$pid]}" "${since[$pid]}"; done
        [ "${#pending[@]}" -eq 0 ] || printf 'waiting\t%s\t0\n' "${pending[@]}"
    } > "$out/progress.tsv.new"
    mv "$out/progress.tsv.new" "$out/progress.tsv"
}

# 等到有一組，或一個準備工作做完
wait_one() {
    local done_pid slice name code
    # usage 也是背景工作，不能用不帶參數的 wait -n
    wait -n -p done_pid "${!running[@]}" "${!preparing[@]}"
    code=$?
    name=${preparing[$done_pid]:-}
    if [ -z "$name" ]; then
        unset "running[$done_pid]"
        slice=${slice_of[$done_pid]:-0}
        [ "$slices" -eq 0 ] || load[slice]=$(( load[slice] - 1 ))
        return
    fi
    unset "preparing[$done_pid]"
    if [ "$code" -eq 0 ]; then ready[$name]=1; return; fi
    # 預設版本準備失敗就整個停掉，其他組不用跑完。其他版本的話，只有需要它的組算失敗
    [ "$name" != default ] || exit 1
    skip_needing "$name"
}

# 準備工作 $1 沒做成，需要它的組和準備工作都不跑
skip_needing() {
    local g name=$1 rest=()
    for g in "${pending[@]}"; do
        if [ "${needs[$g]:-}" = "$name" ]; then printf '%s\tfailed\t0\n' "$g" >> "$out/status.tsv"; else rest+=("$g"); fi
    done
    pending=("${rest[@]}"); rest=()
    local dropped=()
    for g in "${to_prepare[@]}"; do
        if [ "${after[$g]:-}" = "$name" ]; then dropped+=("$g"); else rest+=("$g"); fi
    done
    to_prepare=("${rest[@]}")
    for g in "${dropped[@]}"; do skip_needing "$g"; done
}

start_group() {
    local g=$1 i slice=0
    # 放到目前最少組在用的那 8 核
    for (( i = 1; i < slices; i++ )); do [ "${load[i]}" -ge "${load[slice]}" ] || slice=$i; done
    (
        [ "$slices" -eq 0 ] || taskset -cp "$(( slice * 8 ))-$(( slice * 8 + 7 ))" "$BASHPID" > /dev/null
        run_group "$g"
    ) &
    running[$!]=$g since[$!]=$(date +%s)
    [ "$slices" -eq 0 ] || { slice_of[$!]=$slice; load[slice]=$(( load[slice] + 1 )); }
}

# --- 開始 -------------------------------------------------------------------

{ printf 'preparing\tcomet\t%s\n' "$(date +%s)"; printf 'waiting\t%s\t0\n' "${groups[@]}"; } > "$out/progress.tsv"
[ "${#comet_groups[@]}${#iceberg_groups[@]}${#spark_groups[@]}${#versions[@]}" = 0000 ] || prepare comet

# 編譯 Iceberg 這些組要的測試
gradle_tasks() {
    local g m=:iceberg-spark:iceberg-spark
    for g in "$@"; do
        case "$g" in
            iceberg-shard-*) printf ' %s' "$m-@:testClasses" ;;
            iceberg-extensions) printf ' %s' "$m-extensions-@:testClasses" ;;
            iceberg-runtime) printf ' %s' "$m-runtime-@:integrationClasses" "$m-runtime-@:shadowJar" ;;
        esac
    done
}

# Spark 放後面：它會清掉 Maven repo 裡不完整的依賴再編譯，之後不能再有人動 Maven repo
prepare_default() {
    [ ${#iceberg_groups[@]} -eq 0 ] || CLIP_GRADLE=$(gradle_tasks "${iceberg_groups[@]}") prepare iceberg
    [ ${#spark_groups[@]} -eq 0 ] || prepare spark "${spark_groups[@]}"
}

# 要做哪些準備工作，after 是要等哪一個先做完
to_prepare=() pending=("${groups[@]}")
declare -A after=()
[ "${#iceberg_groups[@]}${#spark_groups[@]}" = 00 ] || to_prepare+=(default)
for name in "${versions[@]}"; do
    case "$name" in
        comet-*) key=${name#comet-} ;;
        spark-*) key=$(cd "$comet" && python3 "$here/pr_build.py" key "-Pspark-${name#*-}") || exit 1 ;;
        # Iceberg 一律用這個 Scala 版本
        iceberg-*) key=$(cd "$comet" && python3 "$here/pr_build.py" key "-Pspark-$(jq -r --arg v "${name#*-}" '.iceberg[$v].spark' <<< "$config") -Pscala-$(jq -r .iceberg_scala <<< "$config")") || exit 1 ;;
    esac
    [ -n "${build_opts[$key]:-}" ] || { echo "::error::$name 要的 Comet ($key) 不在官方每天才跑的組合裡，要更新 clip 的 pr_build.py"; exit 1; }
    [[ " ${to_prepare[*]} " == *" comet-$key "* ]] || to_prepare+=("comet-$key")
    [ "$name" = "comet-$key" ] || { to_prepare+=("$name"); after[$name]="comet-$key"; }
done
run_prepare() { if [ "$1" = default ]; then prepare_default; else prepare_version "$1"; fi; }

# 開始可以開始的準備工作。小機器一次做一個
start_prepares() {
    local name rest=()
    for name in "${to_prepare[@]}"; do
        if [ -z "${after[$name]:-}" ] || [ -n "${ready[${after[$name]}]:-}" ]; then
            if [ "$slices" -gt 0 ] || [ "${#preparing[@]}" -eq 0 ]; then
                run_prepare "$name" & preparing[$!]=$name since[$!]=$(date +%s)
                continue
            fi
        fi
        rest+=("$name")
    done
    to_prepare=("${rest[@]}")
}

if [ "${COMET_CI_PREPARE:-0}" = 1 ]; then
    pending=()
    start_prepares
    while [ "${#preparing[@]}" -gt 0 ]; do wait_one; start_prepares; done
    grep -q '	failed	' "$out/status.tsv" && exit 1
    say "準備好了，不跑測試"
    exit 0
fi

echo "共 ${#groups[@]} 組，最多同時跑 $parallel 組: ${groups[*]}"
echo "每組的 log 在輸出目錄的 logs/，跑完會印結果"

# 這一組現在能不能開始。其他版本的組也要等預設版本準備好，因為準備時會動 ~/.m2，Hive 的測試會從那裡找 jar
can_start() {
    local n=${needs[$1]:-}
    [ -n "$n" ] || return 0
    [ -n "${ready[$n]:-}" ] || return 1
    [[ "$n" == comet-* ]] || [ -n "${ready[default]:-}" ]
}

[[ " ${to_prepare[*]} " == *" default "* ]] || ready[default]=1
start_prepares
while :; do
    # 還在編譯時留三分之一的位置給它。小機器等全部準備好才開始
    limit=$parallel
    if [ "${#preparing[@]}" -gt 0 ]; then
        limit=$(( (parallel * 2 + 2) / 3 )); [ "$slices" -gt 0 ] || limit=0
    elif [ "$(cat "$work/phase")" = prepare ]; then
        echo test > "$work/phase"
        say "準備好了，還有 ${#pending[@]} 組要開始"
    fi
    rest=()
    for g in "${pending[@]}"; do
        if [ "${#running[@]}" -lt "$limit" ] && can_start "$g"; then start_group "$g"; else rest+=("$g"); fi
    done
    pending=("${rest[@]}")
    note_progress
    [ "$(( ${#running[@]} + ${#preparing[@]} ))" -gt 0 ] || break
    wait_one
    start_prepares
done
[ "${#pending[@]}" -eq 0 ] || { echo "::error::有組沒有跑到: ${pending[*]}"; exit 1; }
echo collect > "$work/phase"

[ "$(wc -l < "$out/status.tsv")" -eq ${#groups[@]} ] && ! grep -q '	failed	' "$out/status.tsv"
