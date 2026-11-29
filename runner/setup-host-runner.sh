#!/usr/bin/env bash
# 在一台 Fedora VM 上裝「直接跑在 host 上」的 GitHub Actions runner，目前給 kafka-e2e 用
# （e2e 要用 host 上的 podman 起一堆容器、在 host 上 build，所以不能放進容器）。
# 先在自己電腦上拿註冊 token（1 小時內有效，可以重複用在好幾台）：
#   gh api -X POST repos/opensource4you/clip/actions/runners/registration-token -q .token
# 註冊在 org 的 runner group 時，token 從 org 的 Settings → Actions → Runners → New self-hosted runner 頁面拿，
# 並加上 --url https://github.com/opensource4you --group <group 名稱>
# 然後在 VM 上：
#   curl -fsSL https://raw.githubusercontent.com/opensource4you/clip/main/runner/setup-host-runner.sh \
#     | bash -s -- --labels kafka-e2e --token <token>
# 一台只裝一個 runner（e2e 吃滿整台機器，同時只能跑一個）。已經裝過的話只會確認 service 有在跑。
set -euo pipefail

labels="" token=${RUNNER_TOKEN:-} url=https://github.com/opensource4you/clip group=""

usage() {
  cat >&2 <<USAGE
用法: setup-host-runner.sh --labels <a,b> --token <註冊 token> [--url https://github.com/<owner>[/<repo>]] [--group <名稱>]
  --labels  runner 的 label，逗號分開（例如 kafka-e2e）
  --token   註冊 token，也可以用環境變數 RUNNER_TOKEN 給
  --url     runner 註冊在哪（預設 https://github.com/opensource4you/clip；給 org 的網址就是註冊在 org）
  --group   org 的 runner group 名稱（只有註冊在 org 時能用，不給就是 Default）
USAGE
  exit 1
}

while [ $# -gt 0 ]; do
  case "$1" in
    --labels) labels=${2:-}; shift 2 ;;
    --token)  token=${2:-}; shift 2 ;;
    --url)    url=${2:-}; shift 2 ;;
    --group)  group=${2:-}; shift 2 ;;
    *) usage ;;
  esac
done
[[ "$labels" =~ ^[A-Za-z0-9_.-]+(,[A-Za-z0-9_.-]+)*$ ]] || usage
[[ "$url" =~ ^https://github\.com/[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)?$ ]] || usage
[[ -z "$group" || "$group" =~ ^[A-Za-z0-9_.-]+$ ]] || usage
[ "$(id -u)" -ne 0 ] || { echo "請用一般使用者執行（例如 fedora），不要用 root" >&2; exit 1; }

case "$(uname -m)" in
  x86_64)  arch=x64 ;;
  aarch64) arch=arm64 ;;
  *) echo "不支援的架構：$(uname -m)" >&2; exit 1 ;;
esac

# e2e 的 build 在 host 上跑 ./gradlew，所以要 JDK（含 javac）；JDK 版本決定能 build 哪些分支，25 可以 build trunk
sudo dnf install -y -q </dev/null git curl tar zip python3 podman java-25-openjdk-devel policycoreutils-python-utils
# rootless podman 在 systemd service 底下需要
sudo loginctl enable-linger "$USER"

dir=$HOME/actions-runner-${labels%%,*}
name=$(hostname -s)
if [ -f "$dir/.runner" ]; then
  echo "$dir 已經註冊過，跳過註冊（要重裝先在這個目錄跑 sudo ./svc.sh uninstall 和 ./config.sh remove）"
else
  [ -n "$token" ] || { echo "要給 --token（註冊 token）" >&2; usage; }
  ver=$(curl -fsSL --retry 3 https://api.github.com/repos/actions/runner/releases/latest | sed -n 's/.*"tag_name": "v\([^"]*\)".*/\1/p')
  [ -n "$ver" ] || { echo "查不到 runner 的最新版本" >&2; exit 1; }
  mkdir -p "$dir" && cd "$dir"
  curl -fsSL --retry 3 "https://github.com/actions/runner/releases/download/v$ver/actions-runner-linux-$arch-$ver.tar.gz" | tar xz
  # 用 curl | bash 執行時 stdin 是這支 script 本身，不能讓子程序讀走
  group_args=()
  [ -n "$group" ] && group_args=(--runnergroup "$group")
  ./config.sh --unattended --replace --url "$url" --token "$token" --name "$name" --labels "$labels" "${group_args[@]}" </dev/null
  sudo ./svc.sh install "$USER" </dev/null
  # SELinux 預設不讓 systemd 執行家目錄裡的檔案，要改標籤，不然 service 會 203/EXEC
  sudo semanage fcontext -a -t bin_t "$dir/runsvc\.sh" 2>/dev/null || sudo semanage fcontext -m -t bin_t "$dir/runsvc\.sh"
  sudo restorecon -v "$dir/runsvc.sh"
fi
cd "$dir"
sudo ./svc.sh start </dev/null
sudo ./svc.sh status | head -5 || true

echo
echo "裝好了：runner $name，labels=$labels"
echo "java: $(java -version 2>&1 | head -1)；podman: $(podman --version)"
