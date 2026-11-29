#!/usr/bin/env bash
# 把這台 VM 的一個 runner 位置改成「固定註冊」：runner 只跟 GitHub 註冊一次，之後每個 job 還是在新的容器裡跑。
# 給「org 的管理員只願意給一次性的註冊 token」的情況用（例如 ASF Infra），VM 上不用放能管理 runner 的長期 token。
# 先跑過 setup-container-runner.sh，再在 VM 上：
#   curl -fsSL https://raw.githubusercontent.com/opensource4you/clip/main/runner/register-container-runner.sh \
#     | bash -s -- --url https://github.com/<org> --group <group 名稱> --token <註冊 token>
# 註冊 token 從 org（或 repo）的 Settings -> Actions -> Runners -> New self-hosted runner 頁面拿，1 小時內有效。
# 註冊資料存在 ~/.config/clip-runner/registration-<slot>.tar：它就是這個 runner 的身分，拿到的人可以冒充這個 runner 接 job，
# 但不能增刪其他 runner。在容器裡跑的 job 讀得到它，所以這種 runner 只給信任的人的 PR 用。
set -euo pipefail

url="" group="" slot=1 token=${RUNNER_TOKEN:-}
conf=${CLIP_RUNNER_CONF:-$HOME/.config/clip-runner}

usage() {
  cat >&2 <<USAGE
用法: register-container-runner.sh --url https://github.com/<org>[/<repo>] --token <註冊 token> [--group <名稱>] [--slot N]
  --url    runner 註冊在哪
  --token  註冊 token，也可以用環境變數 RUNNER_TOKEN 給
  --group  org 的 runner group 名稱（只有註冊在 org 時能用，不給就是 Default）
  --slot   哪一個位置（預設 1）
USAGE
  exit 1
}

while [ $# -gt 0 ]; do
  case "$1" in
    --url)   url=${2:-}; shift 2 ;;
    --token) token=${2:-}; shift 2 ;;
    --group) group=${2:-}; shift 2 ;;
    --slot)  slot=${2:-}; shift 2 ;;
    *) usage ;;
  esac
done
[[ "$url" =~ ^https://github\.com/[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)?$ ]] || usage
[[ -z "$group" || "$group" =~ ^[A-Za-z0-9_.-]+$ ]] || usage
[[ "$slot" =~ ^[1-9][0-9]*$ ]] || usage
[ -n "$token" ] || usage
[ -f "$conf/env" ] || { echo "找不到 $conf/env，先跑 setup-container-runner.sh" >&2; exit 1; }

IMAGE=ghcr.io/opensource4you/clip-runner:latest
LABELS=""
# shellcheck source=/dev/null
. "$conf/env"
[ -n "$LABELS" ] || { echo "LABELS 沒設定（$conf/env）" >&2; exit 1; }

name="$(hostname -s)-$slot"
# 先停掉這個位置，免得同一個身分同時有兩個 runner
systemctl --user stop "clip-runner@$slot" 2>/dev/null || true

# 在一個用完就丟的容器裡註冊，把產生的三個檔案用 tar 從 stdout 帶出來（config.sh 自己的輸出導到 stderr）。
# --disableupdate：runner 自己更新沒有用（容器跑完就丟），版本跟著每週重建的映像檔走
tmp=$(mktemp "$conf/registration.XXXXXX")
trap 'rm -f "$tmp"' EXIT
export RUNNER_TOKEN=$token RUNNER_URL=$url RUNNER_NAME=$name RUNNER_LABELS=$LABELS RUNNER_GROUP=$group
podman run --rm --pull=newer --log-driver=none \
  -e RUNNER_TOKEN -e RUNNER_URL -e RUNNER_NAME -e RUNNER_LABELS -e RUNNER_GROUP \
  "$IMAGE" bash -c '
    set -e
    args=(--unattended --replace --disableupdate --url "$RUNNER_URL" --token "$RUNNER_TOKEN" --name "$RUNNER_NAME" --labels "$RUNNER_LABELS")
    [ -z "$RUNNER_GROUP" ] || args+=(--runnergroup "$RUNNER_GROUP")
    ./config.sh "${args[@]}" >&2
    tar cf - .runner .credentials .credentials_rsaparams
  ' </dev/null > "$tmp"
tar tf "$tmp" | grep -qx .credentials || { echo "註冊失敗，沒有拿到註冊資料" >&2; exit 1; }
chmod 600 "$tmp"
mv "$tmp" "$conf/registration-$slot.tar"
trap - EXIT

systemctl --user restart "clip-runner@$slot"
echo "註冊好了：runner $name，labels=$LABELS${group:+，group=$group}"
echo "之後這個位置用固定註冊跑；要改回每次註冊，刪掉 $conf/registration-$slot.tar 再重啟 clip-runner@$slot"
