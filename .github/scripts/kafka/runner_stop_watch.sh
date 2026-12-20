#!/bin/bash
# 診斷用：runner 的 systemd service 被停掉或重啟時，把當下的系統狀態印到 job 的 console。
#
# 用法 (測試步驟一開始，放背景): bash runner_stop_watch.sh &
#   呼叫它的那個 step 結束時自己會結束，不用另外 kill。
#
# 為什麼需要：runner 收到 SIGTERM/SIGINT 時 job 直接失敗，後面的步驟連 `if: always()` 都被跳過，
# log 裡只有一行 "The runner has received a shutdown signal"，看不出是誰停的；VM 接著就被 GARM 刪掉，
# 事後查不到 (run 50587683666、50302060415：GCP 的稽核紀錄顯示 VM 是在訊號之後才被刪，
# 所以是 VM 裡面有東西停了 runner 的 service)。
# 從收到訊號到測試步驟被砍掉大約有 10 秒，這段時間 console 還在往 GitHub 傳，趁這時候印出來。
set -u

parent=$PPID
# 這個 step 跑在哪個 systemd unit 底下，就是 runner 的 service (GARM 裝的)；不是 service 就不用看
unit=$(ps -o unit= -p "$parent" 2>/dev/null | tr -d ' ')
case "$unit" in
    *.service) ;;
    *) exit 0 ;;
esac
# runner 取消 step 時先送 SIGINT，要撐過去才印得完
trap '' INT

dump() {
    echo "::warning::runner 的 service $unit 變成 $1 ($(date -u +%FT%TZ))：有東西停掉或重啟了它，下面是當下的系統狀態"
    echo "::group::是誰停了 runner (診斷)"
    echo "--- 系統狀態: $(systemctl is-system-running 2>&1)"
    echo "--- systemctl list-jobs (有 shutdown/poweroff/reboot 就是整台在關機)"
    systemctl list-jobs --no-pager 2>&1 | head -n 20
    echo "--- journal: systemd (PID 1) 最近 10 分鐘"
    sudo -n journalctl --no-pager -o short-iso --since '-10min' _PID=1 2>&1 | tail -n 40
    echo "--- journal: apt / needrestart / logind / sudo 最近 10 分鐘"
    sudo -n journalctl --no-pager -o short-iso --since '-10min' -t needrestart -t unattended-upgrade \
        -t apt.systemd.daily -t systemd-logind -t sudo -t shutdown 2>&1 | tail -n 30
    echo "--- apt / dpkg / needrestart / systemctl / shutdown 相關的 process"
    ps -eo pid,ppid,lstart,args | grep -E 'apt|dpkg|needrestart|unattended|systemctl|shutdown|reboot' | grep -v grep | head -n 20
    echo "--- /var/log/apt/history.log"
    tail -n 12 /var/log/apt/history.log 2>&1
    echo "--- /var/log/unattended-upgrades/unattended-upgrades.log"
    sudo -n tail -n 12 /var/log/unattended-upgrades/unattended-upgrades.log 2>&1
    echo "::endgroup::"
}

while kill -0 "$parent" 2>/dev/null; do
    state=$(systemctl is-active "$unit" 2>/dev/null)
    case "$state" in
        deactivating|inactive|failed)
            dump "$state"
            exit 0
            ;;
    esac
    sleep 1
done
