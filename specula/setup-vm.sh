#!/usr/bin/env bash
# 把一台 Fedora VM 設成 Specula 專用機：裝工具、放 systemd unit、準備 target 的工作目錄。
# 之後用 Remote Control 從 claude.ai/code 操作，說明見 .github/self-hosted-runner.md
#   curl -fsSL https://raw.githubusercontent.com/opensource4you/clip/main/specula/setup-vm.sh | bash -s -- kafka-share-groups
# 可以重跑；多個 target 就多給幾個名字。要登入和回答確認問題的步驟不在這裡做，跑完會印出來。
set -euo pipefail

ref=${CLIP_REF:-main}
raw=https://raw.githubusercontent.com/opensource4you/clip/$ref/specula

[ $# -ge 1 ] || { echo "用法: setup-vm.sh <target>...（例如 kafka-share-groups）" >&2; exit 1; }
for t in "$@"; do
  [[ "$t" =~ ^kafka-[a-z-]+$ ]] || { echo "bad target: $t" >&2; exit 1; }
done

# Specula 需要 JDK、Maven、uv、pip；tmux 給 remote-control 一個終端機
sudo dnf install -y -q tmux git curl python3-pip uv maven java-25-openjdk-devel
if ! command -v claude >/dev/null && [ ! -x "$HOME/.local/bin/claude" ]; then
  curl -fsSL https://claude.ai/install.sh | bash
fi
# 沒人登入時也讓這個帳號的 systemd 跑著
sudo loginctl enable-linger "$USER"

mkdir -p ~/.config/systemd/user
# 在 repo 裡執行就用旁邊的檔案，用 curl | bash 執行就從 GitHub 抓
src=${BASH_SOURCE[0]:-}
if [ -n "$src" ] && [ -f "$(dirname "$src")/specula-rc@.service" ]; then
  cp "$(dirname "$src")/specula-rc@.service" ~/.config/systemd/user/
else
  curl -fsSL --retry 3 -o ~/.config/systemd/user/specula-rc@.service "$raw/specula-rc@.service"
fi
systemctl --user daemon-reload

for t in "$@"; do
  work=~/specula-work/$t
  if [ ! -d "$work/.git" ]; then
    git clone -q -b kafka https://github.com/chia7712/Specula "$work"
  fi
  bash "$work/cloud/setup.sh"
done

cat <<NEXT

裝好了。接下來要自己做的（需要互動）：

  export PATH="\$HOME/.local/bin:\$PATH"
  claude auth login        # 用訂閱登入，只要做一次

每個 target 一次：
$(for t in "$@"; do printf '  cd ~/specula-work/%s && claude remote-control --name specula-%s   # 問題回答 y、spawn mode 選 1，看到 Connected 後按 Ctrl-C\n  systemctl --user enable --now specula-rc@%s\n' "$t" "$t" "$t"; done)
NEXT
