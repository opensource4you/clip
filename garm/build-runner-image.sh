#!/usr/bin/env bash
# 做 GARM 用的 runner 映像檔。用乾淨的 Fedora cloud image 開一台暫時的 VM，在上面跑：
#   curl -fsSL https://raw.githubusercontent.com/opensource4you/clip/main/garm/build-runner-image.sh | sudo bash
# 跑完關機，在 OpenStack 後台對這台做 snapshot，snapshot 的 ID 就是 scale set 的 --image。
# GARM 看到 /home/runner/actions-runner 已經存在就不會在開機時下載 runner，也不會再裝相依套件。
# runner 太舊 GitHub 不派 job，大約每個月要重做一次。
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "請用 sudo 執行" >&2; exit 1; }

# workflow 需要的工具；JDK 由 actions/setup-java 裝
dnf install -y -q git jq curl tar zip unzip python3 </dev/null

id runner &>/dev/null || useradd -m -s /bin/bash runner
echo 'runner ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/runner
chmod 440 /etc/sudoers.d/runner

case "$(uname -m)" in x86_64) arch=x64 ;; aarch64) arch=arm64 ;; *) echo "不支援的架構" >&2; exit 1 ;; esac
ver=$(curl -fsSL https://api.github.com/repos/actions/runner/releases/latest | jq -r .tag_name)
ver=${ver#v}
[[ "$ver" =~ ^[0-9.]+$ ]] || { echo "查不到 runner 的版本" >&2; exit 1; }

dir=/home/runner/actions-runner
rm -rf "$dir" && mkdir -p "$dir"
curl -fsSL "https://github.com/actions/runner/releases/download/v$ver/actions-runner-linux-$arch-$ver.tar.gz" | tar xz -C "$dir"
"$dir/bin/installdependencies.sh"
# 沒設 locale 的話 JVM 會用 US-ASCII，javac 讀不了原始碼裡的非 ASCII 字元
printf 'LANG=C.UTF-8\nLC_ALL=C.UTF-8\n' > "$dir/.env"
chown -R runner:runner /home/runner

# 讓 snapshot 開出來的 VM 重新跑 cloud-init（拿新的 hostname 和 GARM 的 user data）
cloud-init clean --logs --machine-id
echo "完成：runner $ver。現在關機（sudo poweroff），再對這台做 snapshot。"
