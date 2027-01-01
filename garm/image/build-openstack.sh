#!/usr/bin/env bash
# 在 OpenStack 的 garm 上用 sudo 跑：開一台暫時的 VM 做好內容，存成 image，再刪掉那台。
#   sudo bash build-openstack.sh [--ref <clip 的分支>] [--base <原本的映像檔名稱>] [--flavor <規格>]
# openstack 指令從 Fedora 官方套件裝在用完就丟的容器裡，garm 上不裝東西。
# 憑證用 GARM 那份，唯讀掛進去。
# 那份不能存 image 時，腳本做到關機為止，最後一步由人在後台按「新增即時存檔」。
# 失敗會把 log 印出來並刪掉 VM。說明見 garm/image/README.md
set -euo pipefail
ref=main base=Ubuntu-26.04 flavor=d1.2xlarge
while [ $# -gt 0 ]; do
  case "$1" in
    --ref) ref=${2:?}; shift 2 ;;
    --base) base=${2:?}; shift 2 ;;
    --flavor) flavor=${2:?}; shift 2 ;;
    *) echo "用法: build-openstack.sh [--ref <分支>] [--base <映像檔>] [--flavor <規格>]" >&2; exit 1 ;;
  esac
done
[ "$(id -u)" -eq 0 ] || { echo "請用 sudo 執行" >&2; exit 1; }
conf=/etc/garm/garm-provider-openstack.toml
toml() { sed -nE "s/^$1 *= *\"(.*)\"\$/\1/p" "$conf"; }
cloud=$(toml cloud) network=$(toml network_id)
[ -n "$cloud" ] && [ -n "$network" ] || { echo "從 $conf 讀不到 cloud 或 network_id" >&2; exit 1; }
dir=$(mktemp -d); box=clip-image-build
# 掛載不能用 :z 或 :Z，那會改掉憑證檔的 SELinux 標籤，GARM 自己就讀不到了，所以改成關掉這個容器的標籤檢查
trap 'podman rm -f "$box" >/dev/null 2>&1 || true; rm -rf "$dir"' EXIT
bash "$(dirname "$0")/user-data.sh" "$ref" > "$dir/user-data"
podman run -d --name "$box" --security-opt label=disable -e OS_CLOUD="$cloud" \
  -v /etc/garm/clouds.yaml:/etc/openstack/clouds.yaml:ro -v "$dir:/data:ro" \
  registry.fedoraproject.org/fedora:latest sleep infinity >/dev/null
podman exec "$box" dnf install -y -q python3-openstackclient </dev/null
os() { podman exec "$box" openstack "$@"; }

vm=clip-kafka-image-build
# 先傳一個 1 KB 的 image，試這組憑證能不能存 image
head -c 1024 /dev/zero > "$dir/probe"
can_save=true
os image create --private --disk-format raw --container-format bare --file /data/probe clip-image-permission-test >/dev/null 2>&1 || can_save=false
os image delete clip-image-permission-test >/dev/null 2>&1 || true
$can_save || echo "== 這組憑證不能存 image，內容做好後要到後台按一下，最後會說怎麼按"

if os server show "$vm" -f value -c id >/dev/null 2>&1; then
  echo "== $vm 已經開著 (上次斷線留下的)，接著等"
else
  echo "== 開 $vm ($flavor，$base)"
  os server create "$vm" --flavor "$flavor" --image "$base" --network "$network" \
    --user-data /data/user-data -f value -c id
fi
echo "== 等它做完，做好會自己關機"
start=$SECONDS
while :; do
  sleep 30
  status=$(os server show "$vm" -f value -c status || echo '?')
  log=''
  [ "$status" = SHUTOFF ] || log=$(os console log show "$vm" 2>/dev/null || true)
  step=$(grep -o 'CLIP-IMAGE-STEP .*' <<< "$log" | tail -n 1 | tr -d '\r' || true)
  printf '%d 分鐘 %s %s\n' $(( (SECONDS - start) / 60 )) "$status" "${step#CLIP-IMAGE-STEP }"
  [ "$status" = SHUTOFF ] && break
  if [ "$status" = ERROR ] || grep -q CLIP-IMAGE-FAILED <<< "$log" || [ $(( SECONDS - start )) -gt 14400 ]; then
    grep -o 'CLIP-LOG .*' <<< "$log" || tail -n 70 <<< "$log"
    echo "沒做成功，原因在上面。刪掉這台" >&2
    os server delete --wait "$vm"
    exit 1
  fi
done

# 每次都用同一個名字。scale set 記的是名字，GARM 會拿同名裡最新的那份，所以重做之後不用再改設定
image=clip-kafka
old=$(os image show "$base" -f value -c id)
if $can_save; then
  echo "== 存成 $image，要等幾分鐘"
  # --wait 會在 ID 前面印進度，只挑 ID 出來
  new=$(os server image create --wait --name "$image" "$vm" -f value -c id | grep -oE '[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}' | tail -n 1)
  [ "$(os image show "$new" -f value -c status)" = active ] || { echo "image 沒存好，$vm 留著沒刪" >&2; exit 1; }
  os server delete --wait "$vm"
  echo "== 完成：$image ($new)。現在同名的有這些，只有最新的會用到，舊的可以刪："
  os image list --name "$image" --private --sort created_at:desc --long -c ID -c Name -c Status -c Size || true
else
  cat <<MANUAL
== 內容做好了。到 OpenStack 後台的「雲實例」，在 $vm 那列按右邊的小箭頭：
   選「新增即時存檔」，名字填 $image，送出。不要按「開始雲實例」。
   「映像檔」那頁的 $image 變成「運行中」之後，再把 $vm 刪掉。
MANUAL
fi
cat <<NEXT
== 第一次要換過去，之後重做就不用了。先換小台的 (5，kafka-e2e-small)，跑過沒問題再把 5 改成 2 (kafka-e2e)：
id=5
garm-cli scaleset update \$id --image $image --extra-specs "\$(garm-cli scaleset show \$id --format json |
  python3 -c 'import json,sys; s=json.load(sys.stdin).get("extra_specs") or {}; s["image_visibility"]="private"; print(json.dumps(s))')"
== 要換回原本的 $base：
garm-cli scaleset update \$id --image $old
NEXT
