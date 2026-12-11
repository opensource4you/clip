#!/usr/bin/env bash
# 在 `garm` 這台 VM（Fedora）上安裝 GARM：有 job 時在 OpenStack 開一台 VM 當 runner，跑完刪掉。
# GARM 用 Scale Sets 模式，只往外連 GitHub，不用對外開 port；runner VM 要能連到這台的 9997 port。
# 先把 OpenStack 的 application credential 寫成 /etc/garm/clouds.yaml（權限 600），再跑：
#   sudo ./setup-garm.sh --network-id <runner 用的網路 ID> --url http://<這台的內網 IP>:9997
# 重跑會保留 /etc/garm 裡的資料庫和金鑰，只更新 provider 設定和 GARM 版本。說明見 garm/README.md
set -euo pipefail

network_id="" url="" cloud=openstack secgroup=default version=v0.2.2
usage() {
  cat >&2 <<USAGE
用法: setup-garm.sh --network-id <ID> --url http://<內網 IP>:9997 [--cloud NAME] [--security-group NAME] [--version vX.Y.Z]
  --network-id      runner VM 接的 OpenStack 網路 ID
  --url             runner VM 連回 GARM 用的網址
  --cloud           clouds.yaml 裡的 cloud 名稱（預設 openstack）
  --security-group  runner VM 的 security group（預設 default）
  --version         GARM 的版本（預設 $version）
USAGE
  exit 1
}
while [ $# -gt 0 ]; do
  case "$1" in
    --network-id)     network_id=${2:-}; shift 2 ;;
    --url)            url=${2:-}; shift 2 ;;
    --cloud)          cloud=${2:-}; shift 2 ;;
    --security-group) secgroup=${2:-}; shift 2 ;;
    --version)        version=${2:-}; shift 2 ;;
    *) usage ;;
  esac
done
[[ "$network_id" =~ ^[0-9a-f-]{36}$ ]] || usage
[[ "$url" =~ ^https?://[A-Za-z0-9.-]+(:[0-9]+)?$ ]] || usage
[[ "$cloud" =~ ^[A-Za-z0-9_.-]+$ && "$secgroup" =~ ^[A-Za-z0-9_.-]+$ && "$version" =~ ^v[0-9.]+$ ]] || usage
[ "$(id -u)" -eq 0 ] || { echo "請用 sudo 執行" >&2; exit 1; }
[ -s /etc/garm/clouds.yaml ] || { echo "找不到 /etc/garm/clouds.yaml，先把 application credential 放進去" >&2; exit 1; }
chmod 700 /etc/garm && chmod 600 /etc/garm/clouds.yaml

dnf install -y -q podman </dev/null

# 金鑰只在第一次產生：換掉 passphrase 資料庫裡的憑證就解不開了
if [ ! -s /etc/garm/config.toml ]; then
  rand() { head -c 64 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c "$1"; }
  (umask 077; cat > /etc/garm/config.toml <<CONF
[default]
enable_webhook_management = false

[logging]
log_format = "text"
log_level = "info"

[metrics]
enable = false

[jwt_auth]
secret = "$(rand 64)"
time_to_live = "8760h"

[apiserver]
  bind = "0.0.0.0"
  port = 9997
  use_tls = false

[database]
  backend = "sqlite3"
  passphrase = "$(rand 32)"
  [database.sqlite3]
    db_file = "/etc/garm/garm.db"

[[provider]]
  name = "openstack"
  provider_type = "external"
  description = "OpenStack"
  [provider.external]
    provider_executable = "/opt/garm/providers.d/garm-provider-openstack"
    config_file = "/etc/garm/garm-provider-openstack.toml"
CONF
  )
fi

(umask 077; cat > /etc/garm/garm-provider-openstack.toml <<CONF
cloud = "$cloud"
default_security_groups = ["$secgroup"]
network_id = "$network_id"
boot_from_volume = false
use_config_drive = false
# 映像檔已經裝好需要的套件，開機不更新，省時間
disable_updates_on_boot = true

[credentials]
clouds = "/etc/garm/clouds.yaml"
CONF
)

mkdir -p /etc/containers/systemd
cat > /etc/containers/systemd/garm.container <<UNIT
[Unit]
Description=GARM (GitHub Actions Runner Manager)
Wants=network-online.target
After=network-online.target

[Container]
ContainerName=garm
Image=ghcr.io/cloudbase/garm:$version
PublishPort=9997:9997
Volume=/etc/garm:/etc/garm:Z

[Service]
Restart=always

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl restart garm.service
sleep 5
podman cp garm:/bin/garm-cli /usr/local/bin/garm-cli
chmod +x /usr/local/bin/garm-cli

cat <<NEXT

GARM 已啟動（journalctl -u garm 看 log）。接下來照 garm/README.md 做：
  garm-cli init --name clip --url $url
NEXT
