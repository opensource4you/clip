#!/usr/bin/env bash
# 把指定的 JUnit 測試重複跑很多輪，看穩不穩定。kafka-junit workflow 填了 tests 時用這支。
#
# 用法: junit_rounds.sh <kafka 目錄> <結果目錄> <輪數> <測試 JVM 總數> <最晚停止的時間 (epoch 秒)> <gradle 指令...>
#   gradle 指令由 kafka/test-kafka.sh -n -t <測試> 產生，例如 ./gradlew :clients:test --tests KafkaConsumerTest
#
# - 先編譯一次 (測試 task 設成跳過)，編不過就直接結束。
# - 每一輪都是新的測試 JVM，不會因為前面幾百輪留下的物件把記憶體用完。
# - 最多同時跑 4 輪 (LANES)，各用一份原始碼，JVM 總數平分。
# - 失敗不重試，也不會停：全部跑完才知道幾輪裡面失敗幾輪。
# - 時間到就停掉還在跑的那幾輪，已經跑完的照樣算。
# 結果：<結果目錄>/<輪>/ 裡有 gradle.log、rc (結束碼，cut 表示時間到被停掉) 和 JUnit XML，用 junit_rounds.py 整理。
# 結束碼：全部通過 0，有失敗或一輪都沒跑完 1。
set -uo pipefail

[ $# -ge 7 ] || { sed -n '4,5s/^# //p' "$0" >&2; exit 2; }
kafka=$(realpath "$1"); out=$(mkdir -p "$2" && realpath "$2"); rounds=$3 workers=$4 deadline=$5; shift 5
lanes=${LANES:-4}
(( lanes > rounds )) && lanes=$rounds
(( lanes > workers )) && lanes=$workers
per_lane=$(( workers / lanes ))

# 每個測試 task 後面加 --rerun，不然 Gradle 看到沒有改動就跳過。跳過 checkstyle：這裡只看測試穩不穩定
run=()
for a in "$@"; do
  run+=("$a")
  [[ "$a" =~ ^:([A-Za-z0-9_-]+:)*test$ ]] && run+=(--rerun)
done
# build cache 讓另外幾份原始碼不用重新編譯。--rerun 的測試不會用到 cache
common=(--continue --build-cache -PmaxTestRetries=0
  -x spotbugsMain -x spotbugsTest -x checkstyleMain -x checkstyleTest)

left() { echo $(( deadline - $(date +%s) )); }
clean_results() { find "$1" -type d -path '*/build/test-results' -prune -exec rm -rf {} +; }

# 測試 task 要用到的全部編好，但測試本身跳過。不用 --test-dry-run：@ClusterTest 這種會被當成沒有測試而失敗
skip="$out/.skip-tests.gradle"
echo 'allprojects { tasks.withType(Test).configureEach { onlyIf("只編譯") { false } } }' > "$skip"
echo "::group::編譯"
(( $(left) > 0 )) || { echo "::error::還沒開始就超過時間了"; exit 1; }
(cd "$kafka" && timeout -k 30 "$(left)" "$@" "${common[@]}" --init-script "$skip" --max-workers="$workers") 2>&1 | tee "$out/build.log"
rc=${PIPESTATUS[0]}; rm -f "$skip"
echo "::endgroup::"
[ "$rc" -eq 0 ] || { echo "::error::編譯失敗 (結束碼 $rc)，沒有跑測試"; exit 1; }
clean_results "$kafka"

dirs=("$kafka")
for (( i = 2; i <= lanes; i++ )); do
  cp -a "$kafka" "$kafka-lane$i" && dirs+=("$kafka-lane$i")
done
echo "跑 $rounds 輪，同時 $lanes 輪，每輪最多 $per_lane 個測試 JVM，最晚 $(date -d "@$deadline" +%T) 停"

# 下一輪的編號，各 lane 輪流拿
next="$out/.next"; echo 1 > "$next"
take() { ( flock 9; n=$(<"$next"); echo $(( n + 1 )) > "$next"; echo "$n" ) 9> "$out/.lock"; }

lane() {
  local dir=$1 n dst rc start t
  while :; do
    n=$(take); t=$(left)
    (( n <= rounds && t > 0 )) || return 0
    dst="$out/$n"; mkdir -p "$dst"; start=$(date +%s)
    (cd "$dir" && timeout -k 30 "$t" "${run[@]}" "${common[@]}" --max-workers="$per_lane") > "$dst/gradle.log" 2>&1
    rc=$?
    if (( rc != 0 && $(left) <= 0 )); then rc=cut; fi
    echo "$rc" > "$dst/rc"
    (cd "$dir" && find . -path '*/build/test-results/*' -name 'TEST-*.xml' -print0 | tar -cf - --null -T -) | tar -C "$dst" -xf -
    clean_results "$dir"
    # 名稱對不到任何測試時每一輪都一樣，不用再跑
    if [[ "$rc" != 0 ]] && grep -q '^> No tests found for given includes' "$dst/gradle.log"; then
      echo "::error::有名稱對不到任何測試，停掉"; echo $(( rounds + 1 )) > "$next"
    fi
    case "$rc" in
      0)   echo "[$(date +%T)] 第 $n 輪通過 ($(( $(date +%s) - start )) 秒)" ;;
      cut) echo "[$(date +%T)] 第 $n 輪時間到，停掉" ;;
      *)   echo "[$(date +%T)] 第 $n 輪失敗 ($(( $(date +%s) - start )) 秒，結束碼 $rc)"
           grep -E '^Gradle Test Run .* FAILED$' "$dst/gradle.log" | sed 's/^.*Test Executor [0-9]* > /    /' | sort -u | head -20 ;;
    esac
  done
}
for d in "${dirs[@]}"; do lane "$d" & done
wait
rm -f "$out/.next" "$out/.lock"

shopt -s nullglob
ok=0 bad=0
for f in "$out"/*/rc; do
  case "$(<"$f")" in 0) ok=$(( ok + 1 )) ;; cut) ;; *) bad=$(( bad + 1 )) ;; esac
done
echo "跑完 $(( ok + bad )) / $rounds 輪：通過 $ok，失敗 $bad"
(( ok + bad < rounds )) && echo "::warning::沒有全部跑完，只跑了 $(( ok + bad )) / $rounds 輪"
(( bad == 0 && ok > 0 ))
