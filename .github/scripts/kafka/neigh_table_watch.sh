#!/bin/bash
# 診斷用：記錄 kernel 鄰居表 (IPv4 的 arp_cache、IPv6 的 ndisc_cache) 的用量，只看不改任何設定。
#
# 用法:
#   bash neigh_table_watch.sh watch <tsv> &   測試步驟一開始放背景，每 10 秒取樣一次寫進 <tsv>；
#                                             呼叫它的那個 step 結束時自己會結束，不用另外 kill
#   bash neigh_table_watch.sh report <tsv>    測試結束後印最高用量、table_fulls 和 dmesg 的訊息
#   bash neigh_table_watch.sh summary <tsv>   印一行 markdown 給 GITHUB_STEP_SUMMARY
#
# 為什麼需要：GCP 128 核的 VM 上 upgrade_test 同一秒起二十幾個測試 (約 190 個容器)，有一批測試的 client
# 連 broker 逾時，broker 那邊卻完全沒看到連線。原因是鄰居表滿了 (gc_thresh3 預設 1024)，
# 新的連線對象放不進去，封包直接被丟掉：run 50663772199 的 table_fulls 在測試期間從 0 變成 874。
# 上限在 kafka-e2e 的 Prepare host 調高，這支腳本留著看調高之後夠不夠用。VM 跑完就被刪掉，數字要當場印出來。
#
# 這張表是整台機器共用的，不分 network namespace：容器裡的紀錄也算在同一個 entries 裡，上限 gc_thresh 也只有一份
# (在 6.18 的 kernel 上試過：另一個 netns 裡加 60 筆，主機的 entries 就多 60；netns 裡沒有 gc_thresh 可以設)。
# /proc/net/stat/<table> 每個 CPU 一行、16 進位：entries 是整張表的總數 (每行都一樣)，
# table_fulls (表滿了放不進去的次數) 和 forced_gc_runs (超過 gc_thresh2 被迫回收的次數) 是各 CPU 自己的，要加總。
# 這兩個是開機以來的累計，取樣之間發生的也不會漏；entries 的最高值則可能比真正的高峰低一點
set -u

cmd=${1:-}
tsv=${2:-}
tables=(arp_cache ndisc_cache)
interval=10

