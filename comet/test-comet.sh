#!/bin/bash

# 在 Podman 容器裡跑 Apache DataFusion Comet 在 PR 上的測試，不動本機的專案目錄。四種用法：
#   1. 完整測試：./test-comet.sh
#      Rust、Comet 自己的測試、Spark SQL、Iceberg、PyArrow UDF、TPC 和各種檢查，照機器的核心和記憶體自動決定同時跑幾組
#   2. 指定組：./test-comet.sh -t sql_core-1
#   3. 自己決定同時跑幾組：./test-comet.sh -p 6
#   4. 互動模式：./test-comet.sh -s
# log 和測試報告存在 ~/test-comet/<時間>/
#
# 跟 comet-ci workflow 用同一支 .github/scripts/comet/run_tests.sh，
# workflow 也是呼叫這支，所以兩邊的環境一樣。要 clone 整個 clip 來用，不能只下載這個檔案。放進 PATH 用 symlink 就好。

set -uo pipefail

SCRIPTS="$(dirname "$(realpath "${BASH_SOURCE[0]}")")/../.github/scripts/comet"
DEFAULT_DIR="$HOME/project/datafusion-comet"
LOG_ROOT="$HOME/test-comet"
WORK_DIR="$HOME/.cache/test-comet"
IMAGE="clip-test-comet:2"
# 每組抓多少。官方 CI 每組一台 4 核的機器
GROUP_CPU=4
GROUP_MEM_MB=8192

TARGET_CPU=""
TARGET_MEM=""
PARALLEL=""
SHELL_MODE=false
LIST=false
PREPARE=0
PROJECT_DIR_ARG=""
TESTS=()

usage() {
    local me
    me=$(basename "$0")
    cat <<USAGE
用法: $me [選項] [本機的 Comet 目錄]

什麼都不帶時全部都跑：Rust、Comet 自己的測試、Spark SQL、Iceberg、PyArrow UDF、TPC-H、TPC-DS 和格式檢查。
第一次要下載依賴、從頭編譯，會等比較久；之後只編譯有改的部分。

選項:
  -t, --test <組>        要跑的組，可重複指定，也可以用逗號或空白分開多個。
                         可以填一種 (rust、comet、spark、iceberg、pyarrow、tpc、checks)，或其中一組 (comet-exec、sql_core-1)。
                         nightly 是官方每天才跑的其他 Spark、Iceberg 版本、Delta 和 Miri，full 是連這些全部都跑
  -p, --parallel <數量>  同時跑幾組 (預設: 照容器的資源算，每組 $GROUP_CPU 核、$(( GROUP_MEM_MB / 1024 )) GB)
  -c, --cpus <數量>      容器的 CPU 核心數 (預設: 系統一半；有指定 -p 時用全部)
  -m, --memory <大小>    容器的記憶體，支援單位 m, g (預設: 系統一半；有指定 -p 時用 3/4)
      --list             列出有哪些組
      --prepare          只下載和編譯，不跑測試。之後跑同一種的組就不用再等
  -s, --shell            進入容器的互動 shell，要單獨跑一個測試時用
  -l, --log-dir <路徑>   log 的根目錄 (預設: $LOG_ROOT)
  -w, --work-dir <路徑>  放編譯結果和依賴的地方 (預設: $WORK_DIR)，刪掉就會從頭來
  -h, --help             顯示此幫助訊息

範例:
  $me
  $me -t rust
  $me -t comet-exec,sql_core-1 ~/project/my-comet
  $me -p 6 -t spark

若未提供路徑，預設使用: $DEFAULT_DIR
USAGE
}

die() { echo "錯誤: $*" >&2; exit 1; }

