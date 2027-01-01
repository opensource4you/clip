#!/usr/bin/env bash
# 在 Cloud Shell 跑 (用你自己的帳號)：開一台暫時的 VM 做好內容，存成 image，再刪掉那台。約 30 到 60 分鐘。
#   bash build-gcp.sh [--ref <clip 的分支>] [--dry-run]
# image 的 family 是 clip-kafka，scale set 指到 family，所以重做之後下一台 runner 就會用新的。
# 失敗會把 log 印出來並刪掉 VM；Cloud Shell 斷線時 VM 最多 3 小時後自動刪掉。說明見 garm/image/README.md
set -euo pipefail
project=opensourceforyou zone=asia-east1-b subnet=clip-ci-asia-east1 vm=clip-kafka-image-build
family=clip-kafka ref=main dry_run=false
while [ $# -gt 0 ]; do
  case "$1" in
    --ref) ref=${2:?}; shift 2 ;;
    --dry-run) dry_run=true; shift ;;
    *) echo "用法: build-gcp.sh [--ref <分支>] [--dry-run]" >&2; exit 1 ;;
  esac
done
g=(gcloud --project "$project" --quiet)
run() { printf '+'; printf ' %q' "$@"; echo; $dry_run || "$@"; }
data=$(mktemp); trap 'rm -f "$data"' EXIT
bash "$(dirname "$0")/user-data.sh" "$ref" > "$data"

if ! $dry_run && "${g[@]}" compute instances describe "$vm" --zone "$zone" >/dev/null 2>&1; then
  echo "== $vm 已經開著 (上次斷線留下的)，接著等"
else
  # 磁碟的 label 只有 beta 版能在開機時一起給
  run "${g[@]}" beta compute instances create "$vm" --zone "$zone" --machine-type n2-standard-16 \
    --subnet "$subnet" --no-address --no-service-account --no-scopes \
    --labels team=kafka,purpose=kafka-e2e-image \
    --create-disk "boot=yes,auto-delete=yes,size=50,type=pd-ssd,image-project=ubuntu-os-cloud,image-family=ubuntu-2604-lts-amd64,labels=team=kafka:purpose=kafka-e2e-image" \
    --max-run-duration 3h --instance-termination-action DELETE \
    --metadata-from-file "user-data=$data"
fi
$dry_run && exit 0

echo "== 等它做完，做好會自己關機"
start=$SECONDS
while :; do
  sleep 30
  status=$("${g[@]}" compute instances describe "$vm" --zone "$zone" --format 'value(status)') || { echo "VM 不見了，可能超過 3 小時" >&2; exit 1; }
  log=''
  [ "$status" != RUNNING ] || log=$("${g[@]}" compute instances get-serial-port-output "$vm" --zone "$zone" 2>/dev/null || true)
  step=$(grep -o 'CLIP-IMAGE-STEP .*' <<< "$log" | tail -n 1 | tr -d '\r' || true)
  printf '%d 分鐘 %s %s\n' $(( (SECONDS - start) / 60 )) "$status" "${step#CLIP-IMAGE-STEP }"
  [ "$status" = TERMINATED ] && break
  if grep -q CLIP-IMAGE-FAILED <<< "$log"; then
    grep -o 'CLIP-LOG .*' <<< "$log" || tail -n 70 <<< "$log"
    echo "沒做成功，原因在上面。刪掉這台" >&2
    run "${g[@]}" compute instances delete "$vm" --zone "$zone"
    exit 1
  fi
done

image=$family-$(date +%Y%m%d-%H%M)
run "${g[@]}" compute images create "$image" --source-disk "$vm" --source-disk-zone "$zone" \
  --family "$family" --storage-location asia-east1 --labels team=kafka,purpose=kafka-e2e-image
run "${g[@]}" compute instances delete "$vm" --zone "$zone"
echo "== 現在有的 image，只有最新的會用到，舊的可以刪："
"${g[@]}" compute images list --no-standard-images --filter "family=$family" \
  --format 'table(name,creationTimestamp.date(),diskSizeGb,archiveSizeBytes.size())'