# 印出 "<entries> <table_fulls> <forced_gc_runs>" (10 進位)；讀不到或格式不對就不印
read_stat() {
    local f=/proc/net/stat/$1 i e=0 fulls=0 gc=0 ce='' cf='' cg=''
    local -a header line
    [ -r "$f" ] || return 1
    {
        read -ra header
        for i in "${!header[@]}"; do
            case "${header[i]}" in
                entries) ce=$i ;;
                table_fulls) cf=$i ;;
                forced_gc_runs) cg=$i ;;
            esac
        done
        [ -n "$ce" ] && [ -n "$cf" ] && [ -n "$cg" ] || return 1
        while read -ra line; do
            e=$((16#${line[ce]}))
            fulls=$((fulls + 16#${line[cf]}))
            gc=$((gc + 16#${line[cg]}))
        done
    } < "$f"
    echo "$e $fulls $gc"
}

# 一次取樣：每張表一行 "<時間>\t<table>\t<entries>\t<table_fulls>\t<forced_gc_runs>"
sample() {
    local now t s
    now=$(date -u +%FT%TZ)
    for t in "${tables[@]}"; do
        s=$(read_stat "$t") || continue
        printf '%s\t%s\t%s\n' "$now" "$t" "${s// /$'\t'}"
    done
}

# gc_thresh1/2/3，讀不到的印 ?
thresholds() {
    local family=$1 i v out=''
    for i in 1 2 3; do
        v=$(cat "/proc/sys/net/$family/neigh/default/gc_thresh$i" 2>/dev/null) || v='?'
        out+="${out:+/}$v"
    done
    echo "$out"
}

family_of() {
    case "$1" in
        arp_cache) echo ipv4 ;;
        *) echo ipv6 ;;
    esac
}

# <tsv> 加上現在這一刻，算出某張表的:
#   "<最高 entries> <最高的時間> <table_fulls 開始> <結束> <第一次增加的時間或 -> <forced_gc_runs 開始> <結束> <取樣數>"
stats() {
    { [ -r "$tsv" ] && cat "$tsv"; sample; } | awk -F'\t' -v t="$1" '
        $2 == t {
            n++
            if (n == 1) { f0 = $4; g0 = $5 }
            if (n == 1 || $3 + 0 > peak) { peak = $3 + 0; at = $1 }
            if (first == "" && $4 + 0 > f0 + 0) first = $1
            f1 = $4; g1 = $5
        }
        END { if (n) print peak, at, f0, f1, (first == "" ? "-" : first), g0, g1, n }'
}

case "$cmd" in
    watch)
        [ -n "$tsv" ] || { echo "usage: $0 watch <tsv>" >&2; exit 2; }
        parent=$PPID
        : > "$tsv"
        sample >> "$tsv"
        containers=$("${CONTAINER_RUNTIME:-podman}" ps -q 2>/dev/null | wc -l)
        echo "鄰居表 (診斷)：容器 $containers 個；arp_cache gc_thresh1/2/3 = $(thresholds ipv4)，ndisc_cache = $(thresholds ipv6)；每 ${interval} 秒取樣一次"
        awk -F'\t' '{ printf "  %s: entries=%s table_fulls=%s forced_gc_runs=%s\n", $2, $3, $4, $5 }' "$tsv"
        declare -A base warned
        for t in "${tables[@]}"; do
            base[$t]=$(awk -F'\t' -v t="$t" '$2 == t { print $4 }' "$tsv")
        done
        while kill -0 "$parent" 2>/dev/null; do
            # 一秒看一次呼叫它的 step 還在不在，step 一結束就跟著結束
            for _ in $(seq "$interval"); do
                kill -0 "$parent" 2>/dev/null || exit 0
                sleep 1
            done
            rows=$(sample)
            [ -n "$rows" ] || continue
            echo "$rows" >> "$tsv"
            while IFS=$'\t' read -r now t e fulls _; do
                if [ -n "${base[$t]:-}" ] && [ "$fulls" -gt "${base[$t]}" ] && [ -z "${warned[$t]:-}" ]; then
                    warned[$t]=1
                    echo "::warning::鄰居表 $t 滿了 ($now)：table_fulls ${base[$t]} -> $fulls，entries=$e。之後的變化在 Neighbour table 步驟和 neigh-table.tsv"
                fi
            done <<< "$rows"
        done
        ;;
    report)
        [ -n "$tsv" ] || { echo "usage: $0 report <tsv>" >&2; exit 2; }
        [ -r "$tsv" ] || echo "沒有取樣紀錄 $tsv (測試沒有跑到)，下面只有現在這一刻的數字"
        for t in "${tables[@]}"; do
            s=$(stats "$t")
            [ -n "$s" ] || { echo "$t: 讀不到 /proc/net/stat/$t"; continue; }
            read -r peak at f0 f1 first g0 g1 n <<< "$s"
            echo "$t: gc_thresh1/2/3 = $(thresholds "$(family_of "$t")")"
            echo "  最高 entries = $peak ($at)，取樣 $n 次"
            if [ "$f1" -gt "$f0" ]; then
                echo "  table_fulls $f0 -> $f1：測試期間表滿了 $((f1 - f0)) 次，第一次在 $first 之前的 ${interval} 秒內"
            elif [ "$f1" -gt 0 ]; then
                echo "  table_fulls $f0 -> $f1：測試期間沒有再滿，但測試開始前就滿過 $f0 次"
            else
                echo "  table_fulls $f0 -> $f1：沒有滿過"
            fi
            echo "  forced_gc_runs $g0 -> $g1 (超過 gc_thresh2 被迫回收的次數)"
        done
        echo "dmesg 裡的 table overflow / table full："
        # Ubuntu 預設一般使用者不能讀 dmesg
        { sudo -n dmesg --time-format iso 2>/dev/null || sudo -n dmesg 2>/dev/null || dmesg 2>/dev/null; } \
            | grep -iE 'table overflow|table full' | tail -n 20 | sed 's/^/  /' | grep . || echo "  (沒有)"
        ;;
    summary)
        [ -n "$tsv" ] || { echo "usage: $0 summary <tsv>" >&2; exit 2; }
        # 沒有取樣紀錄就是測試沒有跑到，不用印
        [ -r "$tsv" ] || exit 0
        line=''
        full=''
        for t in "${tables[@]}"; do
            s=$(stats "$t")
            [ -n "$s" ] || continue
            read -r peak at f0 f1 first _ _ _ <<< "$s"
            limit=$(thresholds "$(family_of "$t")")
            line+="${line:+；}\`$t\` 最高 entries $peak / gc_thresh3 ${limit##*/}、table_fulls +$((f1 - f0))"
            if [ "$f1" -gt "$f0" ]; then
                line+="（第一次在 $first 前）"
                full=1
            fi
        done
        [ -n "$line" ] || exit 0
        if [ -n "$full" ]; then
            echo "- 鄰居表（診斷）：**滿過**，$line"
        else
            echo "- 鄰居表（診斷）：沒有滿過，$line"
        fi
        ;;
    *)
        echo "usage: $0 watch|report|summary <tsv>" >&2
        exit 2
        ;;
esac
