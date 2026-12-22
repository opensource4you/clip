#!/bin/bash
# 診斷用：記錄磁碟的忙碌程度 (/proc/diskstats) 和 IO 壓力 (/proc/pressure/io)，只看不改任何設定。
#
# 用法:
#   bash disk_io_watch.sh watch <tsv> &   測試步驟一開始放背景，每 10 秒取樣一次寫進 <tsv>；
#                                         呼叫它的那個 step 結束時自己會結束，不用另外 kill
#   bash disk_io_watch.sh report <tsv>    測試結束後印磁碟資訊、每顆碟的最高 util / await / flush 延遲和 IO 壓力
#   bash disk_io_watch.sh summary <tsv>   印一行 markdown 給 GITHUB_STEP_SUMMARY
#
# 為什麼需要：GCP 128 核的 run 50848270590 有兩個測試失敗，都是 broker 建 / 刪 partition 太慢
# (每個 partition 0.3 到 1 秒，正常是毫秒級)：share group 的 assignment 晚了快 10 秒，
# 刪 topic 時 broker 的 metadata 落後 controller 8 秒。建 partition 要寫 partition.metadata、
# checkpoint 檔並 fsync，所有 ducker 容器的 /mnt 又都在 runner 的同一顆根碟上 (rootless podman 的 overlay)，
# 推測是一百多個容器同時 fsync 互相排隊，或是碟的 IOPS 上限太低 (GCP 的 PD 照容量算上限)。這支腳本記下
# 時間軸，對照 broker 的 log 和 job log 的時間 (都是 UTC) 就能確認。ducktape 的 test_log 時間比 UTC 慢 8 小時
# (run 50848270590：test_log 08:59、broker log 16:59)，對照時要換算。VM 跑完就被刪掉，數字要當場印出來。
#
# 也記容器儲存 (podman 的 GraphRoot) 最多用了多少空間：它放在 tmpfs 時 (見 kafka-e2e 的 Prepare host)，
# 容器裡的寫入不會出現在任何一顆碟上，要看 tmpfs 的大小夠不夠。
#
# tsv 每列: <時間>\t<裝置>\t<reads>\t<writes>\t<讀的 ms>\t<寫的 ms>\t<寫的 sector>\t<io_ticks ms>\t<flushes>\t<flush 的 ms>
#   裝置是 "psi" 的那列放 /proc/pressure/io 的 some total 和 full total (微秒)，其他欄是 0。
#   裝置是 "space" 的那列放 GraphRoot 用掉的 KB (du) 和它所在檔案系統的大小，其他欄是 0
#   (環境變數 DISK_IO_GRAPHROOT 有設才記，每 60 秒一次)。
#   都是開機以來的累計值，report 用相鄰兩次取樣的差算每段的 util / await。
# 只記整顆碟 (/sys/block 裡有 device 的)，partition、loop、ram、dm 不記
set -u

cmd=${1:-}
tsv=${2:-}
interval=10

disks() {
    local d
    for d in /sys/block/*; do
        [ -e "$d/device" ] && echo "${d##*/}"
    done
}

# 一次取樣
sample() {
    local now list
    now=$(date -u +%FT%TZ)
    list=" $(disks | tr '\n' ' ') "
    # /proc/diskstats: 第 3 欄是名稱，之後依序是 reads、reads merged、sectors read、讀的 ms、writes、writes merged、
    # sectors written、寫的 ms、in flight、io_ticks、weighted ms，kernel 4.18 起加 discard 4 欄，5.5 起加 flush 2 欄
    awk -v now="$now" -v list="$list" '
        index(list, " " $3 " ") {
            printf "%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n", now, $3, $4, $8, $7, $11, $10, $13, ($19 == "" ? 0 : $19), ($20 == "" ? 0 : $20)
        }' /proc/diskstats
    if [ -r /proc/pressure/io ]; then
        awk -v now="$now" '
            { for (i = 2; i <= NF; i++) if ($i ~ /^total=/) t[$1] = substr($i, 7) }
            END { if (length(t)) printf "%s\tpsi\t%s\t%s\t0\t0\t0\t0\t0\t0\n", now, t["some"] + 0, t["full"] + 0 }' /proc/pressure/io
    fi
}

# GraphRoot 用了多少：用 du 而不是 df，因為同一個檔案系統上還有 kafka 的 build 和 results。
# du 要走過整棵目錄，所以只在 watch 裡每 60 秒做一次，用 ionice 最低優先權，不跟測試搶 IO
space_sample() {
    [ -n "${DISK_IO_GRAPHROOT:-}" ] && [ -d "$DISK_IO_GRAPHROOT" ] || return 0
    local now used total
    now=$(date -u +%FT%TZ)
    # rootless podman 的容器檔案屬於 subuid，用 podman unshare 進到同一個 user namespace 才讀得到全部；
    # -x 不進其他檔案系統，所以不會把容器掛起來的 overlay (merged) 再算一次
    local pre=()
    [ "${CONTAINER_RUNTIME:-podman}" = podman ] && command -v podman > /dev/null && pre=(podman unshare)
    used=$(ionice -c3 nice -n 19 "${pre[@]}" du -sxk "$DISK_IO_GRAPHROOT" 2>/dev/null | awk '{ print $1 }')
    total=$(df -Pk "$DISK_IO_GRAPHROOT" 2>/dev/null | awk 'NR == 2 { print $2 }')
    [ -n "$used" ] && printf '%s\tspace\t%s\t%s\t0\t0\t0\t0\t0\t0\n' "$now" "$used" "${total:-0}"
}

