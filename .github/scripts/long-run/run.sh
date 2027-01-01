#!/usr/bin/env bash
# long-run workflow 用的：在背景跑 branch 裡的 script，盯著它、回報進度、時間到停掉。
#
# 用法 (都在 workflow 的工作目錄執行，要測的 repo 在 src/，狀態放在 out/state/)：
#   run.sh start <script>   在 src/ 底下開始跑，立刻返回
#   run.sh watch <秒>       盯著看，最多這麼久；script 結束或超過時限就提早返回
#   run.sh stop             還在跑就停掉，印出結尾
#   run.sh pack             把 RESULTS_DIR 打包成 out/results.tgz
#
# 機器是乾淨的 Ubuntu，只多裝了 git、jq、zip、unzip。JDK 或其他工具由 script 自己裝，有 sudo，
# 例如 sudo apt-get install -y -q openjdk-17-jdk-headless
#
# script 拿到的環境變數：
#   RESULTS_DIR  結果放這裡，會上傳。資料目錄、編譯的東西不要放進來
#   DEADLINE     要停下來的時間 (epoch 秒)。過了 10 分鐘還沒停就送 TERM，再 10 分鐘就 KILL
# script 可以寫的檔案：
#   $RESULTS_DIR/progress.md  目前進度，每 5 分鐘回報一次
#   $RESULTS_DIR/summary.md   最後的結果，印在 log 和結果頁
#
# 中途查東西：在同一個 repo 推一個 clip-ask branch，根目錄放 <run id>.sh，一兩分鐘內會在 RESULTS_DIR 底下執行
# (最多 2 分鐘)，輸出寫回 check run。內容有變才會再跑。能推那個 repo 的人本來就能改 script，所以沒有多開權限。
#
# 回報寫在 check run (名字是 long-run #<run number>)：job 還在跑時 API 讀不到它的 log。
set -uo pipefail
here=$(dirname "$(realpath "$0")")
state=$PWD/out/state results=$PWD/out/results
mkdir -p "$state" "$results"
# script 和查詢用的指令都不該拿到 token
unset_token=(env -u GH_TOKEN -u GITHUB_TOKEN)

alive() { [ -f "$state/pid" ] && [ ! -f "$state/exit" ] && kill -0 "$(<"$state/pid")" 2>/dev/null; }
report() { python3 -I "$here/report.py" "$state" "$results" "$@" || echo "::warning::進度回報失敗，測試不受影響"; }

ask() {
  # 一個 branch 給所有 run 共用，檔名是 run id。內容有變才跑
  local ref=refs/heads/clip-ask sha
  sha=$(git -C src ls-remote "https://github.com/${REPO}" "$ref" 2>/dev/null | cut -f1)
  [ -n "$sha" ] && [ "$sha" != "$(cat "$state/ask.commit" 2>/dev/null)" ] || return 1
  git -C src fetch -q --no-tags --depth=1 "https://github.com/${REPO}" "+$ref:refs/clip/ask" || return 1
  echo "$sha" > "$state/ask.commit"
  git -C src show "refs/clip/ask:${GITHUB_RUN_ID}.sh" > "$state/ask.new" 2>/dev/null || return 1
  cmp -s "$state/ask.new" "$state/ask.sh" && return 1
  mv "$state/ask.new" "$state/ask.sh"
  echo "[$(date +%T)] 執行 clip-ask 的指令 (${sha:0:12})"
  (cd "$results" && "${unset_token[@]}" RESULTS_DIR="$results" timeout -k 10 120 bash "$state/ask.sh") > "$state/ask.out" 2>&1 < /dev/null
  echo "$? ${sha:0:12} $(date -Is)" > "$state/ask.meta"
}

pack() {
  # script 還在寫，檔案變動不算錯
  tar --warning=no-file-changed --warning=no-file-removed -czf out/results.tgz -C out results || [ $? -eq 1 ]
  ls -lh out/results.tgz
}

case "${1:-}" in
start)
  script=$2
  { date -Is; echo "nproc $(nproc)"; uname -r; lscpu; free -g; lsblk; df -h .; } > "$results/env.txt" 2>&1
  deadline=$(( $(date +%s) + MINUTES * 60 )); echo "$deadline" > "$state/deadline"
  # 開了檔案很多的測試要用，預設只有 1024
  sudo prlimit --pid $$ --nofile=1048576:1048576 || true
  # setsid：自己一個 process group，停的時候連它開的 broker 一起停
  RESULTS_DIR=$results DEADLINE=$deadline "${unset_token[@]}" setsid bash -c '
    cd src; bash "$1"; echo $? > "$0/exit"' "$state" "$script" > "$results/run.log" 2>&1 < /dev/null &
  echo $! > "$state/pid"
  echo "開始：$script，$(date -d "@$deadline" '+%F %T %Z') 前要停"
  report create
  echo "running=true" >> "$GITHUB_OUTPUT" ;;
watch)
  end=$(( $(date +%s) + $2 )) next=0
  hard=$(( $(<"$state/deadline") + 600 ))
  while alive && (( $(date +%s) < end && $(date +%s) < hard )); do
    if ask || (( $(date +%s) >= next )); then
      report update
      next=$(( $(date +%s) + 300 ))
      echo "[$(date +%T)] $(df -h --output=avail . | tail -1 | tr -d ' ') 可用，$(tail -n 1 "$results/run.log" | cut -c1-200)"
    fi
    sleep "${POLL:-60}" &
    wait $!
  done
  # 還在跑就先打包，讓 workflow 上傳中間結果
  if alive && (( $(date +%s) < hard )); then
    pack
    echo "running=true" >> "$GITHUB_OUTPUT"
  fi ;;
stop)
  if alive; then
    echo "::warning::超過時限，停掉 script"; echo cut > "$state/cut"
    pid=$(<"$state/pid")
    kill -TERM -- "-$pid"
    # 看整個 group，外層的 bash 一收到 TERM 就會結束，script 可能還在收尾
    for _ in $(seq 120); do kill -0 -- "-$pid" 2>/dev/null || break; sleep 5; done
    kill -KILL -- "-$pid" 2>/dev/null
  fi
  report finish
  echo "::group::run.log 最後 200 行"; tail -n 200 "$results/run.log"; echo "::endgroup::"
  echo "結束碼：$(cat "$state/exit" 2>/dev/null || echo 沒有，被停掉)" ;;
pack) pack ;;
*) sed -n '2,8s/^# \{0,1\}//p' "$0" >&2; exit 2 ;;
esac
