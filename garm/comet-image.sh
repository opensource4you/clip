#!/usr/bin/env bash
# 做 comet-ci 用的 GCP 映像檔：工具、套件，和編譯好的 Comet、Spark、Iceberg (Comet main 的每個版本) 都放好，
# runner 開機後只要編譯那個 PR 有改的部分。沒有這個映像檔 comet-ci 也能跑，只是每次都從頭下載和編譯。
#
# 在 Cloud Shell 跑，兩步：
#   comet-image.sh start   開一台暫時的機器，它自己準備，做好會關機
#   comet-image.sh save    看做到哪。已經關機的話，存成映像檔，再刪掉那台
#
# 映像檔用 family (comet-ci)，GARM 指到 family，所以重做之後不用改 GARM。
# 舊的映像檔不會自動刪，save 會列出來。Spark 或 Iceberg 換版本、或準備時間明顯變長時再重做就好。
#
# 映像檔裡只有公開的原始碼和套件，沒有任何憑證。
set -euo pipefail
project=${PROJECT:-opensourceforyou} zone=${ZONE:-asia-east1-b} vm=comet-image family=comet-ci
g=(gcloud --project "$project" --quiet)
# full 包含其他 Spark 和 Iceberg 版本，all 只有 PR 上跑的那些
suite=${SUITE:-full}
clip=${CLIP_REPO:-https://github.com/opensource4you/clip} ref=${CLIP_REF:-main}

start() {
    # C2D：不佔 comet-ci runner 用的 N2 額度。long-run 也用 C2D，三台 gcp-32c-128g 同時在跑時額度不夠，等一台跑完再做。highmem：好幾個版本同時編譯，64 GB 可能不夠。
    # 準備失敗時機器不會關機，3 小時後自動刪掉，所以看到它關機就是成功
    local boot
    # shellcheck disable=SC2016  # 在那台機器上才展開
    boot='#!/bin/bash
# 放到背景：cloud-init 的最後一步要等開機腳本結束，而準備又要等 cloud-init 做完
systemd-run --unit=comet-image --setenv=HOME=/root --property=StandardOutput=journal+console --property=StandardError=journal+console \
  bash -c "apt-get -o DPkg::Lock::Timeout=300 update -q && apt-get -o DPkg::Lock::Timeout=300 install -y -q git && git clone -q --depth 1 --branch '"$ref $clip"' /opt/clip-image && SUITE='"$suite"' bash /opt/clip-image/garm/comet-image.sh prepare && poweroff"'
    gcloud beta --project "$project" --quiet compute instances create "$vm" --zone "$zone" --machine-type c2d-highmem-16 \
        --create-disk="boot=yes,auto-delete=yes,size=200,type=pd-ssd,image=projects/ubuntu-os-cloud/global/images/family/ubuntu-2604-lts-amd64,labels=team=comet:purpose=comet-ci-image" \
        --labels team=comet,purpose=comet-ci-image \
        --subnet garm-asia-east1 --no-service-account --no-scopes \
        --max-run-duration 3h --instance-termination-action DELETE \
        --metadata "^|^startup-script=$boot"
    echo "開好了，它會自己準備，做好會關機。大約 1 到 1.5 小時後跑 save，最晚 3 小時內。"
}

save() {
    local status image
    status=$("${g[@]}" compute instances describe "$vm" --zone "$zone" --format 'value(status)') ||
        { echo "沒有 $vm 這台機器。3 小時內沒做好會自動刪掉，要重新 start"; exit 1; }
    if [ "$status" != TERMINATED ]; then
        echo "還沒好 ($status)，最後幾行："
        "${g[@]}" compute instances get-serial-port-output "$vm" --zone "$zone" 2> /dev/null | tail -8
        exit 1
    fi
    image="$family-$(date +%Y%m%d-%H%M)"
    "${g[@]}" compute images create "$image" --family "$family" --source-disk "$vm" --source-disk-zone "$zone" \
        --storage-location asia-east1 --labels team=comet,purpose=comet-ci-image
    "${g[@]}" compute instances delete "$vm" --zone "$zone"
    echo "做好了。現在有的 $family 映像檔 (只需要最新的)："
    "${g[@]}" compute images list --no-standard-images --filter "family=$family" \
        --format 'table(name,creationTimestamp.date(),diskSizeGb,archiveSizeBytes.size(),status)'
}

# 在那台暫時的機器上，用 root 跑
prepare() {
    [ "$(id -u)" = 0 ] || { echo "要用 root 跑，在暫時的機器上才需要"; exit 1; }
    local here; here=$(dirname "$(realpath "${BASH_SOURCE[0]}")")
    cloud-init status --wait > /dev/null || true
    # 跟 comet-ci workflow 的 Install tools 一樣
    DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=300 install -y -q git podman python3-yaml
    mkdir -p /opt/comet-ci
    git clone -q --depth 1 https://github.com/apache/datafusion-comet /opt/comet-ci/source
    bash "$here/../comet/test-comet.sh" --prepare -t "$suite" -c "$(nproc)" -m "$(( $(awk '/MemTotal/ {print $2}' /proc/meminfo) / 1024 - 4096 ))m" \
        -l /opt/comet-ci/logs -w /opt/comet-ci/work /opt/comet-ci/source
    # 清掉這台自己的痕跡，從映像檔開的機器才會當成第一次開機
    rm -rf /opt/comet-ci/source /opt/comet-ci/logs /opt/clip-image
    apt-get clean
    [ -n "${COMET_IMAGE_TRIAL:-}" ] || {
        cloud-init clean --logs --machine-id
        rm -f /etc/ssh/ssh_host_*
    }
    du -sh /opt/comet-ci/work
    sync
}

case "${1:-}" in
    start | save | prepare) "$1" ;;
    *) sed -n '2,/^set /p' "$0" | sed '/^set /d; s/^# \{0,1\}//'; exit 2 ;;
esac
