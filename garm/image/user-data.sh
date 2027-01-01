#!/usr/bin/env bash
# 印出做 image 那台 VM 的 cloud-init user data：建立跟 GARM 一樣的使用者 (runner，uid 1000)，開機後跑 kafka-prep.sh。
# 做成功才關機，所以外面看到 VM 自己關了就是成功；失敗會留著，原因在主控台的 log。
#   user-data.sh <clip 的分支>
set -euo pipefail
ref=${1:?用法: user-data.sh <clip 的分支>}
[[ "$ref" =~ ^[A-Za-z0-9._/-]+$ ]] || { echo "分支名稱不對" >&2; exit 1; }
cat <<YAML
#cloud-config
system_info:
  default_user:
    name: runner
    home: /home/runner
    shell: /bin/bash
    groups: [sudo, adm, cdrom, dialout, dip, video, plugdev, netdev]
    sudo: ["ALL=(ALL) NOPASSWD:ALL"]
write_files:
  - path: /root/kafka-prep.sh
    permissions: "0755"
    encoding: b64
    content: $(base64 -w0 < "$(dirname "${BASH_SOURCE[0]}")/kafka-prep.sh")
runcmd:
  - |
    if /root/kafka-prep.sh '$ref' >/var/log/kafka-prep.log 2>&1; then
      rm -f /root/kafka-prep.sh; sync; poweroff
    else
      # 每行加記號，build-*.sh 才能從一堆開機訊息裡挑出來
      tail -n 80 /var/log/kafka-prep.log | sed 's/^/CLIP-LOG /' > /dev/console; echo CLIP-IMAGE-FAILED > /dev/console
    fi
YAML
