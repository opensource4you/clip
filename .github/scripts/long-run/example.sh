#!/usr/bin/env bash
# long-run 的範例，也用來確認 workflow 會動。用法：example.sh [幾輪，預設 20] [每輪幾秒，預設 30]
set -euo pipefail
rounds=${1:-20} seconds=${2:-30} done=0
for ((i = 1; i <= rounds; i++)); do
  # DEADLINE 前就自己停，才有時間寫 summary.md
  (( $(date +%s) + seconds < DEADLINE )) || { echo "時間不夠跑第 $i 輪"; break; }
  sleep "$seconds"   # 這裡換成真的測試
  echo "$(date -Is) 第 $i 輪完成"
  echo "$i,$(cut -d' ' -f1 /proc/loadavg)" >> "$RESULTS_DIR/rounds.csv"
  echo "跑完 $i / $rounds 輪" > "$RESULTS_DIR/progress.md"
  done=$i
done
echo "跑完 $done / $rounds 輪" > "$RESULTS_DIR/summary.md"
