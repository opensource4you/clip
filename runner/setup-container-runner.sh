#!/usr/bin/env bash
# 把一台 VM（Fedora，或 Ubuntu 24.04 以上）設成「一次性容器 runner」的機器（kafka-junit 用）：
# 每個 job 在一個新的 runner 容器裡跑，跑完容器就刪掉。手動跑，或貼到開 VM 時的 user data（cloud-init）都可以：
#   curl -fsSL https://raw.githubusercontent.com/opensource4you/clip/main/runner/setup-container-runner.sh \
#     | bash -s -- --labels kafka --slots 4 --cpus 3
# 重跑會用新的參數蓋掉舊設定。token 不在這裡設定（user data 不能放機密），見 .github/self-hosted-runner.md
# 直接裝在 host 上的 runner（kafka-e2e）用 setup-host-runner.sh
set -euo pipefail

labels="" slots=1 cpus="" memory="" scope="repos/opensource4you/clip" group_id=1 user=""
raw=https://raw.githubusercontent.com/opensource4you/clip/${CLIP_REF:-main}/runner

usage() {
  cat >&2 <<USAGE
用法: setup-container-runner.sh --labels <a,b> [--slots N] [--cpus N] [--memory 30g] [--scope repos/<owner>/<repo>|orgs/<org>] [--group-id N] [--user NAME]
  --labels   runner 的 label，逗號分開（self-hosted、linux、架構會自動加）
  --slots    這台同時跑幾個 job（預設 1）
  --cpus     每個 job 最多用幾顆 CPU（不給就不限制）
  --memory   每個 job 最多用多少記憶體（不給就不限制）
  --scope    runner 註冊在哪（預設 repos/opensource4you/clip）
  --group-id runner group 的 id（預設 1，也就是 Default）
  --user     用哪個帳號跑（用 root 執行時才需要，預設 fedora）
USAGE
  exit 1
}

while [ $# -gt 0 ]; do
  case "$1" in
    --labels)   labels=${2:-}; shift 2 ;;
    --slots)    slots=${2:-}; shift 2 ;;
    --cpus)     cpus=${2:-}; shift 2 ;;
    --memory)   memory=${2:-}; shift 2 ;;
    --scope)    scope=${2:-}; shift 2 ;;
    --group-id) group_id=${2:-}; shift 2 ;;
    --user)     user=${2:-}; shift 2 ;;
    *) usage ;;
  esac
done
[[ "$labels" =~ ^[A-Za-z0-9_.-]+(,[A-Za-z0-9_.-]+)*$ ]] || usage
[[ "$slots" =~ ^[1-9][0-9]*$ ]] || usage
[[ "$cpus" =~ ^([0-9]+(\.[0-9]+)?)?$ ]] || usage
[[ "$memory" =~ ^([0-9]+[bkmg]?)?$ ]] || usage
[[ "$scope" =~ ^(repos/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+|orgs/[A-Za-z0-9_.-]+)$ ]] || usage
[[ "$group_id" =~ ^[0-9]+$ ]] || usage

if [ "$(id -u)" -eq 0 ]; then
  user=${user:-fedora}
  as_user() { sudo -u "$user" -H env XDG_RUNTIME_DIR="/run/user/$(id -u "$user")" "$@"; }
  as_root() { "$@"; }
else
  user=$(id -un)
  as_user() { "$@"; }
  as_root() { sudo "$@"; }
fi
home=$(getent passwd "$user" | cut -d: -f6)
[ -n "$home" ] || { echo "找不到使用者 $user" >&2; exit 1; }

# host 上只需要 podman、jq、curl，測試環境全在容器裡，所以 Fedora 和 Ubuntu（24.04 以上）都能用
if command -v dnf >/dev/null; then
  as_root dnf install -y -q podman jq curl </dev/null
elif command -v apt-get >/dev/null; then
  as_root apt-get update -qq </dev/null
  # uidmap、slirp4netns、fuse-overlayfs 是 rootless podman 需要的，Ubuntu 不一定會一起裝
  as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq podman jq curl uidmap slirp4netns fuse-overlayfs </dev/null
else
  echo "不支援的發行版：需要 dnf 或 apt-get" >&2; exit 1
fi
# run.sh 用到 --pull=newer，podman 4 以上才有（Ubuntu 22.04 的 3.4 不行）
pv=$(podman --version | sed -n 's/.* \([0-9]*\)\..*/\1/p')
[ "${pv:-0}" -ge 4 ] || { echo "podman 太舊（$(podman --version)），需要 4 以上" >&2; exit 1; }
# 讓這個帳號的 systemd 在沒人登入時也跑著（rootless podman 和 user unit 都需要）
as_root loginctl enable-linger "$user"
for _ in $(seq 30); do [ -S "/run/user/$(id -u "$user")/bus" ] && break; sleep 1; done

share=$home/.local/share/clip-runner
conf=$home/.config/clip-runner
units=$home/.config/systemd/user
as_user mkdir -p "$share" "$conf" "$units"
as_user chmod 700 "$conf"

# 用 curl | bash 執行時沒有檔名，不能拿目前的目錄來猜
here=""
src=${BASH_SOURCE[0]:-}
if [ -n "$src" ] && [ -f "$src" ]; then here=$(cd "$(dirname "$src")" && pwd); fi
fetch() {  # fetch <檔名> <目的地> <權限>：在 repo 裡執行就用旁邊的檔案，不然從 GitHub 抓
  if [ -n "$here" ] && [ -f "$here/$1" ]; then
    as_user install -m "$3" "$here/$1" "$2"
  else
    tmp=$(mktemp)
    curl -fsSL --retry 3 -o "$tmp" "$raw/$1"
    chmod 644 "$tmp"
    as_user install -m "$3" "$tmp" "$2"
    rm -f "$tmp"
  fi
}
fetch container-runner.sh "$share/run.sh" 755
fetch clip-runner@.service "$units/clip-runner@.service" 644

as_user tee "$conf/env" >/dev/null <<ENV
SCOPE=$scope
RUNNER_GROUP_ID=$group_id
LABELS=$labels
CPUS=$cpus
MEMORY=$memory
ENV

as_user systemctl --user daemon-reload
# 位置變少時，把多出來的停掉
for unit in $(as_user systemctl --user list-units --all --plain --no-legend 'clip-runner@*' | awk '{print $1}'); do
  n=${unit#clip-runner@}; n=${n%.service}
  if [[ "$n" =~ ^[0-9]+$ ]] && [ "$n" -gt "$slots" ]; then as_user systemctl --user disable --now "$unit"; fi
done
for i in $(seq 1 "$slots"); do
  as_user systemctl --user enable "clip-runner@$i"
  as_user systemctl --user restart "clip-runner@$i"
done

echo "裝好了：$slots 個位置，labels=$labels"
if [ ! -s "$conf/token" ] && ! compgen -G "$conf/registration-*.tar" >/dev/null; then
  echo "還沒有憑證，runner 會每 10 秒重試一次。二選一，見 .github/self-hosted-runner.md："
  echo "  每次註冊：把 token 放到 $conf/token（權限 600）"
  echo "  固定註冊：用註冊 token 跑 register-container-runner.sh"
fi
