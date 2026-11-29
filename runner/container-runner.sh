#!/usr/bin/env bash
# 在 VM 上跑「一個」一次性的 runner 容器：起一個新的容器，裡面的 runner 接一個 job，job 結束 runner 就退出，
# 容器跟著刪掉，job 留下的 process 和檔案都不會留在 VM 上。跑完就結束，由 systemd（clip-runner@.service）再叫起下一個。
# runner 的身分有兩種來源：
#   每次註冊（預設）：用 ~/.config/clip-runner/token 跟 GitHub 要一份只能用一次的設定（just-in-time config），
#                     每個 job 都是一個新名字的 runner。VM 上要放一顆能管理 runner 的 token。
#   固定註冊：~/.config/clip-runner/registration-<slot>.tar 存在時用它（register-container-runner.sh 產生的）。
#             runner 只註冊一次，名字固定，每個 job 還是一個新的容器。VM 上只有這個 runner 自己的身分，
#             沒有能管理其他 runner 的憑證；org 的管理員只願意給一次性的註冊 token 時用這種。
# 設定放在 ~/.config/clip-runner/env（setup-container-runner.sh 寫的）。
# setup-container-runner.sh 會把這支裝成 ~/.local/share/clip-runner/run.sh。用法: run.sh <slot>
set -euo pipefail

slot=${1:?usage: run.sh <slot>}
conf=${CLIP_RUNNER_CONF:-$HOME/.config/clip-runner}

SCOPE=repos/opensource4you/clip
IMAGE=ghcr.io/opensource4you/clip-runner:latest
RUNNER_GROUP_ID=1
LABELS=""
CPUS=""
MEMORY=""
# shellcheck source=/dev/null
. "$conf/env"
[ -n "$LABELS" ] || { echo "LABELS 沒設定（$conf/env）" >&2; exit 1; }
limits=()
[ -z "$CPUS" ] || limits+=(--cpus "$CPUS")
[ -z "$MEMORY" ] || limits+=(--memory "$MEMORY")
# 不掛任何 host 的目錄，也不給 --privileged：容器裡碰不到 VM 上的東西。
# podman 預設每個容器最多 2048 個 process/thread，Gradle 加上多個測試 fork 會超過
# （pthread_create failed (EAGAIN)），所以把上限拿掉。
# --log-driver=none：輸出已經由這支 script 的 stdout 進 journal，不關掉的話 podman 會再記一次
run_container() {
  podman run --rm --replace --name "clip-runner-$slot" --pull=newer --log-driver=none \
    --pids-limit=-1 --ulimit nproc=16384:16384 --ulimit nofile=65536:65536 \
    "${limits[@]}" "$@"
}

registration=$conf/registration-$slot.tar
if [ -s "$registration" ]; then
  echo "runner $(hostname -s)-$slot（固定註冊）, labels: $LABELS"
  # 註冊資料從 stdin 送進容器再解開，不用掛 host 的檔案。
  # --once：這個 runner 不是 ephemeral 的，要靠它才會跑完一個 job 就退出
  run_container -i "$IMAGE" bash -c 'tar xf - && exec ./run.sh --once' < "$registration"
  exit
fi

[ -s "$conf/token" ] || { echo "找不到 token（$conf/token）也沒有固定註冊（$registration）" >&2; exit 1; }

case "$(uname -m)" in
  x86_64)  arch=X64 ;;
  aarch64) arch=ARM64 ;;
  *) echo "不支援的架構：$(uname -m)" >&2; exit 1 ;;
esac

api() {
  curl -fsS --retry 3 -X "$1" \
    -H "Authorization: Bearer $(<"$conf/token")" \
    -H "Accept: application/vnd.github+json" \
    -H "X-GitHub-Api-Version: 2022-11-28" \
    "https://api.github.com/$SCOPE/actions/runners$2" "${@:3}"
}

# 名字不能跟還沒被 GitHub 清掉的 runner 重複，所以帶上時間
name="$(hostname -s)-$slot-$(date +%s)"
body=$(jq -n --arg name "$name" --arg arch "$arch" --arg labels "$LABELS" --argjson group "$RUNNER_GROUP_ID" \
  '{name: $name, runner_group_id: $group, work_folder: "_work",
    labels: (["self-hosted", "linux", $arch] + ($labels | split(",") | map(select(. != ""))))}')
resp=$(api POST /generate-jitconfig -d "$body")
runner_id=$(jq -r .runner.id <<< "$resp")
RUNNER_JITCONFIG=$(jq -r .encoded_jit_config <<< "$resp")
export RUNNER_JITCONFIG

# 接過 job 的 runner GitHub 會自己移除；沒接到 job 就被停掉的（例如 systemctl stop）要自己刪，不然會留一個 offline 的
# 刪不掉也不擋事（GitHub 一天後會自己清掉 offline 的一次性 runner），但把原因印出來才查得到
cleanup() { api DELETE "/$runner_id" >/dev/null || echo "移除 runner $runner_id 失敗（已經被 GitHub 移除時是正常的）" >&2; }
trap cleanup EXIT

echo "runner $name (id $runner_id), labels: $LABELS"
# RUNNER_JITCONFIG 在交給 runner 前先從環境變數拿掉，job 裡印 env 才不會把它印到公開的 log。
run_container -e RUNNER_JITCONFIG "$IMAGE" \
  bash -c 'jit=$RUNNER_JITCONFIG; unset RUNNER_JITCONFIG; exec ./run.sh --jitconfig "$jit"'