while [ "$#" -gt 0 ]; do
    case $1 in
        -t|--test|-p|--parallel|-c|--cpus|-m|--memory|-l|--log-dir|-w|--work-dir)
            [ "$#" -ge 2 ] || die "$1 後面要接值" ;;
    esac
    case $1 in
        -t|--test) read -ra _tests <<< "${2//,/ }"; TESTS+=("${_tests[@]}"); shift ;;
        -p|--parallel) PARALLEL="$2"; shift ;;
        -c|--cpus) TARGET_CPU="$2"; shift ;;
        -m|--memory) TARGET_MEM="$2"; shift ;;
        -l|--log-dir) LOG_ROOT="$2"; shift ;;
        -w|--work-dir) WORK_DIR="$2"; shift ;;
        -s|--shell) SHELL_MODE=true ;;
        --list) LIST=true ;;
        --prepare) PREPARE=1 ;;
        -h|--help) usage; exit 0 ;;
        -*) die "不認得的選項 '$1'，用 -h 看說明" ;;
        *) PROJECT_DIR_ARG="$1" ;;
    esac
    shift
done

[[ "$PARALLEL" =~ ^([1-9][0-9]*)?$ ]] || die "-p 必須是正整數，收到 '$PARALLEL'"
[[ "$TARGET_CPU" =~ ^([1-9][0-9]*)?$ ]] || die "-c 必須是正整數，收到 '$TARGET_CPU'"
[[ "$TARGET_MEM" =~ ^([1-9][0-9]*[mMgG])?$ ]] || die "-m 要寫成 16g 或 16384m，收到 '$TARGET_MEM'"
if [ "$SHELL_MODE" = true ]; then
    [ "${#TESTS[@]}${PARALLEL}" = 0 ] || die "-s 是互動模式，不能和 -t、-p 一起用"
    { [ -t 0 ] && [ -t 1 ]; } || die "-s 需要終端機"
fi
[ -f "$SCRIPTS/run_tests.sh" ] || die "找不到 $SCRIPTS/run_tests.sh，要 clone 整個 clip 來用"
SCRIPTS=$(realpath "$SCRIPTS")
command -v podman > /dev/null || die "要先裝 podman"
PROJECT_DIR=$(realpath "${PROJECT_DIR_ARG:-$DEFAULT_DIR}" 2> /dev/null)
[ -d "$PROJECT_DIR" ] || die "找不到 Comet 目錄 '${PROJECT_DIR_ARG:-$DEFAULT_DIR}'，要先 git clone https://github.com/apache/datafusion-comet.git"
[ -f "$PROJECT_DIR/dev/local-ci.sh" ] || die "$PROJECT_DIR 沒有 dev/local-ci.sh：不是 Comet，或分支太舊要先跟 main 同步"
[ "${#TESTS[@]}" -gt 0 ] || TESTS=(all)

TOTAL_CPU=$(nproc)
TOTAL_MEM_MB=$(( $(awk '/MemTotal/ {print $2}' /proc/meminfo) / 1024 ))
if [ -n "$PARALLEL" ]; then
    : "${TARGET_CPU:=$TOTAL_CPU}" "${TARGET_MEM:=$(( TOTAL_MEM_MB * 3 / 4 ))m}"
else
    : "${TARGET_CPU:=$(( TOTAL_CPU > 1 ? TOTAL_CPU / 2 : 1 ))}" "${TARGET_MEM:=$(( TOTAL_MEM_MB / 2 ))m}"
fi
mem_mb=${TARGET_MEM%[mMgG]}
[[ "$TARGET_MEM" == *[gG] ]] && mem_mb=$(( mem_mb * 1024 ))
if [ -z "$PARALLEL" ]; then
    PARALLEL=$(( TARGET_CPU / GROUP_CPU < mem_mb / GROUP_MEM_MB ? TARGET_CPU / GROUP_CPU : mem_mb / GROUP_MEM_MB ))
    [ "$PARALLEL" -ge 1 ] || PARALLEL=1
fi

# 工具跟官方 CI 的 .github/actions/setup-builder 一樣，加上檢查用的 JDK 21、Node.js 和 coursier。Rust 本體不放進映像檔，放在工作目錄才能跟著 stable 更新
if ! podman image exists "$IMAGE"; then
    echo "📦 第一次執行，建立映像檔..."
    podman build -t "$IMAGE" - <<'DOCKERFILE' || die "映像檔建立失敗"