# 每顆碟、每段取樣間隔的數字，一列一段:
#   "<裝置> <段結束的時間> <util %> <r/s> <w/s> <寫 MB/s> <w_await ms> <flush/s> <flush_await ms>"
# psi 那列是: "psi <時間> <some %> <full %>" (這段時間裡有 / 全部 task 卡在 IO 上的比例)
intervals() {
    { [ -r "$tsv" ] && cat "$tsv"; sample; } | awk -F'\t' '
        {
            d = $2
            if (d == "space") next
            if (d in t0) {
                sec = 0
                # 時間格式 2026-12-21T09:01:28Z，只用到秒，同一天以外的跨日在這裡不會發生 (一次 run 頂多幾小時)
                split(substr($1, 12, 8), a, ":"); now = a[1] * 3600 + a[2] * 60 + a[3]
                split(substr(t0[d], 12, 8), b, ":"); was = b[1] * 3600 + b[2] * 60 + b[3]
                sec = now - was
                if (sec < 0) sec += 86400
                if (sec > 0) {
                    if (d == "psi") {
                        printf "psi %s %.1f %.1f\n", $1, ($3 - p3[d]) / (sec * 10000), ($4 - p4[d]) / (sec * 10000)
                    } else {
                        dr = $3 - p3[d]; dw = $4 - p4[d]; dwms = $6 - p6[d]; dsec = $7 - p7[d]
                        dtick = $8 - p8[d]; df = $9 - p9[d]; dfms = $10 - p10[d]
                        util = dtick / (sec * 10)
                        if (util > 100) util = 100
                        printf "%s %s %.0f %.0f %.0f %.1f %.2f %.0f %.2f\n", d, $1, util, dr / sec, dw / sec, dsec * 512 / 1048576 / sec,
                            (dw > 0 ? dwms / dw : 0), df / sec, (df > 0 ? dfms / df : 0)
                    }
                }
            }
            t0[d] = $1; p3[d] = $3; p4[d] = $4; p6[d] = $6; p7[d] = $7; p8[d] = $8; p9[d] = $9; p10[d] = $10
        }'
}

# 磁碟和誰在用它
describe() {
    echo "磁碟："
    lsblk -d -e 7 -o NAME,SIZE,ROTA,TYPE,MODEL 2>/dev/null | sed 's/^/  /'
    local root graph
    root=$(findmnt -n -o SOURCE / 2>/dev/null)
    graph=$("${CONTAINER_RUNTIME:-podman}" info --format '{{.Store.GraphRoot}}' 2>/dev/null)
    echo "  根目錄在 ${root:-?}"
    if [ -n "$graph" ]; then
        echo "  容器的儲存 (GraphRoot) 在 $graph：$(df -h --output=source,fstype,size,used "$graph" 2>/dev/null | tail -n 1)"
    fi
    # GCP 的 metadata server 只給得出碟的名字和大小，類型 (pd-standard / pd-balanced / pd-ssd) 要看 GARM scale set
    # 的 extra specs 或 gcloud compute disks describe
    if curl -fsS -m 2 -H 'Metadata-Flavor: Google' \
        'http://metadata.google.internal/computeMetadata/v1/instance/disks/?recursive=true' -o "${RUNNER_TEMP:-/tmp}/disk_io_watch_md.json" 2>/dev/null; then
        echo "  GCP metadata: $(jq -c '[.[] | {deviceName, type, interface}]' "${RUNNER_TEMP:-/tmp}/disk_io_watch_md.json" 2>/dev/null)"
    fi
}

