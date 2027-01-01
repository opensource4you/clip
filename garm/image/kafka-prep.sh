#!/usr/bin/env bash
# 在一台乾淨的 Ubuntu 26.04 VM 上用 root 跑，把它變成 clip-kafka image 的內容：
#   更新過的系統和 workflow 要用的套件、所有還在維護的分支會用到的舊版 Kafka、trunk 的 ducker image 各層、Gradle 快取。
# 只用 apache/kafka 的官方分支，不放任何 PR 的東西，也不放 runner 程式 (GARM 開機時會裝最新的)、憑證和 ssh 金鑰。
# 平常不用自己跑，build-gcp.sh 和 build-openstack.sh 會在 VM 開機時叫它。說明見 garm/image/README.md
#   kafka-prep.sh <clip 的分支>
set -euo pipefail
clip_ref=${1:-main}
export DEBIAN_FRONTEND=noninteractive
packages=/opt/kafka-packages
# 目前做到哪一步也印到主控台，build-*.sh 會讀出來顯示。用英文，OpenStack 的主控台 log 存不了中文
step() { echo "== $1"; { echo "CLIP-IMAGE-STEP $1" > /dev/console; } 2>/dev/null || true; }

id runner >/dev/null || { echo "沒有 runner 這個使用者" >&2; exit 1; }
# 做到一半時不要讓背景更新重啟服務；做完再開回去，之後的行為跟原本的 image 一樣
timers=(apt-daily.timer apt-daily-upgrade.timer)
systemctl stop "${timers[@]}" || true

step "1/6 packages"
apt-get -o DPkg::Lock::Timeout=600 update -q
apt-get -o DPkg::Lock::Timeout=600 upgrade -y -q
# 前五個是 kafka-e2e 和 kafka-junit 的 workflow 會裝的
apt-get -o DPkg::Lock::Timeout=600 install -y -q git jq zip podman uidmap curl python3
grep -q '^runner:' /etc/subuid || usermod --add-subuids 100000-165535 --add-subgids 100000-165535 runner
loginctl enable-linger runner
uid=$(id -u runner)
for _ in $(seq 30); do [ -d "/run/user/$uid" ] && break; sleep 1; done
as_runner() { runuser -u runner -- env HOME=/home/runner XDG_RUNTIME_DIR="/run/user/$uid" bash -euo pipefail -c "$1"; }

step "2/6 sources"
work=/home/runner/image-work
as_runner "mkdir -p $work && cd $work
  git clone -q --depth 1 -b '$clip_ref' https://github.com/opensource4you/clip clip
  git clone -q --depth 1 https://github.com/apache/kafka kafka"

step "3/6 old Kafka releases"
# 清單直接從各分支的 Dockerfile 讀，有新版本時重做 image 就會跟上
install -d -o runner -g runner "$packages"
as_runner "cd $work/kafka
  # 一次抓完所有分支。分開抓的話，git 在背景整理時會跟下一次 fetch 撞到 (shallow file has changed)
  branches=\$(git ls-remote --heads origin | sed -nE 's#.*refs/heads/(3\.9|[4-9]\.[0-9]+)\$#\1#p')
  git -c gc.auto=0 -c maintenance.auto=false fetch -q --depth 1 origin \$(printf '+refs/heads/%s:refs/remotes/origin/%s ' \$(for b in \$branches; do echo \$b \$b; done))
  for b in \$branches; do echo \"分支 \$b\" >&2; git show origin/\$b:tests/docker/Dockerfile; done > $work/dockerfiles
  cat tests/docker/Dockerfile >> $work/dockerfiles
  grep -oE '\\\$KAFKA_MIRROR/[A-Za-z0-9._-]+' $work/dockerfiles | sed 's#.*/##' | sort -u > $work/packages.txt
  echo \"\$(wc -l < $work/packages.txt) 個檔案\"
  # 從台灣連 S3 單一連線很慢，同時抓 12 個；斷線接著抓
  xargs -P 12 -I{} curl -fsS --retry 20 --retry-all-errors --retry-delay 5 -C - \
    --speed-limit 1000 --speed-time 60 -o $packages/{} \
    https://s3-us-west-2.amazonaws.com/kafka-packages/{} < $work/packages.txt
  for f in $packages/*.tgz; do gzip -t \"\$f\"; done"
du -sh "$packages"

step "4/6 Gradle cache"
# JDK 版本要跟 kafka-e2e.yml 的 Pick JDKs 一樣，trunk 是 25。編譯結果也留在 build cache，
# PR 沒改到的模組就不用重編；e2e 的 build 帶 -x test，所以裡面沒有測試結果，不會讓測試被跳過
as_runner "cd $work/kafka
  printf 'FROM docker.io/azul/zulu-openjdk:25\nRUN apt-get update && apt-get install -y git curl\n' | podman build -q -t image-build-jdk -
  mkdir -p \$HOME/.gradle
  for i in 1 2 3 4 5; do
    if podman run --rm --init --userns=keep-id --pids-limit=-1 -e GRADLE_USER_HOME=/gradle \
      -v \$HOME/.gradle:/gradle -v \$PWD:/kafka -w /kafka image-build-jdk \
      ./gradlew --no-daemon clean build -x test --build-cache </dev/null; then ok=1; break; fi
    echo \"第 \$i 次沒成功，等一下再試\"; sleep \$((i * 60))
  done
  [ \"\${ok:-}\" = 1 ]
  podman rmi -f image-build-jdk docker.io/azul/zulu-openjdk:25 >/dev/null"

step "5/6 ducker image"
# 參數要跟 kafka-e2e.yml 的 Build image and start containers 一樣，之後的 build 才吃得到快取。
# ducker-ak up 會真的把容器開起來，等於順便試一次
as_runner "cd $work/kafka
  python3 $work/clip/.github/scripts/kafka/old_releases_mirror.py $packages 8099 & mirror=\$!
  trap 'kill \$mirror || true' EXIT
  timeout 20 bash -c 'until (: < /dev/tcp/127.0.0.1/8099) 2> /dev/null; do sleep 0.2; done'
  export CONTAINER_RUNTIME=podman docker_args='--network=host --build-arg KAFKA_MIRROR=http://127.0.0.1:8099'
  # 開機時的輸出寫進 root 的檔案，ducker-ak 會用 runner 重開 /dev/stdout 而被拒絕，所以隔一個自己的 pipe
  image_name=ducker-ak:clip-image ./tests/docker/ducker-ak up -n 2 2>&1 | cat
  ./tests/docker/ducker-ak down -f 2>&1 | cat
  podman images"

{
  echo "date=$(date -u +%F)"
  echo "kafka=$(runuser -u runner -- git -C $work/kafka rev-parse HEAD)"
} > /etc/clip-kafka-image
cat /etc/clip-kafka-image

step "6/6 clean up"
rm -rf "$work" /home/runner/.ssh /root/.ssh/authorized_keys
systemctl start "${timers[@]}" || true
apt-get clean
rm -f /etc/ssh/ssh_host_* /var/lib/dbus/machine-id
: > /etc/machine-id
df -h /
sync