FROM docker.io/library/ubuntu:24.04
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y \
      ca-certificates curl git jq rsync unzip procps python3 python3-yaml python3-dev python3-venv \
      build-essential cmake pkg-config libssl-dev clang protobuf-compiler rustup xz-utils \
      openjdk-17-jdk-headless openjdk-21-jdk-headless \
    && rm -rf /var/lib/apt/lists/* \
    && for v in 17 21; do ln -s /usr/lib/jvm/java-$v-openjdk-* /opt/jdk$v; done
RUN cd /tmp && curl -fsSLO --retry 5 https://nodejs.org/dist/latest-v24.x/SHASUMS256.txt \
    && node="$(grep -o 'node-v.*-linux-x64.tar.xz' SHASUMS256.txt)" \
    && curl -fsSLO --retry 5 "https://nodejs.org/dist/latest-v24.x/$node" \
    && grep " $node\$" SHASUMS256.txt | sha256sum -c \
    && tar -xJf "$node" -C /usr/local --strip-components=1 && rm "$node" SHASUMS256.txt \
    && curl -fsSL --retry 5 https://github.com/coursier/coursier/releases/latest/download/cs-x86_64-pc-linux.gz | gunzip > /usr/local/bin/cs \
    && chmod +x /usr/local/bin/cs
ENV JAVA_HOME=/opt/jdk17 PATH=/opt/jdk17/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
DOCKERFILE
fi

mkdir -p "$WORK_DIR/home" "$LOG_ROOT"
WORK_DIR=$(realpath "$WORK_DIR")

# 容器裡的時鐘維持 UTC，跟官方 CI 一樣，有些測試會看時區。進度的時間另外換成本機的
tz=$(date +%z)
[[ "$tz" == -* ]] && tz="LOCAL+${tz:1:2}:${tz:3:2}" || tz="LOCAL-${tz:1:2}:${tz:3:2}"

NOFILE=$(ulimit -Hn)
[[ "$NOFILE" == unlimited || "$NOFILE" -gt 65536 ]] && NOFILE=65536

# 在容器裡是 root，跟官方 CI 一樣。用 rootless podman 時對應到本機的自己，檔案不會變成別人的
flags=(--rm --init --stop-timeout=0 --cpus="$TARGET_CPU" --memory="$TARGET_MEM" --pids-limit="$(( PARALLEL > 14 ? PARALLEL * 2340 : 32768 ))"
    --ulimit nofile="$NOFILE:$NOFILE"
    -v "$PROJECT_DIR:/source_ro:ro,z" -v "$SCRIPTS:/clip:ro,z" -v "$WORK_DIR:/work:z" -v "$WORK_DIR/home:/root:z"
    -e CI=true -e GITHUB_ACTIONS=true  # 有些測試會看，缺東西時要失敗而不是跳過，跟官方 CI 一樣
    -e COMET_CI_WORK=/work/ci -e COMET_CI_PARALLEL="$PARALLEL" -e COMET_CI_USAGE="${COMET_CI_USAGE:-0}" -e COMET_CI_TZ="$tz"
    -e COMET_CI_TIMEOUT="${COMET_CI_TIMEOUT:-0}"
    -e COMET_CI_PREPARE="$PREPARE")

# 讓每組有自己的 /tmp，見 run_tests.sh。rootless 時這個權限只在自己的 user namespace 裡有用；用 root 跑時只在 CI 用完就刪的機器上給
if [ "$(id -u)" -ne 0 ] || [ "${COMET_CI_PRIVATE_TMP:-0}" = 1 ]; then flags+=(--cap-add SYS_ADMIN); fi
[ "${COMET_CI_PRIVATE_TMP:-0}" = 0 ] || flags+=(--security-opt apparmor=unconfined)
# sbt 每個都要用好幾個，同時跑很多組時預設的 128 個不夠
if [ "$PARALLEL" -gt 14 ] && [ "$(cat /proc/sys/fs/inotify/max_user_instances)" -lt 1024 ]; then
    echo "⚠️  同時跑這麼多組要先調高上限: sudo sysctl -w fs.inotify.max_user_instances=8192"
fi

if [ "$LIST" = true ]; then
    podman run "${flags[@]}" "$IMAGE" bash /clip/run_tests.sh /source_ro /tmp/out list
    exit
fi

# 複製時比對內容，不看時間：有改的檔案時間會變成現在，cargo 才知道要重新編譯。
# 換分支或換另一個 Comet 目錄時，檔案的時間可能比上次編譯還舊。
# .gitignore 裡的檔案不複製也不刪：編譯時產生的程式碼 (native/proto/src/generated) 刪掉後 cargo 不會再產生
# shellcheck disable=SC2016  # 這段在容器裡才展開
SETUP='
set -e
exec 9> /work/.lock
flock -n 9 || { echo "錯誤: 另一個 test-comet 正在用同一個工作目錄，等它跑完，或用 -w 換一個"; exit 1; }
git config --global --replace-all safe.directory "*"
mkdir -p /work/comet
echo "複製 Comet 的原始碼"
rsync -rlpD --checksum --delete --filter=":- .gitignore" --exclude=/dev/.clip-local-ci-prepare.sh /source_ro/ /work/comet/
echo "安裝或更新 Rust (第一次要下載，會等幾分鐘)"
rustup toolchain install stable --profile minimal --component rustfmt,clippy --no-self-update > /tmp/rustup.log 2>&1 || cat /tmp/rustup.log
rustup default stable > /dev/null 2>&1
cd /work
'

if [ "$SHELL_MODE" = true ]; then
    podman run -it "${flags[@]}" -e COMET_LOCAL_CI_HOME=/work/ci/base \
        -e RUSTFLAGS="-Ctarget-cpu=x86-64-v3 -Clink-arg=-fuse-ld=bfd" "$IMAGE" bash -c "$SETUP"'
cat <<HINT
Comet 在 /work/comet (複製品，改了不會寫回本機)，準備好的 Spark 和 Iceberg 在 /work/ci/base。

單獨跑一個 Spark 測試 (要先用 -t sql_core-1 跑過一次，才有編譯好的 Spark):
  cd /work/ci/base/apache-spark-*
  ENABLE_COMET=true ENABLE_COMET_ONHEAP=true build/sbt "sql/testOnly *DataFrameSuite"

單獨跑一個 Comet 測試 (要先跑過任何一組，才有編譯好的 native library):
  cd /work/comet
  ./mvnw -Prelease test -Dtest=none -Dsuites="org.apache.comet.CometCastSuite"
HINT
exec bash'
    exit
fi

RUN_ID=$(date +%Y%m%d-%H%M%S)
LOG_DIR="$(realpath "$LOG_ROOT")/$RUN_ID"
NAME="test-comet-$RUN_ID"
mkdir -p "$LOG_DIR"
trap 'trap "" INT TERM; podman stop -t 0 "$NAME" &> /dev/null; echo; echo "🛑 已中斷，log 保留在 $LOG_DIR"; exit 130' INT TERM

echo "📂 專案目錄: $PROJECT_DIR ($(git -C "$PROJECT_DIR" log -1 --format='%h %s' 2> /dev/null))"
echo "🧪 要跑: ${TESTS[*]}，最多同時 $PARALLEL 組"
echo "⚙️  資源限制: CPU: $TARGET_CPU 核心, 記憶體: $TARGET_MEM"
echo "📝 log: $LOG_DIR"
echo "📦 編譯結果和依賴: $WORK_DIR"
echo "---------------------------------------------------"

# 放背景再 wait，Ctrl+C 才能立刻觸發 trap
podman run --name "$NAME" "${flags[@]}" -v "$LOG_DIR:/out:z" "$IMAGE" \
    bash -c "$SETUP"'exec bash /clip/run_tests.sh /work/comet /out "$@"' test-comet "${TESTS[@]}" \
    < /dev/null > >(tee "$LOG_DIR/console.log") 2>&1 &
wait $!
code=$?

echo "---------------------------------------------------"
[ -s "$LOG_DIR/status.tsv" ] && python3 -B "$SCRIPTS/summary.py" --text "$LOG_DIR"
if [ "$code" = 0 ]; then echo "🎉 通過"; else echo "💥 失敗 (結束碼 $code)"; fi
echo "📝 log: $LOG_DIR"
exit "$code"