case "$cmd" in
    watch)
        [ -n "$tsv" ] || { echo "usage: $0 watch <tsv>" >&2; exit 2; }
        parent=$PPID
        : > "$tsv"
        sample >> "$tsv"
        space_sample >> "$tsv"
        n=0
        echo "磁碟 IO (診斷)：記錄 $(disks | tr '\n' ' ')和 /proc/pressure/io，每 ${interval} 秒取樣一次"
        warned=''
        while kill -0 "$parent" 2>/dev/null; do
            for _ in $(seq "$interval"); do
                kill -0 "$parent" 2>/dev/null || exit 0
                sleep 1
            done
            sample >> "$tsv"
            n=$((n + 1))
            [ $((n % 6)) -eq 0 ] && space_sample >> "$tsv"
            # 第一次有碟忙到 95% 以上就在 console 標一下時間
            if [ -z "$warned" ]; then
                hot=$(intervals 2>/dev/null | awk '$1 != "psi" && $3 >= 95 { print $1 " util " $3 "%、w_await " $7 "ms (" $2 ")"; exit }')
                if [ -n "$hot" ]; then
                    warned=1
                    echo "::warning::磁碟忙到頂了：$hot。之後的變化在 Disk IO 步驟和 disk-io.tsv"
                fi
            fi
        done
        ;;
    report)
        [ -n "$tsv" ] || { echo "usage: $0 report <tsv>" >&2; exit 2; }
        describe
        [ -r "$tsv" ] || { echo "沒有取樣紀錄 $tsv (測試沒有跑到)"; exit 0; }
        intervals > "${RUNNER_TEMP:-/tmp}/disk_io_watch_iv.txt"
        # 整段時間都沒讀寫的碟 (cloud-init 的 config drive 之類) 不印
        for d in $(awk '$1 != "psi" && $4 + $5 > 0 { print $1 }' "${RUNNER_TEMP:-/tmp}/disk_io_watch_iv.txt" | sort -u); do
            awk -v d="$d" -v iv="$interval" '
                $1 == d {
                    n++; w += $5; mb += $6
                    if ($3 >= 90) busy++
                    if ($3 > u) { u = $3; ut = $2 }
                    if ($7 > a) { a = $7; at = $2 }
                    if ($9 > f) { f = $9; ft = $2 }
                    if ($8 > fr) fr = $8
                    if ($5 > wr) wr = $5
                }
                END {
                    if (!n) exit
                    printf "%s: 取樣 %d 段\n", d, n
                    printf "  最高 util %d%% (%s)，util >= 90%% 的有 %d 段 (約 %d 秒)\n", u, ut, busy, busy * iv
                    printf "  最高 w_await %.2f ms (%s)，最高寫 %d 次/秒，平均寫 %.0f 次/秒、%.1f MB/秒\n", a, at, wr, w / n, mb / n
                    printf "  最高 flush 延遲 %.2f ms (%s)，最高 flush %d 次/秒\n", f, ft, fr
                }' "${RUNNER_TEMP:-/tmp}/disk_io_watch_iv.txt"
        done
        awk '
            $1 == "psi" { n++; if ($3 > s) { s = $3; st = $2 } if ($4 > f) { f = $4; ft = $2 } if ($4 >= 10) hi++ }
            END {
                if (!n) { print "IO 壓力: 讀不到 /proc/pressure/io"; exit }
                printf "IO 壓力 (PSI): some 最高 %.1f%% (%s)，full 最高 %.1f%% (%s)，full >= 10%% 的有 %d 段\n", s, st, f, ft, hi
            }' "${RUNNER_TEMP:-/tmp}/disk_io_watch_iv.txt"
        awk -F'\t' '
            $2 == "space" { n++; if ($3 + 0 > u) { u = $3 + 0; at = $1 } total = $4 }
            END { if (n) printf "容器儲存 (GraphRoot) 最多用了 %.1f GB (%s)，所在的檔案系統 %.1f GB\n", u / 1048576, at, total / 1048576 }' "$tsv"
        echo "最忙的 10 段 (util、w_await 由高到低)："
        awk '$1 != "psi"' "${RUNNER_TEMP:-/tmp}/disk_io_watch_iv.txt" | sort -k3,3nr -k7,7nr | head -n 10 \
            | awk '{ printf "  %s %s util %s%% r/s %s w/s %s %sMB/s w_await %sms flush/s %s flush_await %sms\n", $2, $1, $3, $4, $5, $6, $7, $8, $9 }'
        ;;
    summary)
        [ -n "$tsv" ] || { echo "usage: $0 summary <tsv>" >&2; exit 2; }
        [ -r "$tsv" ] || exit 0
        line=$(intervals | awk '
            $1 == "psi" { if ($4 > pf) pf = $4; next }
            { io[$1] += $4 + $5; if ($3 > u[$1]) u[$1] = $3; if ($7 > a[$1]) a[$1] = $7; if ($3 >= 90) b[$1]++ }
            END {
                for (d in u) if (io[d] > 0) out = out (out ? "；" : "") sprintf("`%s` 最高 util %d%%、w_await %.0fms、util>=90%% %d 段", d, u[d], a[d], b[d] + 0)
                if (out) printf "%s；PSI full 最高 %.1f%%", out, pf
            }')
        space=$(awk -F'\t' '$2 == "space" { n++; if ($3 + 0 > u) u = $3 + 0 } END { if (n) printf "；容器儲存最多用 %.1f GB", u / 1048576 }' "$tsv")
        [ -n "$line" ] && echo "- 磁碟 IO（診斷）：$line$space"
        ;;
    *)
        echo "usage: $0 watch|report|summary <tsv>" >&2
        exit 2
        ;;
esac
